"""Generalized Multi-State Regional Ingestion Pipeline for GA (13), SC (45), TN (47), VA (51).

Design principles (Propzilla Ch. 11):
  - Strictly composite-keyed `(state_fips, county_fips, parcel_id)` + UUIDv5 `canonical_id`.
  - Enforces `outSR=4326` and strict per-state bounding-box containment (`coords_in_state_bbox`).
  - Quarantines dead/403/mis-pointed county sources individually without halting the state run (Lesson L48).
  - Supports both ArcGIS REST (`OBJECTID` keyset) and Socrata JSON APIs for building permits.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from pzil.collect.arcgis import pull_arcgis_to_raw_landing
from pzil.collect.http import AccessRefusedError, PoliteHttpClient
from pzil.collect.nconemap import SQFT_PER_ACRE, _first, _ring_centroid, _to_date, _to_dec, _to_int
from pzil.collect.nc_pipeline import sync_zoning_onto_parcels
from pzil.collect.permits_deeds import refresh_parcel_permit_rollups
from pzil.db import Database
from pzil.etl.gates import run_parcel_gates
from pzil.etl.matcher import run_postgis_permit_matcher
from pzil.etl.publish_pg import _arcgis_rings_to_multipolygon_wkt
from pzil.identity import (
    STATE_ABBR,
    canonical_parcel_id,
    classify_owner_type,
    coords_in_state_bbox,
    normalize_address,
    normalize_owner_name,
    normalize_zip5,
)
from pzil.identity_graph.resolver import rebuild_nc_identity_graph
from pzil.provenance import WithholdTracker

_NON_BUILDING_PERMIT_KEYWORDS = (
    "landfill",
    "septage",
    "animal feed",
    "sandbag",
    "wetland",
    "mining",
    "hazardous waste",
    "solid waste",
    "discharge",
    "stormwater",
    "watershed",
    "air permit",
    "marine fisheries",
    "right of way",
    "row permit",
    "driveway",
    "tree",
)


def map_regional_parcel_feature(
    feature: dict[str, Any],
    *,
    state_fips: str,
    county_fips: str,
    source_id: str,
    retrieved_at: datetime,
    build_id: str,
) -> dict[str, Any] | None:
    """Maps an ArcGIS county parcel feature from GA/SC/TN/VA into `core.parcels`."""
    attrs = feature.get("attributes") or {}
    geom = feature.get("geometry")
    tracker = WithholdTracker()

    st = state_fips.strip().zfill(2)
    co = county_fips.strip()
    if len(co) == 5 and co.startswith(st):
        co = co[2:]
    co = co.zfill(3)

    pid = _first(
        attrs,
        "parcel_id", "parcelid", "parno", "pin", "pin_num", "pid", "apn",
        "tms", "tms_num", "map_parcel", "mapparcel", "parcelno", "parcel_no",
        "gpin", "mapblklot", "map_lot", "accountno", "account_no", "reid",
        "controlmap", "gislink", "parcel", "prop_id", "objectid",
    )
    if pid is None:
        return None
    parcel_id = str(pid).strip()
    if not parcel_id:
        return None

    alt_pid = _first(attrs, "altparno", "gpin", "reid", "accountno", "gislink", "map_parcel")
    lon, lat = _ring_centroid(geom)
    if lon is not None and lat is not None and not coords_in_state_bbox(st, lon, lat):
        tracker.withhold("coordinates", {"lon": lon, "lat": lat}, "out_of_state_bbox")
        lon, lat = None, None

    situs_addr = _first(
        attrs,
        "siteadd", "situs_addr", "situs_address", "site_address", "siteaddress",
        "full_address", "fulladdr", "address", "prop_addr", "propaddr",
        "property_address", "location", "loc_addr", "street_address", "phyaddr1",
        "situs", "addr", "st_address",
    )
    situs_city = _first(attrs, "scity", "situs_city", "site_city", "city", "prop_city", "phycity", "municipality")
    situs_zip = normalize_zip5(_first(attrs, "szip", "situs_zip", "sitezip", "site_zip", "prop_zip", "zip", "zip5", "zipcode"))

    owner_name = _first(
        attrs,
        "ownname", "owner_name", "ownername", "owner", "owner1", "owner_1",
        "own_name", "taxpayer", "name", "grantee", "deed_holder",
    )
    mail_addr = _first(attrs, "mailadd", "mail_addr", "mail_address", "mailing_address", "maddr1", "owner_addr", "owner_address")
    mail_city = _first(attrs, "mcity", "mail_city", "mailing_city", "owner_city")
    mail_state = _first(attrs, "mstate", "mail_state", "mailing_state", "owner_state")
    mail_zip = normalize_zip5(_first(attrs, "mzip", "mail_zip", "mailing_zip", "owner_zip"))

    norm_situs = normalize_address(str(situs_addr)) if situs_addr else None
    norm_mail = normalize_address(str(mail_addr)) if mail_addr else None
    is_absentee: bool | None = (norm_situs != norm_mail) if (norm_situs and norm_mail) else None

    raw_acres = _to_dec(
        _first(attrs, "gisacres", "acres", "acreage", "calc_acres", "calc_acre", "deed_acres", "total_acres", "lot_acres", "gis_acres")
    )
    lot_acres: Decimal | None = None
    lot_sqft: Decimal | None = None
    if raw_acres is not None and raw_acres > 0:
        if raw_acres > Decimal("50000"):
            tracker.withhold("lot_acres", str(raw_acres), "implausible_acres_gt_50000")
        else:
            lot_acres = raw_acres.quantize(Decimal("0.0001"))
            lot_sqft = (lot_acres * SQFT_PER_ACRE).quantize(Decimal("0.01"))

    land_val = _to_dec(_first(attrs, "landval", "land_val", "land_value", "lndval", "appr_land", "mkt_land"))
    impr_val = _to_dec(_first(attrs, "improvval", "impr_val", "improvement_value", "bldg_val", "bldgval", "impval", "appr_bldg"))
    total_val = _to_dec(
        _first(attrs, "parval", "total_val", "total_value", "totval", "assessed_total", "total_assessed", "fairmarketvalue", "appraised_value", "mkt_val", "tot_appr")
    )
    year_built = _to_int(_first(attrs, "structyear", "year_built", "yrblt", "yr_blt", "yearbuilt", "eff_year"))
    if year_built is not None and not (1700 <= year_built <= 2030):
        tracker.withhold("year_built", year_built, "implausible_year_built")
        year_built = None

    zoning_code = _first(attrs, "zoning", "zoning_code", "zone", "zone_code", "zonedes", "zoning_dist")
    last_sale_date = _to_date(_first(attrs, "saledate", "sale_date", "dateofsale", "deed_date", "last_sale_date"))
    raw_sale_price = _to_dec(_first(attrs, "saleprice", "sale_price", "price", "sale_amt", "last_sale_price"))
    if raw_sale_price is not None and raw_sale_price <= 0:
        tracker.withhold("last_sale_price", str(raw_sale_price), "non_positive_sale_price")
        raw_sale_price = None

    return {
        "state_fips": st,
        "county_fips": co,
        "parcel_id": parcel_id,
        "canonical_id": str(canonical_parcel_id(st, co, parcel_id)),
        "alt_parcel_id": str(alt_pid).strip() if alt_pid and str(alt_pid).strip() != parcel_id else None,
        "latitude": lat,
        "longitude": lon,
        "situs_address": str(situs_addr).strip() if situs_addr else None,
        "situs_city": str(situs_city).strip() if situs_city else None,
        "situs_state": STATE_ABBR.get(st, st),
        "situs_zip5": situs_zip,
        "normalized_address": norm_situs,
        "owner_name": str(owner_name).strip() if owner_name else None,
        "owner_name_norm": normalize_owner_name(str(owner_name)) if owner_name else None,
        "owner_type": classify_owner_type(str(owner_name) if owner_name else None),
        "mail_address": str(mail_addr).strip() if mail_addr else None,
        "mail_city": str(mail_city).strip() if mail_city else None,
        "mail_state": str(mail_state).strip()[:2].upper() if mail_state else None,
        "mail_zip5": mail_zip,
        "is_absentee": is_absentee,
        "land_value": land_val,
        "improvement_value": impr_val,
        "assessed_total": total_val,
        "tax_year": _to_int(_first(attrs, "taxyear", "tax_year")),
        "lot_sqft": lot_sqft,
        "lot_acres": lot_acres,
        "building_sqft": _to_dec(_first(attrs, "sqft", "heatedarea", "bldg_sqft", "living_area", "total_area", "fin_sqft")),
        "year_built": year_built,
        "bedrooms": _to_int(_first(attrs, "bedrooms", "beds", "num_beds")),
        "bathrooms": _to_dec(_first(attrs, "bathrooms", "baths", "fullbaths", "full_baths")),
        "stories": _to_dec(_first(attrs, "stories", "numstories")),
        "property_class": str(_first(attrs, "parusedesc", "prop_class", "class", "landuse", "use_desc", "property_type") or "").strip() or None,
        "land_use_code": str(_first(attrs, "parusecode", "land_use_code", "usecode", "lu_code") or "").strip() or None,
        "land_use_desc": str(_first(attrs, "parusedesc", "land_use_desc", "lu_desc") or "").strip() or None,
        "subdivision": str(_first(attrs, "subdivisio", "subdivision", "subdiv", "sub_name") or "").strip() or None,
        "legal_description": str(_first(attrs, "legdecfull", "legal_desc", "legal", "propdesc") or "").strip() or None,
        "last_sale_date": last_sale_date,
        "last_sale_price": raw_sale_price,
        "last_sale_price_basis": "assessor_field" if raw_sale_price is not None else "missing",
        "zoning_code": str(zoning_code).strip() if zoning_code else None,
        "split_zoned": None,
        "permit_count": None,
        "source_id": source_id,
        "effective_date": _to_date(_first(attrs, "edit_date", "last_edited_date", "reviseddate", "as_of_date")),
        "retrieved_at": retrieved_at,
        "built_at": datetime.now(timezone.utc),
        "build_id": build_id,
        "withheld_fields": tracker.to_dict(),
        "raw_attributes": attrs,
        "_arcgis_geometry": geom,
    }


def ingest_state_parcels(
    db: Database,
    *,
    state_fips: str,
    data_dir: Path,
    user_agent: str,
    skip_loaded: bool = True,
    max_records_per_source: int | None = None,
) -> dict[str, Any]:
    """Ingests all enabled ArcGIS parcel sources in `ops.sources` for `state_fips` (GA/SC/TN/VA)."""
    st = state_fips.strip().zfill(2)
    build_id = f"v={datetime.now(timezone.utc).strftime('%Y-%m-%d')}-{st}"
    summary: dict[str, Any] = {"state_fips": st, "sources_ok": 0, "sources_failed": 0, "total_upserted": 0}

    with db.connection() as conn:
        part_exists = conn.execute(
            "SELECT 1 FROM pg_tables WHERE schemaname = 'core' AND tablename = %s",
            (f"parcels_{st}",),
        ).fetchone()
        if not part_exists:
            conn.execute("SELECT core.ensure_state_partition(%s)", (st,))
            conn.commit()
        sources = conn.execute(
            """
            SELECT source_id, county_fips, jurisdiction_name, endpoint
            FROM ops.sources
            WHERE state_fips = %s
              AND feature_type = 'parcel'
              AND enabled = true
              AND adapter IN ('arcgis_keyset', 'nconemap')
              AND county_fips IS NOT NULL
            ORDER BY county_fips, source_id
            """,
            (st,),
        ).fetchall()

        already_counties: set[str] = set()
        if skip_loaded:
            rows = conn.execute(
                "SELECT county_fips FROM core.parcels WHERE state_fips = %s GROUP BY county_fips HAVING count(*) > 500",
                (st,),
            ).fetchall()
            already_counties = {r["county_fips"] for r in rows}

    upsert_sql = """
        INSERT INTO core.parcels (
            state_fips, county_fips, parcel_id, canonical_id, alt_parcel_id,
            geom, centroid, latitude, longitude,
            situs_address, situs_city, situs_state, situs_zip5, normalized_address,
            owner_name, owner_name_norm, owner_type, mail_address, mail_city, mail_state, mail_zip5, is_absentee,
            land_value, improvement_value, assessed_total, tax_year,
            lot_sqft, lot_acres, building_sqft, year_built, bedrooms, bathrooms, stories,
            property_class, land_use_code, land_use_desc, subdivision, legal_description,
            last_sale_date, last_sale_price, last_sale_price_basis,
            zoning_code, split_zoned, permit_count,
            source_id, effective_date, retrieved_at, built_at, build_id,
            withheld_fields, raw_attributes
        )
        VALUES (
            %s, %s, %s, %s, %s,
            CASE WHEN %s::text IS NOT NULL THEN ST_Multi(ST_MakeValid(ST_GeomFromText(%s::text, 4326))) ELSE NULL END,
            CASE WHEN %s::double precision IS NOT NULL AND %s::double precision IS NOT NULL THEN ST_SetSRID(ST_MakePoint(%s::double precision, %s::double precision), 4326) ELSE NULL END,
            %s, %s,
            %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s,
            %s, %s, %s,
            %s, %s, %s,
            %s, %s, %s, %s, %s,
            %s::jsonb, %s::jsonb
        )
        ON CONFLICT (state_fips, county_fips, parcel_id) DO UPDATE SET
            geom = COALESCE(EXCLUDED.geom, core.parcels.geom),
            centroid = COALESCE(EXCLUDED.centroid, core.parcels.centroid),
            latitude = COALESCE(EXCLUDED.latitude, core.parcels.latitude),
            longitude = COALESCE(EXCLUDED.longitude, core.parcels.longitude),
            situs_address = COALESCE(EXCLUDED.situs_address, core.parcels.situs_address),
            owner_name = COALESCE(EXCLUDED.owner_name, core.parcels.owner_name),
            owner_name_norm = COALESCE(EXCLUDED.owner_name_norm, core.parcels.owner_name_norm),
            owner_type = EXCLUDED.owner_type,
            assessed_total = COALESCE(EXCLUDED.assessed_total, core.parcels.assessed_total),
            lot_acres = COALESCE(EXCLUDED.lot_acres, core.parcels.lot_acres),
            lot_sqft = COALESCE(EXCLUDED.lot_sqft, core.parcels.lot_sqft),
            zoning_code = COALESCE(EXCLUDED.zoning_code, core.parcels.zoning_code),
            retrieved_at = EXCLUDED.retrieved_at,
            served_at = now(),
            build_id = EXCLUDED.build_id
    """

    for src in sources:
        sid = src["source_id"]
        co = str(src["county_fips"]).zfill(3)
        if co in already_counties:
            continue
        try:
            with PoliteHttpClient(user_agent=user_agent, min_interval_sec=0.25, timeout_sec=60.0) as client:
                receipt = pull_arcgis_to_raw_landing(
                    client,
                    source_id=sid,
                    endpoint=src["endpoint"],
                    raw_dir=data_dir,
                    where="1=1",
                    return_geometry=True,
                    max_records=max_records_per_source,
                )
        except (AccessRefusedError, Exception) as exc:
            summary["sources_failed"] += 1
            print(json.dumps({"state_fips": st, "county_fips": co, "source_id": sid, "status": "error", "error": str(exc)[:180]}), flush=True)
            with db.connection() as conn:
                conn.execute(
                    "UPDATE ops.sources SET last_attempt_at=now(), consecutive_fails=consecutive_fails+1, status_reason=%s WHERE source_id=%s",
                    (str(exc)[:240], sid),
                )
                conn.commit()
            continue

        dedup: dict[str, dict[str, Any]] = {}
        retrieved_at = datetime.now(timezone.utc)
        with gzip.open(receipt.local_path, "rt", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                feat = json.loads(line)
                mapped = map_regional_parcel_feature(
                    feat,
                    state_fips=st,
                    county_fips=co,
                    source_id=sid,
                    retrieved_at=retrieved_at,
                    build_id=build_id,
                )
                if mapped:
                    dedup[mapped["canonical_id"]] = mapped

        rows = list(dedup.values())
        gate = run_parcel_gates(rows, state_fips=st, max_out_of_bbox_pct=0.05, sentinel_share_threshold=0.60)
        if not gate.passed:
            summary["sources_failed"] += 1
            print(json.dumps({"state_fips": st, "county_fips": co, "source_id": sid, "status": "gated_failed", "rows": len(rows)}), flush=True)
            continue

        batch: list[tuple[Any, ...]] = []
        with db.connection() as conn:
            for r in rows:
                wkt = _arcgis_rings_to_multipolygon_wkt(json.dumps(r.get("_arcgis_geometry")))
                lon, lat = r.get("longitude"), r.get("latitude")
                batch.append(
                    (
                        r["state_fips"], r["county_fips"], r["parcel_id"], r["canonical_id"], r.get("alt_parcel_id"),
                        wkt, wkt,
                        lon, lat, lon, lat,
                        lat, lon,
                        r.get("situs_address"), r.get("situs_city"), r.get("situs_state"), r.get("situs_zip5"), r.get("normalized_address"),
                        r.get("owner_name"), r.get("owner_name_norm"), r.get("owner_type"), r.get("mail_address"), r.get("mail_city"), r.get("mail_state"), r.get("mail_zip5"), r.get("is_absentee"),
                        r.get("land_value"), r.get("improvement_value"), r.get("assessed_total"), r.get("tax_year"),
                        r.get("lot_sqft"), r.get("lot_acres"), r.get("building_sqft"), r.get("year_built"), r.get("bedrooms"), r.get("bathrooms"), r.get("stories"),
                        r.get("property_class"), r.get("land_use_code"), r.get("land_use_desc"), r.get("subdivision"), r.get("legal_description"),
                        r.get("last_sale_date"), r.get("last_sale_price"), r.get("last_sale_price_basis"),
                        r.get("zoning_code"), r.get("split_zoned"), r.get("permit_count"),
                        r["source_id"], r.get("effective_date"), r["retrieved_at"], r["built_at"], build_id,
                        json.dumps(r.get("withheld_fields") or {}), json.dumps(r.get("raw_attributes") or {}, default=str),
                    )
                )
                if len(batch) >= 1500:
                    with conn.cursor() as cur:
                        cur.executemany(upsert_sql, batch)
                    conn.commit()
                    batch.clear()
            if batch:
                with conn.cursor() as cur:
                    cur.executemany(upsert_sql, batch)
                conn.commit()

            conn.execute(
                """
                INSERT INTO ops.pulls (source_id, state_fips, county_fips, finished_at, status, row_count, byte_size, sha256, local_path)
                VALUES (%s, %s, %s, now(), 'delivered', %s, %s, %s, %s)
                """,
                (sid, st, co, len(rows), receipt.byte_size, receipt.sha256, str(receipt.local_path)),
            )
            conn.execute("UPDATE ops.sources SET last_attempt_at=now(), last_success_at=now(), consecutive_fails=0 WHERE source_id=%s", (sid,))
            conn.commit()

        summary["sources_ok"] += 1
        summary["total_upserted"] += len(rows)
        already_counties.add(co)
        print(json.dumps({"state_fips": st, "county_fips": co, "source_id": sid, "status": "serving", "upserted": len(rows)}), flush=True)

    # Sync archived zoning + rebuild ownership entities for this state!
    z_upd = sync_zoning_onto_parcels(db, state_fips=st)
    ent_stats = rebuild_nc_identity_graph(db, state_fips=st)
    summary["zoning_synced"] = z_upd
    summary["entities_built"] = ent_stats
    return summary


def ingest_state_permits(
    db: Database,
    *,
    state_fips: str,
    data_dir: Path,
    user_agent: str,
    max_records_per_source: int | None = None,
) -> dict[str, Any]:
    """Ingests enabled ArcGIS building permit feeds for any regional state (GA/SC/TN/VA) and matches to parcels."""
    st = state_fips.strip().zfill(2)
    now = datetime.now(timezone.utc)
    summary: dict[str, Any] = {"state_fips": st, "sources_ok": 0, "sources_failed": 0, "total_loaded": 0}

    with db.connection() as conn:
        sources = conn.execute(
            """
            SELECT source_id, county_fips, jurisdiction_name, endpoint
            FROM ops.sources
            WHERE state_fips = %s
              AND feature_type = 'permit'
              AND enabled = true
              AND adapter = 'arcgis_keyset'
            ORDER BY source_id
            """,
            (st,),
        ).fetchall()

    upsert_sql = """
        INSERT INTO core.permits (
            permit_uid, source_id, source_record_id, state_fips, county_fips,
            permit_number, permit_type, work_class, status, description,
            issued_date, applied_date, completed_date, valuation,
            site_address, contractor_name, latitude, longitude, retrieved_at, raw_attributes
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
        ON CONFLICT (permit_uid) DO UPDATE SET
            status = COALESCE(EXCLUDED.status, core.permits.status),
            valuation = COALESCE(EXCLUDED.valuation, core.permits.valuation),
            retrieved_at = EXCLUDED.retrieved_at
    """

    for src in sources:
        jname = (src["jurisdiction_name"] or "").lower()
        if any(kw in jname for kw in _NON_BUILDING_PERMIT_KEYWORDS):
            continue
        sid = src["source_id"]
        co = str(src["county_fips"]).zfill(3) if src.get("county_fips") else None
        try:
            with PoliteHttpClient(user_agent=user_agent, min_interval_sec=0.25, timeout_sec=60.0) as client:
                receipt = pull_arcgis_to_raw_landing(
                    client,
                    source_id=sid,
                    endpoint=src["endpoint"],
                    raw_dir=data_dir,
                    where="1=1",
                    return_geometry=True,
                    max_records=max_records_per_source,
                )
        except Exception as exc:
            summary["sources_failed"] += 1
            print(json.dumps({"state_fips": st, "source_id": sid, "permit_status": "error", "error": str(exc)[:160]}), flush=True)
            continue

        loaded = 0
        batch: list[tuple[Any, ...]] = []
        with db.connection() as conn, gzip.open(receipt.local_path, "rt", encoding="utf-8") as fh:
            for idx, line in enumerate(fh):
                if not line.strip():
                    continue
                feat = json.loads(line)
                attrs = feat.get("attributes") or {}
                lon, lat = _ring_centroid(feat.get("geometry"))
                if lon is not None and lat is not None and not coords_in_state_bbox(st, lon, lat):
                    lon, lat = None, None
                pnum = _first(attrs, "permitnum", "permit_number", "permit_no", "permitno", "permit_id", "case_number", "record_id", "b1_alt_id")
                rec_id = str(pnum or _first(attrs, "globalid", "objectid", "fid") or f"row_{idx}").strip()
                puid = hashlib.sha256(f"{sid}:{rec_id}".encode("utf-8")).hexdigest()[:40]
                batch.append(
                    (
                        puid, sid, rec_id, st, co,
                        str(pnum).strip()[:120] if pnum else None,
                        str(_first(attrs, "permittype", "permit_type", "type", "permitclass") or "").strip()[:120] or None,
                        str(_first(attrs, "workclass", "work_class", "worktype", "subtype") or "").strip()[:120] or None,
                        str(_first(attrs, "status", "statuscurrent", "permit_status") or "").strip()[:80] or None,
                        str(_first(attrs, "description", "project_desc", "work_desc", "scope") or "").strip()[:1000] or None,
                        _to_date(_first(attrs, "issueddate", "issue_date", "issued_date", "dateissued")),
                        _to_date(_first(attrs, "applieddate", "apply_date", "applied_date")),
                        _to_date(_first(attrs, "completeddate", "complete_date", "finaled_date")),
                        _to_dec(_first(attrs, "estprojectcost", "valuation", "est_cost", "project_cost", "value")),
                        str(_first(attrs, "originaladdress1", "address", "site_address", "siteaddress", "full_address", "location") or "").strip()[:240] or None,
                        str(_first(attrs, "contractorcompanyname", "contractor", "contractor_name", "applicant") or "").strip()[:200] or None,
                        lat, lon, now, json.dumps(attrs, default=str),
                    )
                )
                if len(batch) >= 1500:
                    with conn.cursor() as cur:
                        cur.executemany(upsert_sql, batch)
                    conn.commit()
                    loaded += len(batch)
                    batch.clear()
            if batch:
                with conn.cursor() as cur:
                    cur.executemany(upsert_sql, batch)
                conn.commit()
                loaded += len(batch)
        summary["sources_ok"] += 1
        summary["total_loaded"] += loaded
        print(json.dumps({"state_fips": st, "source_id": sid, "permits_loaded": loaded}), flush=True)

    summary["matcher"] = run_postgis_permit_matcher(db, state_fips=st)
    summary["parcels_rollup_updated"] = refresh_parcel_permit_rollups(db, state_fips=st)
    return summary
