"""Unified Residential & Commercial Active Listings Collector & Parcel Matcher.

Supports unrestricted internal storage of residential, commercial, industrial,
retail, office, multifamily, and land listings with asking price, listing agent,
brokerage, full price/status change history, and automatic spatial + address
matching onto ``core.parcels``.

Supported ingestion connectors:
  - RentCast API (``RENTCAST_API_KEY``): residential, multifamily, land, select CRE
  - RESO Web API / IDX (``RESO_API_URL``, ``RESO_API_TOKEN``): Canopy MLS, Triangle MLS,
    Bridge Interactive, SimplyRETS
  - Apify Datasets/Actors (``APIFY_API_TOKEN``): Crexi, LoopNet, Zillow, Realtor
  - Universal CSV / JSON / JSONL drop-in importer: Canopy/Triangle MLS, Crexi,
    LoopNet, and CoStar exports
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import httpx

from pzil.db import Database

STATE_ABBR_TO_FIPS: dict[str, str] = {
    "NC": "37",
    "GA": "13",
    "SC": "45",
    "TN": "47",
    "VA": "51",
}
STATE_FIPS_TO_ABBR: dict[str, str] = {v: k for k, v in STATE_ABBR_TO_FIPS.items()}

NC_PRIORITY_CITIES: tuple[str, ...] = (
    "Charlotte",
    "Raleigh",
    "Durham",
    "Greensboro",
    "Winston-Salem",
    "Asheville",
    "Wilmington",
    "Cary",
    "Fayetteville",
    "Chapel Hill",
    "Huntersville",
    "Concord",
    "Mooresville",
    "Gastonia",
    "Apex",
    "Wake Forest",
    "High Point",
    "Greenville",
    "Hickory",
    "Cornelius",
)


@dataclass(slots=True)
class ListingRecord:
    source_name: str
    source_listing_id: str
    address_raw: str
    state_fips: str = "37"
    asset_class: str = "residential"
    property_type: str | None = None
    listing_type: str = "for_sale"
    status: str = "active"
    mls_number: str | None = None
    asking_price: Decimal | None = None
    original_price: Decimal | None = None
    price_per_sqft: Decimal | None = None
    lease_rate_psf: Decimal | None = None
    lease_type: str | None = None
    cap_rate: Decimal | None = None
    noi: Decimal | None = None
    unit: str | None = None
    city: str | None = None
    county_fips: str | None = None
    zip5: str | None = None
    lat: float | None = None
    lon: float | None = None
    building_sqft: Decimal | None = None
    lot_sqft: Decimal | None = None
    bedrooms: Decimal | None = None
    bathrooms: Decimal | None = None
    units: int | None = None
    year_built: int | None = None
    zoning_raw: str | None = None
    agent_name: str | None = None
    agent_email: str | None = None
    agent_phone: str | None = None
    agent_license_no: str | None = None
    brokerage_name: str | None = None
    brokerage_phone: str | None = None
    co_agent_name: str | None = None
    listing_url: str | None = None
    headline: str | None = None
    description: str | None = None
    listed_date: date | None = None
    days_on_market: int | None = None
    source_updated_at: datetime | None = None
    raw_json: dict[str, Any] = field(default_factory=dict)

    @property
    def listing_uid(self) -> str:
        raw = f"{self.source_name.strip().lower()}::{self.source_listing_id.strip()}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def normalize_address(addr: str | None) -> str | None:
    if not addr:
        return None
    s = re.sub(r"[^A-Za-z0-9\s]", " ", addr.upper())
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return None
    # Light street-suffix normalization for parcel joins
    repl = {
        " STREET": " ST",
        " ROAD": " RD",
        " DRIVE": " DR",
        " AVENUE": " AVE",
        " BOULEVARD": " BLVD",
        " LANE": " LN",
        " COURT": " CT",
        " CIRCLE": " CIR",
        " PARKWAY": " PKWY",
        " HIGHWAY": " HWY",
        " PLACE": " PL",
        " TERRACE": " TER",
        " TRAIL": " TRL",
    }
    for old, new in repl.items():
        if s.endswith(old):
            s = s[: -len(old)] + new
    return s


def classify_asset_class(raw_type: str | None, default: str = "residential") -> str:
    if not raw_type:
        return default
    t = raw_type.strip().lower()
    if any(k in t for k in ("mixed use", "mixed-use", "live/work")):
        return "mixed_use"
    if any(k in t for k in ("industrial", "warehouse", "flex", "manufactur", "distribution", "self storage", "self-storage")):
        return "industrial"
    if any(k in t for k in ("retail", "strip", "nnn", "shopping", "restaurant", "car wash", "gas station", "c-store")):
        return "retail"
    if any(k in t for k in ("office", "medical", "cowork")):
        return "office"
    if any(k in t for k in ("multi-family", "multifamily", "multi family", "apartment", "duplex", "triplex", "quadplex", "fourplex")):
        return "multifamily"
    if any(k in t for k in ("land", "lot", "acre", "farm", "timber", "vacant")):
        return "land"
    if any(k in t for k in ("commercial", "hospitality", "hotel", "motel", "business", "special")):
        return "commercial"
    if any(k in t for k in ("single", "sfr", "condo", "townhouse", "townhome", "residential", "home", "house", "mobile", "manufactured")):
        return "residential"
    return default


def normalize_status(raw: str | None) -> str:
    if not raw:
        return "active"
    s = raw.strip().lower()
    if "active" in s or s in ("for sale", "for_sale", "available", "new", "open", "on market"):
        return "active"
    if "under contract" in s or "contingent" in s:
        return "under_contract"
    if "pending" in s:
        return "pending"
    if "sold" in s or "closed" in s:
        return "sold"
    if "leased" in s or "rented" in s:
        return "leased"
    if "expired" in s:
        return "expired"
    if "withdrawn" in s or "cancel" in s:
        return "withdrawn"
    return "off_market"


def _dec(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    if isinstance(val, Decimal):
        return val
    s = str(val).strip().replace("$", "").replace(",", "").replace("%", "")
    if not s or s.lower() in ("none", "null", "n/a", "unpriced", "call", "negotiable"):
        return None
    try:
        d = Decimal(s)
        return d if d.is_finite() else None
    except InvalidOperation:
        return None


def _int(val: Any) -> int | None:
    d = _dec(val)
    return int(d) if d is not None else None


def _float(val: Any) -> float | None:
    d = _dec(val)
    return float(d) if d is not None else None


def _date(val: Any) -> date | None:
    if val is None or val == "":
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y/%m/%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%fZ"):
        try:
            return datetime.strptime(s[:26], fmt).date()
        except ValueError:
            continue
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        try:
            return date.fromisoformat(s[:10])
        except ValueError:
            return None
    return None


def _zip5(val: Any) -> str | None:
    if not val:
        return None
    m = re.search(r"(\d{5})", str(val))
    return m.group(1) if m else None


def _state_fips(val: Any, default: str = "37") -> str:
    if not val:
        return default
    s = str(val).strip().upper()
    if s in STATE_ABBR_TO_FIPS:
        return STATE_ABBR_TO_FIPS[s]
    if s.isdigit() and len(s) <= 2:
        return s.zfill(2)
    return default


def upsert_listings(db: Database, records: list[ListingRecord]) -> dict[str, int]:
    """Upsert normalized listings and log price/status change events unrestricted."""
    if not records:
        return {"inserted": 0, "updated": 0, "events_logged": 0}

    inserted = 0
    updated = 0
    events_logged = 0

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        for rec in records:
            uid = rec.listing_uid
            addr_norm = normalize_address(rec.address_raw)
            ppsf = rec.price_per_sqft
            if ppsf is None and rec.asking_price and rec.building_sqft and rec.building_sqft > 0:
                ppsf = (rec.asking_price / rec.building_sqft).quantize(Decimal("0.01"))

            existing = conn.execute(
                "SELECT asking_price, status FROM market.listings WHERE listing_uid = %s",
                (uid,),
            ).fetchone()

            conn.execute(
                """
                INSERT INTO market.listings (
                    listing_uid, source_name, source_listing_id, mls_number,
                    asset_class, property_type, listing_type, status,
                    asking_price, original_price, price_per_sqft,
                    lease_rate_psf, lease_type, cap_rate, noi,
                    address_raw, address_norm, unit, city, state_fips, county_fips, zip5,
                    lat, lon, geom,
                    building_sqft, lot_sqft, bedrooms, bathrooms, units, year_built, zoning_raw,
                    agent_name, agent_email, agent_phone, agent_license_no,
                    brokerage_name, brokerage_phone, co_agent_name,
                    listing_url, headline, description, listed_date, days_on_market,
                    source_updated_at, raw_json, last_seen_at
                )
                VALUES (
                    %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s,
                    %s::double precision, %s::double precision,
                    CASE WHEN %s::double precision IS NOT NULL AND %s::double precision IS NOT NULL
                         THEN ST_SetSRID(ST_MakePoint(%s::double precision, %s::double precision), 4326)
                         ELSE NULL END,
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s::jsonb, now()
                )
                ON CONFLICT (listing_uid) DO UPDATE SET
                    mls_number        = COALESCE(EXCLUDED.mls_number, market.listings.mls_number),
                    asset_class       = EXCLUDED.asset_class,
                    property_type     = COALESCE(EXCLUDED.property_type, market.listings.property_type),
                    listing_type      = EXCLUDED.listing_type,
                    status            = EXCLUDED.status,
                    asking_price      = COALESCE(EXCLUDED.asking_price, market.listings.asking_price),
                    original_price    = COALESCE(market.listings.original_price, EXCLUDED.original_price, EXCLUDED.asking_price),
                    price_per_sqft    = COALESCE(EXCLUDED.price_per_sqft, market.listings.price_per_sqft),
                    lease_rate_psf    = COALESCE(EXCLUDED.lease_rate_psf, market.listings.lease_rate_psf),
                    lease_type        = COALESCE(EXCLUDED.lease_type, market.listings.lease_type),
                    cap_rate          = COALESCE(EXCLUDED.cap_rate, market.listings.cap_rate),
                    noi               = COALESCE(EXCLUDED.noi, market.listings.noi),
                    address_raw       = EXCLUDED.address_raw,
                    address_norm      = COALESCE(EXCLUDED.address_norm, market.listings.address_norm),
                    city              = COALESCE(EXCLUDED.city, market.listings.city),
                    zip5              = COALESCE(EXCLUDED.zip5, market.listings.zip5),
                    lat               = COALESCE(EXCLUDED.lat, market.listings.lat),
                    lon               = COALESCE(EXCLUDED.lon, market.listings.lon),
                    geom              = COALESCE(EXCLUDED.geom, market.listings.geom),
                    building_sqft     = COALESCE(EXCLUDED.building_sqft, market.listings.building_sqft),
                    lot_sqft          = COALESCE(EXCLUDED.lot_sqft, market.listings.lot_sqft),
                    bedrooms          = COALESCE(EXCLUDED.bedrooms, market.listings.bedrooms),
                    bathrooms         = COALESCE(EXCLUDED.bathrooms, market.listings.bathrooms),
                    units             = COALESCE(EXCLUDED.units, market.listings.units),
                    year_built        = COALESCE(EXCLUDED.year_built, market.listings.year_built),
                    zoning_raw        = COALESCE(EXCLUDED.zoning_raw, market.listings.zoning_raw),
                    agent_name        = COALESCE(EXCLUDED.agent_name, market.listings.agent_name),
                    agent_email       = COALESCE(EXCLUDED.agent_email, market.listings.agent_email),
                    agent_phone       = COALESCE(EXCLUDED.agent_phone, market.listings.agent_phone),
                    agent_license_no  = COALESCE(EXCLUDED.agent_license_no, market.listings.agent_license_no),
                    brokerage_name    = COALESCE(EXCLUDED.brokerage_name, market.listings.brokerage_name),
                    brokerage_phone   = COALESCE(EXCLUDED.brokerage_phone, market.listings.brokerage_phone),
                    co_agent_name     = COALESCE(EXCLUDED.co_agent_name, market.listings.co_agent_name),
                    listing_url       = COALESCE(EXCLUDED.listing_url, market.listings.listing_url),
                    headline          = COALESCE(EXCLUDED.headline, market.listings.headline),
                    description       = COALESCE(EXCLUDED.description, market.listings.description),
                    listed_date       = COALESCE(EXCLUDED.listed_date, market.listings.listed_date),
                    days_on_market    = COALESCE(EXCLUDED.days_on_market, market.listings.days_on_market),
                    source_updated_at = COALESCE(EXCLUDED.source_updated_at, market.listings.source_updated_at),
                    raw_json          = EXCLUDED.raw_json,
                    last_seen_at      = now()
                """,
                (
                    uid, rec.source_name, rec.source_listing_id, rec.mls_number,
                    rec.asset_class, rec.property_type, rec.listing_type, rec.status,
                    rec.asking_price, rec.original_price or rec.asking_price, ppsf,
                    rec.lease_rate_psf, rec.lease_type, rec.cap_rate, rec.noi,
                    rec.address_raw, addr_norm, rec.unit, rec.city, rec.state_fips, rec.county_fips, rec.zip5,
                    rec.lat, rec.lon, rec.lon, rec.lat, rec.lon, rec.lat,
                    rec.building_sqft, rec.lot_sqft, rec.bedrooms, rec.bathrooms, rec.units, rec.year_built, rec.zoning_raw,
                    rec.agent_name, rec.agent_email, rec.agent_phone, rec.agent_license_no,
                    rec.brokerage_name, rec.brokerage_phone, rec.co_agent_name,
                    rec.listing_url, rec.headline, rec.description, rec.listed_date, rec.days_on_market,
                    rec.source_updated_at, json.dumps(rec.raw_json or {}, default=str),
                ),
            )

            if existing is None:
                inserted += 1
                conn.execute(
                    """
                    INSERT INTO market.listing_events (listing_uid, event_type, new_price, new_status)
                    VALUES (%s, 'first_seen', %s, %s)
                    """,
                    (uid, rec.asking_price, rec.status),
                )
                events_logged += 1
            else:
                updated += 1
                old_price = existing.get("asking_price")
                old_status = existing.get("status")
                if rec.asking_price is not None and old_price is not None and Decimal(str(old_price)) != rec.asking_price:
                    conn.execute(
                        """
                        INSERT INTO market.listing_events (listing_uid, event_type, old_price, new_price, old_status, new_status)
                        VALUES (%s, 'price_change', %s, %s, %s, %s)
                        """,
                        (uid, old_price, rec.asking_price, old_status, rec.status),
                    )
                    events_logged += 1
                if old_status and old_status != rec.status:
                    conn.execute(
                        """
                        INSERT INTO market.listing_events (listing_uid, event_type, old_price, new_price, old_status, new_status)
                        VALUES (%s, 'status_change', %s, %s, %s, %s)
                        """,
                        (uid, old_price, rec.asking_price, old_status, rec.status),
                    )
                    events_logged += 1
        conn.commit()

    return {"inserted": inserted, "updated": updated, "events_logged": events_logged}


def match_listings_to_parcels(db: Database, *, state_fips: str = "37") -> dict[str, int]:
    """Attach canonical_id + county_fips from core.parcels onto unmatched market.listings."""
    st = state_fips.strip().zfill(2)
    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        # Pass 1: exact point-in-polygon match
        c1 = conn.execute(
            """
            UPDATE market.listings l
            SET canonical_id = m.canonical_id,
                county_fips = COALESCE(l.county_fips, m.county_fips),
                match_method = 'spatial_contains',
                match_confidence = 0.980
            FROM (
                SELECT DISTINCT ON (l2.listing_uid)
                    l2.listing_uid, p.canonical_id, p.county_fips
                FROM market.listings l2
                JOIN core.parcels p
                  ON p.state_fips = l2.state_fips
                 AND p.geom IS NOT NULL
                 AND p.geom && l2.geom
                 AND ST_Contains(p.geom, l2.geom)
                WHERE l2.state_fips = %s
                  AND l2.canonical_id IS NULL
                  AND l2.geom IS NOT NULL
                ORDER BY l2.listing_uid, p.lot_sqft ASC NULLS LAST
            ) m
            WHERE l.listing_uid = m.listing_uid
            """,
            (st,),
        ).rowcount

        # Pass 1b: nearest parcel within 35m for curb / road-centerline listing pins
        c1b = conn.execute(
            """
            UPDATE market.listings l
            SET canonical_id = m.canonical_id,
                county_fips = COALESCE(l.county_fips, m.county_fips),
                match_method = 'nearest_35m',
                match_confidence = 0.940
            FROM (
                SELECT
                    l2.listing_uid,
                    np.canonical_id,
                    np.county_fips
                FROM market.listings l2
                CROSS JOIN LATERAL (
                    SELECT p.canonical_id, p.county_fips
                    FROM core.parcels p
                    WHERE p.state_fips = %s
                      AND p.geom IS NOT NULL
                      AND ST_DWithin(p.geom, l2.geom, 0.00038)
                    ORDER BY p.geom <-> l2.geom
                    LIMIT 1
                ) np
                WHERE l2.state_fips = %s
                  AND l2.canonical_id IS NULL
                  AND l2.geom IS NOT NULL
            ) m
            WHERE l.listing_uid = m.listing_uid
            """,
            (st, st),
        ).rowcount

        # Pass 2: normalized address + zip5 match
        c2 = conn.execute(
            """
            UPDATE market.listings l
            SET canonical_id = m.canonical_id,
                county_fips = COALESCE(l.county_fips, m.county_fips),
                lat = COALESCE(l.lat, m.latitude),
                lon = COALESCE(l.lon, m.longitude),
                geom = COALESCE(l.geom, CASE WHEN m.longitude IS NOT NULL AND m.latitude IS NOT NULL THEN ST_SetSRID(ST_MakePoint(m.longitude, m.latitude), 4326) ELSE NULL END),
                match_method = 'address_exact',
                match_confidence = 0.900
            FROM (
                SELECT DISTINCT ON (l2.listing_uid)
                    l2.listing_uid, p.canonical_id, p.county_fips, p.latitude, p.longitude
                FROM market.listings l2
                JOIN core.parcels p
                  ON p.state_fips = l2.state_fips
                 AND p.situs_zip5 = l2.zip5
                 AND upper(regexp_replace(coalesce(p.situs_address, ''), '[^A-Za-z0-9 ]', ' ', 'g'))
                     LIKE left(l2.address_norm, 20) || '%%'
                WHERE l2.state_fips = %s
                  AND l2.canonical_id IS NULL
                  AND l2.address_norm IS NOT NULL
                  AND l2.zip5 IS NOT NULL
                ORDER BY l2.listing_uid, p.assessed_total DESC NULLS LAST
            ) m
            WHERE l.listing_uid = m.listing_uid
            """,
            (st,),
        ).rowcount
        conn.commit()
    return {"spatial_matched": int(c1 or 0), "nearest_35m_matched": int(c1b or 0), "address_matched": int(c2 or 0)}


# -----------------------------------------------------------------------------
# Provider 1: RentCast API (Residential, Multifamily, Land, Select Commercial)
# -----------------------------------------------------------------------------

def parse_rentcast_item(item: dict[str, Any], *, listing_type: str = "for_sale") -> ListingRecord | None:
    lid = str(item.get("id") or item.get("mlsNumber") or "").strip()
    addr = str(item.get("formattedAddress") or item.get("addressLine1") or "").strip()
    if not lid or not addr:
        return None
    agent = item.get("listingAgent") or {}
    office = item.get("listingOffice") or {}
    prop_type = item.get("propertyType")
    return ListingRecord(
        source_name="rentcast",
        source_listing_id=lid,
        mls_number=item.get("mlsNumber"),
        asset_class=classify_asset_class(prop_type, default="residential"),
        property_type=prop_type,
        listing_type=listing_type,
        status=normalize_status(item.get("status")),
        asking_price=_dec(item.get("price")),
        address_raw=addr,
        unit=item.get("addressLine2"),
        city=item.get("city"),
        state_fips=_state_fips(item.get("state"), default="37"),
        county_fips=None,
        zip5=_zip5(item.get("zipCode")),
        lat=_float(item.get("latitude")),
        lon=_float(item.get("longitude")),
        building_sqft=_dec(item.get("squareFootage")),
        lot_sqft=_dec(item.get("lotSize")),
        bedrooms=_dec(item.get("bedrooms")),
        bathrooms=_dec(item.get("bathrooms")),
        year_built=_int(item.get("yearBuilt")),
        agent_name=agent.get("name"),
        agent_email=agent.get("email"),
        agent_phone=agent.get("phone"),
        brokerage_name=office.get("name"),
        brokerage_phone=office.get("phone"),
        listed_date=_date(item.get("listedDate")),
        days_on_market=_int(item.get("daysOnMarket")),
        raw_json=item,
    )


def ingest_rentcast_listings(
    db: Database,
    *,
    api_key: str,
    state_fips: str = "37",
    cities: list[str] | None = None,
    listing_type: str = "for_sale",
    status: str = "Active",
    limit_per_city: int = 500,
) -> dict[str, Any]:
    if not api_key:
        raise RuntimeError("RENTCAST_API_KEY is not configured in .env")
    st_abbr = STATE_FIPS_TO_ABBR.get(state_fips.zfill(2), "NC")
    endpoint = (
        "https://api.rentcast.io/v1/listings/sale"
        if listing_type == "for_sale"
        else "https://api.rentcast.io/v1/listings/rental/long-term"
    )
    target_cities = cities or (list(NC_PRIORITY_CITIES) if st_abbr == "NC" else [None])
    total_inserted = 0
    total_updated = 0
    total_events = 0
    fetched = 0

    with httpx.Client(timeout=30.0, headers={"X-Api-Key": api_key, "Accept": "application/json"}) as client:
        for city in target_cities:
            offset = 0
            while offset < limit_per_city:
                page_size = min(500, limit_per_city - offset)
                params: dict[str, Any] = {"state": st_abbr, "status": status, "limit": page_size, "offset": offset}
                if city:
                    params["city"] = city
                resp = client.get(endpoint, params=params)
                if resp.status_code in (401, 403):
                    raise RuntimeError(f"RentCast auth/billing error ({resp.status_code}): {resp.text[:240]}")
                resp.raise_for_status()
                items = resp.json()
                if not isinstance(items, list) or not items:
                    break
                fetched += len(items)
                recs = [r for it in items if (r := parse_rentcast_item(it, listing_type=listing_type)) is not None]
                res = upsert_listings(db, recs)
                total_inserted += res["inserted"]
                total_updated += res["updated"]
                total_events += res["events_logged"]
                if len(items) < page_size:
                    break
                offset += page_size

    matched = match_listings_to_parcels(db, state_fips=state_fips)
    return {
        "provider": "rentcast",
        "state_fips": state_fips,
        "fetched": fetched,
        "inserted": total_inserted,
        "updated": total_updated,
        "events_logged": total_events,
        **matched,
    }


# -----------------------------------------------------------------------------
# Provider 2: RESO Web API (Canopy MLS / Triangle MLS / Bridge / SimplyRETS)
# -----------------------------------------------------------------------------

def parse_reso_item(item: dict[str, Any], *, source_name: str = "reso_mls") -> ListingRecord | None:
    lid = str(item.get("ListingKey") or item.get("ListingId") or "").strip()
    addr = str(
        item.get("UnparsedAddress")
        or " ".join(
            str(x) for x in (item.get("StreetNumber"), item.get("StreetDirPrefix"), item.get("StreetName"), item.get("StreetSuffix"))
            if x
        )
    ).strip()
    if not lid or not addr:
        return None
    prop_type = item.get("PropertySubType") or item.get("PropertyType")
    lt = "for_lease" if "lease" in str(item.get("PropertyType") or "").lower() else "for_sale"
    return ListingRecord(
        source_name=source_name,
        source_listing_id=lid,
        mls_number=str(item.get("ListingId") or "") or None,
        asset_class=classify_asset_class(prop_type, default="residential"),
        property_type=prop_type,
        listing_type=lt,
        status=normalize_status(item.get("StandardStatus") or item.get("MlsStatus")),
        asking_price=_dec(item.get("ListPrice")),
        original_price=_dec(item.get("OriginalListPrice")),
        address_raw=addr,
        unit=item.get("UnitNumber"),
        city=item.get("City"),
        state_fips=_state_fips(item.get("StateOrProvince"), default="37"),
        zip5=_zip5(item.get("PostalCode")),
        lat=_float(item.get("Latitude")),
        lon=_float(item.get("Longitude")),
        building_sqft=_dec(item.get("LivingArea") or item.get("BuildingAreaTotal")),
        lot_sqft=_dec(item.get("LotSizeSquareFeet")),
        bedrooms=_dec(item.get("BedroomsTotal")),
        bathrooms=_dec(item.get("BathroomsTotalInteger") or item.get("BathroomsFull")),
        units=_int(item.get("NumberOfUnitsTotal")),
        year_built=_int(item.get("YearBuilt")),
        zoning_raw=item.get("Zoning"),
        agent_name=item.get("ListAgentFullName"),
        agent_email=item.get("ListAgentEmail"),
        agent_phone=item.get("ListAgentDirectPhone") or item.get("ListAgentOfficePhone"),
        agent_license_no=item.get("ListAgentStateLicense"),
        brokerage_name=item.get("ListOfficeName"),
        brokerage_phone=item.get("ListOfficePhone"),
        co_agent_name=item.get("CoListAgentFullName"),
        listing_url=item.get("VirtualTourURLUnbranded"),
        description=item.get("PublicRemarks"),
        listed_date=_date(item.get("ListingContractDate") or item.get("OnMarketDate")),
        days_on_market=_int(item.get("DaysOnMarket")),
        raw_json=item,
    )


def ingest_reso_listings(
    db: Database,
    *,
    base_url: str,
    token: str,
    state_fips: str = "37",
    source_name: str = "reso_mls",
    max_records: int = 10000,
) -> dict[str, Any]:
    if not base_url or not token:
        raise RuntimeError("RESO_API_URL and RESO_API_TOKEN must be set in .env")
    st_abbr = STATE_FIPS_TO_ABBR.get(state_fips.zfill(2), "NC")
    url = base_url.rstrip("/")
    if not url.endswith("/Property"):
        url = f"{url}/Property"

    fetched = 0
    total_inserted = 0
    total_updated = 0
    total_events = 0
    next_url: str | None = url
    params: dict[str, Any] | None = {
        "$filter": f"StateOrProvince eq '{st_abbr}' and StandardStatus eq 'Active'",
        "$top": 200,
    }

    with httpx.Client(timeout=30.0, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}) as client:
        while next_url and fetched < max_records:
            resp = client.get(next_url, params=params)
            resp.raise_for_status()
            payload = resp.json()
            items = payload.get("value", []) if isinstance(payload, dict) else payload
            if not items:
                break
            fetched += len(items)
            recs = [r for it in items if (r := parse_reso_item(it, source_name=source_name)) is not None]
            res = upsert_listings(db, recs)
            total_inserted += res["inserted"]
            total_updated += res["updated"]
            total_events += res["events_logged"]
            next_url = payload.get("@odata.nextLink") if isinstance(payload, dict) else None
            params = None

    matched = match_listings_to_parcels(db, state_fips=state_fips)
    return {
        "provider": source_name,
        "state_fips": state_fips,
        "fetched": fetched,
        "inserted": total_inserted,
        "updated": total_updated,
        "events_logged": total_events,
        **matched,
    }


# -----------------------------------------------------------------------------
# Provider 3: Universal Dict / CSV / JSON / Apify Normalizer (Crexi, LoopNet, MLS)
# -----------------------------------------------------------------------------

_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "id": ("id", "listing_id", "listingId", "propertyId", "mls", "mls_number", "mlsNumber", "ListingId", "ListingKey", "url", "detailUrl"),
    "mls": ("mls_number", "mlsNumber", "mls", "ListingId", "MLS#", "MLS Number"),
    "address": ("address", "streetAddress", "formattedAddress", "Address", "Property Address", "Street Address", "UnparsedAddress", "fullAddress", "location"),
    "city": ("city", "City", "municipality"),
    "state": ("state", "State", "stateCode", "StateOrProvince"),
    "zip": ("zip", "zipCode", "postalCode", "PostalCode", "Zip", "ZIP"),
    "price": ("price", "askingPrice", "asking_price", "listPrice", "ListPrice", "Price", "Asking Price", "salePrice", "unformattedPrice"),
    "lease_rate": ("leaseRate", "lease_rate_psf", "rentPerSqft", "Lease Rate", "ratePsf"),
    "cap_rate": ("capRate", "cap_rate", "Cap Rate", "cap"),
    "noi": ("noi", "NOI", "netOperatingIncome"),
    "property_type": ("propertyType", "property_type", "Property Type", "type", "subType", "subtype", "category", "assetType", "PropertySubType"),
    "listing_type": ("listingType", "listing_type", "transactionType", "saleOrLease", "Listing Type"),
    "status": ("status", "Status", "listingStatus", "StandardStatus"),
    "sqft": ("sqft", "squareFootage", "buildingSqft", "building_sqft", "Building Size", "LivingArea", "area", "sizeSqft", "totalSqft", "SqFt"),
    "lot_sqft": ("lotSqft", "lotSize", "lot_sqft", "Lot Size", "lotAreaValue"),
    "lot_acres": ("acres", "lotAcres", "Acres", "Lot Acres"),
    "beds": ("beds", "bedrooms", "Bedrooms", "BedroomsTotal"),
    "baths": ("baths", "bathrooms", "Bathrooms", "BathroomsTotalInteger"),
    "units": ("units", "numUnits", "Units", "NumberOfUnitsTotal"),
    "year_built": ("yearBuilt", "year_built", "Year Built", "YearBuilt"),
    "zoning": ("zoning", "Zoning", "zoningCode"),
    "lat": ("lat", "latitude", "Latitude"),
    "lon": ("lon", "lng", "longitude", "Longitude"),
    "agent_name": ("agentName", "agent_name", "brokerName", "broker_name", "listingAgent", "ListAgentFullName", "Agent", "Agent Name", "Broker", "Listing Agent", "contactName"),
    "agent_email": ("agentEmail", "agent_email", "brokerEmail", "ListAgentEmail", "Agent Email", "Email", "contactEmail"),
    "agent_phone": ("agentPhone", "agent_phone", "brokerPhone", "ListAgentDirectPhone", "Agent Phone", "Phone", "contactPhone"),
    "brokerage": ("brokerage", "brokerageName", "brokerage_name", "company", "companyName", "officeName", "ListOfficeName", "Brokerage", "Listing Office", "Firm"),
    "url": ("url", "listingUrl", "listing_url", "detailUrl", "link", "URL", "Link"),
    "headline": ("headline", "title", "name", "propertyName", "Property Name"),
    "description": ("description", "PublicRemarks", "remarks", "summary"),
    "listed_date": ("listedDate", "listed_date", "listDate", "ListingContractDate", "List Date"),
    "dom": ("daysOnMarket", "days_on_market", "dom", "DOM", "DaysOnMarket"),
}


def _pick(row: dict[str, Any], key: str) -> Any:
    for alias in _FIELD_ALIASES[key]:
        if alias in row and row[alias] not in (None, ""):
            return row[alias]
    # Case-insensitive fallback
    lower_map = {str(k).strip().lower(): v for k, v in row.items() if v not in (None, "")}
    for alias in _FIELD_ALIASES[key]:
        val = lower_map.get(alias.lower())
        if val not in (None, ""):
            return val
    return None


def parse_generic_listing(
    row: dict[str, Any],
    *,
    source_name: str = "csv_import",
    default_asset_class: str = "commercial",
    default_state_fips: str = "37",
) -> ListingRecord | None:
    addr = _pick(row, "address")
    if isinstance(addr, dict):
        addr = addr.get("full") or addr.get("street") or addr.get("address")
    addr_s = str(addr or "").strip()
    if not addr_s:
        return None

    lid = str(_pick(row, "id") or hashlib.sha1(f"{addr_s}|{row.get('price') or ''}".encode()).hexdigest()[:16]).strip()

    # Nested broker/agent dicts (Crexi / LoopNet / Apify actors)
    agent_raw = _pick(row, "agent_name")
    agent_name: str | None = None
    agent_email = _pick(row, "agent_email")
    agent_phone = _pick(row, "agent_phone")
    brokerage = _pick(row, "brokerage")
    if isinstance(agent_raw, dict):
        agent_name = agent_raw.get("name") or agent_raw.get("fullName")
        agent_email = agent_email or agent_raw.get("email")
        agent_phone = agent_phone or agent_raw.get("phone")
        brokerage = brokerage or agent_raw.get("company") or agent_raw.get("brokerage")
    elif isinstance(agent_raw, list) and agent_raw:
        first = agent_raw[0]
        if isinstance(first, dict):
            agent_name = first.get("name") or first.get("fullName")
            agent_email = agent_email or first.get("email")
            agent_phone = agent_phone or first.get("phone")
            brokerage = brokerage or first.get("company") or first.get("brokerage")
        else:
            agent_name = str(first)
    elif agent_raw:
        agent_name = str(agent_raw).strip()

    if isinstance(brokerage, dict):
        brokerage = brokerage.get("name")

    prop_type = _pick(row, "property_type")
    if isinstance(prop_type, list):
        prop_type = ", ".join(str(x) for x in prop_type)
    lt_raw = str(_pick(row, "listing_type") or "").lower()
    if "sale" in lt_raw and "lease" in lt_raw:
        listing_type = "for_sale_or_lease"
    elif "lease" in lt_raw or "rent" in lt_raw:
        listing_type = "for_lease"
    elif "auction" in lt_raw:
        listing_type = "auction"
    else:
        listing_type = "for_sale"

    lot_sqft = _dec(_pick(row, "lot_sqft"))
    if lot_sqft is None:
        acres = _dec(_pick(row, "lot_acres"))
        if acres is not None and acres > 0:
            lot_sqft = (acres * Decimal("43560")).quantize(Decimal("0.01"))

    return ListingRecord(
        source_name=source_name,
        source_listing_id=lid,
        mls_number=str(_pick(row, "mls")).strip() if _pick(row, "mls") else None,
        asset_class=classify_asset_class(str(prop_type) if prop_type else None, default=default_asset_class),
        property_type=str(prop_type).strip() if prop_type else None,
        listing_type=listing_type,
        status=normalize_status(str(_pick(row, "status") or "active")),
        asking_price=_dec(_pick(row, "price")),
        lease_rate_psf=_dec(_pick(row, "lease_rate")),
        cap_rate=_dec(_pick(row, "cap_rate")),
        noi=_dec(_pick(row, "noi")),
        address_raw=addr_s,
        city=str(_pick(row, "city")).strip() if _pick(row, "city") else None,
        state_fips=_state_fips(_pick(row, "state"), default=default_state_fips),
        zip5=_zip5(_pick(row, "zip")),
        lat=_float(_pick(row, "lat")),
        lon=_float(_pick(row, "lon")),
        building_sqft=_dec(_pick(row, "sqft")),
        lot_sqft=lot_sqft,
        bedrooms=_dec(_pick(row, "beds")),
        bathrooms=_dec(_pick(row, "baths")),
        units=_int(_pick(row, "units")),
        year_built=_int(_pick(row, "year_built")),
        zoning_raw=str(_pick(row, "zoning")).strip() if _pick(row, "zoning") else None,
        agent_name=agent_name,
        agent_email=str(agent_email).strip() if agent_email else None,
        agent_phone=str(agent_phone).strip() if agent_phone else None,
        brokerage_name=str(brokerage).strip() if brokerage else None,
        listing_url=str(_pick(row, "url")).strip() if _pick(row, "url") else None,
        headline=str(_pick(row, "headline")).strip() if _pick(row, "headline") else None,
        description=str(_pick(row, "description")).strip() if _pick(row, "description") else None,
        listed_date=_date(_pick(row, "listed_date")),
        days_on_market=_int(_pick(row, "dom")),
        raw_json=row,
    )


def ingest_apify_dataset(
    db: Database,
    *,
    api_token: str,
    dataset_id: str,
    source_name: str = "apify_crexi",
    default_asset_class: str = "commercial",
    default_state_fips: str = "37",
) -> dict[str, Any]:
    if not api_token:
        raise RuntimeError("APIFY_API_TOKEN is not configured in .env")
    url = f"https://api.apify.com/v2/datasets/{dataset_id}/items"
    with httpx.Client(timeout=60.0) as client:
        resp = client.get(url, params={"token": api_token, "clean": "true", "format": "json"})
        resp.raise_for_status()
        items = resp.json()
    recs = [
        r
        for it in (items if isinstance(items, list) else [])
        if (r := parse_generic_listing(
            it,
            source_name=source_name,
            default_asset_class=default_asset_class,
            default_state_fips=default_state_fips,
        )) is not None
    ]
    res = upsert_listings(db, recs)
    matched = match_listings_to_parcels(db, state_fips=default_state_fips)
    return {"provider": source_name, "dataset_id": dataset_id, "fetched": len(items), **res, **matched}


def import_listings_file(
    db: Database,
    file_path: Path,
    *,
    source_name: str = "csv_import",
    default_asset_class: str = "commercial",
    default_state_fips: str = "37",
) -> dict[str, Any]:
    """Import active/historical residential or commercial listings from CSV, JSON, or JSONL."""
    p = Path(file_path)
    if not p.exists():
        raise FileNotFoundError(f"Listings file not found: {p}")

    rows: list[dict[str, Any]] = []
    suffix = p.suffix.lower()
    if suffix == ".csv":
        with p.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    elif suffix == ".jsonl":
        with p.open("r", encoding="utf-8") as f:
            rows = [json.loads(line) for line in f if line.strip()]
    else:
        payload = json.loads(p.read_text(encoding="utf-8"))
        rows = payload if isinstance(payload, list) else payload.get("items", payload.get("listings", []))

    recs = [
        r
        for row in rows
        if (r := parse_generic_listing(
            row,
            source_name=source_name,
            default_asset_class=default_asset_class,
            default_state_fips=default_state_fips,
        )) is not None
    ]
    res = upsert_listings(db, recs)
    matched = match_listings_to_parcels(db, state_fips=default_state_fips)
    return {"file": str(p), "parsed": len(recs), **res, **matched}
