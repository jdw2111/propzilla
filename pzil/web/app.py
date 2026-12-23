"""FastAPI Web & REST Application for Propzilla (pzil)."""

from __future__ import annotations

from collections import OrderedDict
from decimal import Decimal
import gzip
from pathlib import Path
import threading
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from pzil.analysis.improvements import analyze_parcel_improvements
from pzil.config import Settings, load_settings
from pzil.db import Database
from pzil.queries import (
    evaluate_rule_atlas_from_db,
    find_comps,
    get_data_freshness,
    get_parcel_dossier,
    list_building_code_docs,
    resolve_owner_portfolio,
    search_building_codes,
    search_car_washes,
    search_contractors,
    search_listings,
    search_owner_portfolios,
    search_parcels,
    search_planned_projects,
    search_sales,
    search_tenants,
)
from pzil.rule_atlas.k1_screen import K1UnderwriteInputs, run_k1_teardown_screen
from pzil.web.auth import (
    SESSION_COOKIE_NAME,
    STATE_COOKIE_NAME,
    STATE_TTL_SECONDS,
    build_google_authorize_url,
    exchange_google_code,
    new_oauth_state,
    sign_token,
    verify_token,
)

STATIC_DIR = Path(__file__).parent / "static"

app = FastAPI(title="pzil — NC Regional Property Intelligence", version="0.1.0")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

_settings: Settings | None = None
_db: Database | None = None

_MVT_CACHE_MAX = 512
_mvt_cache: OrderedDict[tuple[int, int, int], tuple[bytes, bytes] | None] = OrderedDict()
_mvt_cache_lock = threading.Lock()


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = load_settings()
    return _settings


def get_db(settings: Settings = Depends(get_settings)) -> Database:
    global _db
    if _db is None:
        _db = Database.from_settings(settings, role="app")
    return _db


def _resolve_authenticated_user(request: Request, settings: Settings) -> dict[str, Any] | None:
    if settings.dev_no_auth:
        return {"email": "dev@pzil.local", "name": "Local Dev", "is_public": False}
    auth_hdr = request.headers.get("authorization", "")
    if settings.web_token and auth_hdr.startswith("Bearer "):
        import hmac

        if hmac.compare_digest(auth_hdr[7:].strip(), settings.web_token):
            return {"email": "token@pzil.internal", "name": "Bearer Token", "is_public": False}
    cookie = request.cookies.get(SESSION_COOKIE_NAME)
    payload = verify_token(cookie or "", settings.session_secret)
    if not payload or not payload.get("email"):
        return None
    email = str(payload["email"]).lower()
    if settings.allowed_emails and email not in settings.allowed_emails:
        raise HTTPException(status_code=403, detail="Email not on pzil internal allowlist")
    return {**payload, "is_public": False}


def require_user(request: Request, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    authed = _resolve_authenticated_user(request, settings)
    if authed is not None:
        return authed
    if settings.public_showcase:
        return {"email": "showcase@localhost", "name": "Public Showcase", "is_public": True}
    raise HTTPException(status_code=401, detail="Authentication required")


def require_admin(request: Request, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    """Strict auth dependency for mutating / LLM-spend / admin endpoints (never bypassed by public showcase)."""
    authed = _resolve_authenticated_user(request, settings)
    if authed is not None:
        return authed
    raise HTTPException(status_code=401, detail="Admin sign-in required (live showcase is read-only)")


def _sanitize_public_owner_network(res: dict[str, Any]) -> dict[str, Any]:
    """Strip individual voter-registration & FEC donor PII across cluster, summary, principals, edges & clues."""
    out = dict(res)
    pii_keys = {
        "estimated_principal_age",
        "has_inactive_voter_flag",
        "principal_age_known",
        "succession_age_65plus",
        "principal_occupation_known",
        "fec_donor_matched",
        "fec_total_donated",
        "fec_donations_count",
        "principal_occupation",
        "principal_employer",
        "top_principal_occupation",
        "top_principal_employer",
        "principal_giving_usd",
        "birth_year",
        "voter_status",
        "occupation",
        "employer",
    }
    for section in ("summary", "cluster"):
        if isinstance(out.get(section), dict):
            cleaned = {k: v for k, v in out[section].items() if k not in pii_keys}
            if isinstance(cleaned.get("motivation_drivers"), list):
                cleaned["motivation_drivers"] = [
                    drv for drv in cleaned["motivation_drivers"]
                    if not any(tok in str(drv).lower() for tok in ("voter", "fec", "age ", "65+", "donor", "occupation"))
                ]
            out[section] = cleaned
    if isinstance(out.get("principals"), list):
        out["principals"] = [
            {k: v for k, v in p.items() if k not in pii_keys}
            for p in out["principals"]
            if isinstance(p, dict)
        ]
    for list_key in ("edges", "weak_clues"):
        if isinstance(out.get(list_key), list):
            out[list_key] = [
                e for e in out[list_key]
                if not (
                    isinstance(e, dict)
                    and any(
                        tok in str(e.get("source_id") or e.get("edge_type") or e.get("clue_type") or e.get("evidence_source") or "").lower()
                        for tok in ("voter", "fec")
                    )
                )
            ]
    out["public_showcase_redacted"] = True
    return out


def _sanitize_public_pilot_metrics(res: dict[str, Any]) -> dict[str, Any]:
    """Strip voter-age and FEC donor aggregate counts on public showcase routes."""
    out = dict(res)
    if isinstance(out.get("summary"), dict):
        redacted_keys = {
            "principal_age_known",
            "succession_age_65plus",
            "principal_occupation_known",
            "fec_donor_matched",
        }
        out["summary"] = {
            k: v for k, v in out["summary"].items()
            if k not in redacted_keys and "voter" not in k.lower() and "fec" not in k.lower()
        }
    out["public_showcase_redacted"] = True
    return out


@app.get("/api/health")
def api_health() -> dict[str, str]:
    return {"status": "ok", "service": "pzil"}


@app.get("/api/session")
def api_session(request: Request, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    try:
        authed = _resolve_authenticated_user(request, settings)
    except HTTPException:
        authed = None
    return {
        "authenticated": authed is not None,
        "public_showcase": bool(settings.public_showcase),
        "read_only": bool(settings.public_showcase and authed is None),
        "email": (authed or {}).get("email"),
        "github_url": settings.github_repo_url,
    }


@app.get("/auth/login")
def auth_login(settings: Settings = Depends(get_settings)) -> Response:
    if not settings.google_client_id or not settings.session_secret:
        raise HTTPException(status_code=503, detail="Google OAuth not configured")
    state = new_oauth_state()
    redirect_uri = f"{settings.public_base_url.rstrip('/')}/auth/callback"
    url = build_google_authorize_url(settings.google_client_id, redirect_uri, state)
    resp = RedirectResponse(url=url, status_code=302)
    signed_state = sign_token({"state": state}, settings.session_secret, ttl_sec=STATE_TTL_SECONDS)
    resp.set_cookie(STATE_COOKIE_NAME, signed_state, httponly=True, secure=True, samesite="lax", max_age=STATE_TTL_SECONDS)
    return resp


@app.get("/auth/callback")
def auth_callback(request: Request, code: str, state: str, settings: Settings = Depends(get_settings)) -> Response:
    state_cookie = request.cookies.get(STATE_COOKIE_NAME)
    verified = verify_token(state_cookie or "", settings.session_secret)
    if not verified or verified.get("state") != state:
        raise HTTPException(status_code=400, detail="Invalid OAuth state")
    redirect_uri = f"{settings.public_base_url.rstrip('/')}/auth/callback"
    info = exchange_google_code(
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret,
        code=code,
        redirect_uri=redirect_uri,
    )
    email = str(info.get("email") or "").lower()
    if not email or (settings.allowed_emails and email not in settings.allowed_emails):
        raise HTTPException(status_code=403, detail="Access restricted to pzil internal allowlist")
    session_tok = sign_token({"email": email, "name": info.get("name", email)}, settings.session_secret)
    resp = RedirectResponse(url="/", status_code=302)
    resp.set_cookie(SESSION_COOKIE_NAME, session_tok, httponly=True, secure=True, samesite="lax", max_age=14 * 24 * 3600)
    resp.delete_cookie(STATE_COOKIE_NAME)
    return resp


@app.get("/auth/logout")
def auth_logout() -> Response:
    resp = RedirectResponse(url="/", status_code=302)
    resp.delete_cookie(SESSION_COOKIE_NAME)
    return resp


@app.get("/", response_class=HTMLResponse)
def index(request: Request, settings: Settings = Depends(get_settings)) -> Response:
    if not settings.dev_no_auth and not settings.public_showcase:
        cookie = request.cookies.get(SESSION_COOKIE_NAME)
        payload = verify_token(cookie or "", settings.session_secret)
        if not payload:
            return HTMLResponse(
                """
                <!doctype html><html><head><title>pzil — Sign In</title>
                <style>body{background:#0b0f17;color:#e5e7eb;font-family:system-ui,sans-serif;display:grid;place-items:center;height:100vh;margin:0}
                .card{background:#121826;border:1px solid #263147;padding:2rem 2.5rem;border-radius:12px;text-align:center}
                a.btn{display:inline-block;margin-top:1rem;padding:.7rem 1.4rem;background:#3b82f6;color:#fff;text-decoration:none;border-radius:8px;font-weight:600}</style>
                </head><body><div class="card"><h1>Propzilla</h1><p>Open-Source Property Intelligence</p>
                <a class="btn" href="/auth/login">Sign in with Google</a></div></body></html>
                """
            )
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/stats")
def api_stats(
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Fast (<20ms) platform coverage summary using pg_stat_user_tables for large partitioned tables."""
    with db.connection() as conn:
        tstats = conn.execute(
            """
            SELECT schemaname, relname, COALESCE(n_live_tup, 0)::bigint AS rows
            FROM pg_stat_user_tables
            WHERE (schemaname = 'core' AND (relname LIKE 'parcels_%%' OR relname IN ('permits', 'parcel_transfers')))
               OR (schemaname = 'zoning' AND relname = 'parcel_zoning')
               OR (schemaname = 'identity' AND relname IN ('nc_voter_raw', 'entities', 'links'))
            """
        ).fetchall()
        small = conn.execute(
            """
            SELECT
                (SELECT count(*) FROM codes.sections) AS code_sections,
                (SELECT count(*) FROM market.listings WHERE status = 'active') AS active_listings,
                (SELECT count(DISTINCT state_fips || county_fips) FROM ops.pulls WHERE status = 'delivered') AS counties_pulled
            """
        ).fetchone()

    by_state_map: dict[str, int] = {}
    totals: dict[str, int] = {
        "parcels": 0,
        "permits": 0,
        "transfers": 0,
        "zoning_rows": 0,
        "voters": 0,
        "entities": 0,
        "identity_links": 0,
    }
    for r in tstats:
        sch, rel, cnt = r["schemaname"], r["relname"], int(r["rows"] or 0)
        if sch == "core" and rel.startswith("parcels_") and len(rel) == 10:
            st = rel.split("_", 1)[1]
            by_state_map[st] = cnt
            totals["parcels"] += cnt
        elif sch == "core" and rel == "permits":
            totals["permits"] = cnt
        elif sch == "core" and rel == "parcel_transfers":
            totals["transfers"] = cnt
        elif sch == "zoning" and rel == "parcel_zoning":
            totals["zoning_rows"] = cnt
        elif sch == "identity" and rel == "nc_voter_raw":
            totals["voters"] = cnt
        elif sch == "identity" and rel == "entities":
            totals["entities"] = cnt
        elif sch == "identity" and rel == "links":
            totals["identity_links"] = cnt

    if user.get("is_public"):
        totals["voters"] = 0

    return {
        **totals,
        "counties": int((small or {}).get("counties_pulled") or 0),
        "code_sections": int((small or {}).get("code_sections") or 0),
        "active_listings": int((small or {}).get("active_listings") or 0),
        "by_state": [{"state_fips": st, "parcels": cnt} for st, cnt in sorted(by_state_map.items())],
    }


@app.get("/api/parcels/geojson")
def api_parcels_geojson(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    state_fips: str = "ALL",
    limit: int = 1200,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Live PostGIS GeoJSON FeatureCollection for the visible viewport across all active SE states."""
    import json as _json

    parts = [float(x) for x in bbox.split(",")]
    if len(parts) != 4:
        raise HTTPException(status_code=400, detail="bbox must be min_lon,min_lat,max_lon,max_lat")
    min_lon, min_lat, max_lon, max_lat = parts
    if (max_lon - min_lon) > 0.25 or (max_lat - min_lat) > 0.25:
        return {"type": "FeatureCollection", "features": [], "zoom_in_required": True}

    lim = max(1, min(int(limit), 2000))
    st_clause = "AND state_fips = %s" if (state_fips and state_fips.upper() != "ALL") else ""
    params: list[Any] = [min_lon, min_lat, max_lon, max_lat]
    if st_clause:
        params.append(state_fips.strip().zfill(2))
    params.append(lim)

    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                canonical_id::text AS id,
                state_fips AS st,
                county_fips AS co,
                parcel_id AS pid,
                situs_address AS addr,
                owner_name AS owner,
                owner_type AS otype,
                assessed_total::float8 AS val,
                zoning_code AS zone,
                fema_flood_zone AS flood,
                permit_count AS permits,
                gov_level AS gov,
                gov_agency_type AS gov_agency,
                use_category AS use_cat,
                is_mixed_use AS mixed,
                use_mix_summary AS mix,
                planned_use_mix_summary AS pmix,
                map_label AS lbl,
                map_label_type AS ltype,
                ST_AsGeoJSON(geom, 6) AS geom_json
            FROM core.parcels
            WHERE geom IS NOT NULL
              AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
              {st_clause}
            LIMIT %s
            """,
            params,
        ).fetchall()

    features = [
        {
            "type": "Feature",
            "geometry": _json.loads(r["geom_json"]),
            "properties": {
                "id": r["id"],
                "st": r["st"],
                "co": r["co"],
                "pid": r["pid"],
                "addr": r["addr"],
                "owner": r["owner"],
                "otype": r["otype"],
                "val": r["val"],
                "zone": r["zone"],
                "flood": r["flood"],
                "permits": r["permits"],
                "gov": r["gov"],
                "gov_agency": r["gov_agency"],
                "use_cat": r["use_cat"],
                "mixed": bool(r["mixed"]) if r.get("mixed") is not None else False,
                "mix": r["mix"],
                "pmix": r["pmix"],
                "lbl": r["lbl"],
                "ltype": r["ltype"],
            },
        }
        for r in rows
        if r.get("geom_json")
    ]
    return {"type": "FeatureCollection", "features": features}


@app.get("/api/tiles/parcels/{z}/{x}/{y}.mvt")
def api_parcel_mvt_tile(
    z: int,
    x: int,
    y: int,
    request: Request,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> Response:
    """Live PostGIS Mapbox Vector Tile (MVT) for 100% of parcels from z12 to z15 (overzooms to z22)."""
    if z < 12 or z > 15:
        return Response(status_code=204)
    n = 1 << z
    if x < 0 or x >= n or y < 0 or y >= n:
        return Response(status_code=204)

    cache_key = (z, x, y)
    with _mvt_cache_lock:
        if cache_key in _mvt_cache:
            _mvt_cache.move_to_end(cache_key)
            cached = _mvt_cache[cache_key]
        else:
            cached = False  # sentinel for miss

    if cached is False:
        if z == 12:
            ext = 1024
            cols = (
                "p.use_category AS use_cat, p.owner_type AS otype, "
                "p.fema_flood_zone AS flood, "
                "(ROUND(COALESCE(p.assessed_total, 0) / 50000.0) * 50000)::int8 AS val"
            )
        elif z == 13:
            ext = 2048
            cols = (
                "p.use_category AS use_cat, p.owner_type AS otype, "
                "p.fema_flood_zone AS flood, "
                "(ROUND(COALESCE(p.assessed_total, 0) / 50000.0) * 50000)::int8 AS val"
            )
        elif z == 14:
            ext = 4096
            cols = (
                "p.canonical_id::text AS id, p.use_category AS use_cat, "
                "p.owner_type AS otype, p.fema_flood_zone AS flood, "
                "p.assessed_total::int8 AS val"
            )
        else:
            ext = 4096
            cols = (
                "p.canonical_id::text AS id, p.use_category AS use_cat, "
                "p.owner_type AS otype, p.fema_flood_zone AS flood, "
                "p.assessed_total::int8 AS val, p.situs_address AS addr, "
                "p.owner_name AS owner, p.map_label AS lbl, "
                "p.use_mix_summary AS mix, p.planned_use_mix_summary AS pmix"
            )

        with db.connection() as conn:
            row = conn.execute(
                f"""
                WITH bounds AS (
                    SELECT ST_TileEnvelope(%s, %s, %s) AS env3857,
                           ST_Transform(ST_TileEnvelope(%s, %s, %s), 4326) AS env4326
                ),
                mvtgeom AS (
                    SELECT
                        {cols},
                        ST_AsMVTGeom(ST_Transform(p.geom, 3857), b.env3857, %s, 16, true) AS geom
                    FROM core.parcels p
                    CROSS JOIN bounds b
                    WHERE p.geom IS NOT NULL
                      AND p.geom && b.env4326
                )
                SELECT ST_AsMVT(mvtgeom.*, 'parcels', %s, 'geom') AS mvt
                FROM mvtgeom
                WHERE geom IS NOT NULL
                """,
                (z, x, y, z, x, y, ext, ext),
            ).fetchone()

        raw = bytes(row["mvt"]) if row and row.get("mvt") else b""
        cached = (raw, gzip.compress(raw, compresslevel=5)) if raw else None
        with _mvt_cache_lock:
            _mvt_cache[cache_key] = cached
            if len(_mvt_cache) > _MVT_CACHE_MAX:
                _mvt_cache.popitem(last=False)

    if cached is None:
        return Response(status_code=204, headers={"Cache-Control": "private, max-age=300"})

    raw, gz = cached
    headers = {"Cache-Control": "private, max-age=300", "Vary": "Accept-Encoding"}
    if "gzip" in request.headers.get("accept-encoding", "").lower():
        headers["Content-Encoding"] = "gzip"
        return Response(content=gz, media_type="application/vnd.mapbox-vector-tile", headers=headers)
    return Response(content=raw, media_type="application/vnd.mapbox-vector-tile", headers=headers)


@app.get("/api/parcels/at")
def api_parcel_at_point(
    lon: float = Query(...),
    lat: float = Query(...),
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Point-in-polygon parcel lookup for z12-z13 MVT click-to-workbench."""
    with db.connection() as conn:
        row = conn.execute(
            """
            SELECT canonical_id::text AS canonical_id
            FROM core.parcels
            WHERE geom IS NOT NULL
              AND geom && ST_SetSRID(ST_MakePoint(%s, %s), 4326)
              AND ST_Covers(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326))
            LIMIT 1
            """,
            (lon, lat, lon, lat),
        ).fetchone()
    return {"canonical_id": row["canonical_id"] if row else None}


@app.get("/api/parcels/search")
def api_search_parcels(
    state_fips: str = "ALL",
    county_fips: str | None = None,
    address: str | None = None,
    owner: str | None = None,
    zip5: str | None = None,
    zoning_code: str | None = None,
    min_value: float | None = None,
    max_value: float | None = None,
    min_lot_sqft: float | None = None,
    absentee_only: bool = False,
    sfha_only: bool = False,
    gov_level: str | None = None,
    bbox: str | None = Query(default=None, description="min_lon,min_lat,max_lon,max_lat"),
    limit: int = 50,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    parsed_bbox = None
    if bbox:
        parts = [float(x) for x in bbox.split(",")]
        if len(parts) == 4:
            parsed_bbox = (parts[0], parts[1], parts[2], parts[3])
    rows = search_parcels(
        db,
        state_fips=state_fips,
        county_fips=county_fips,
        address=address,
        owner=owner,
        zip5=zip5,
        zoning_code=zoning_code,
        min_value=min_value,
        max_value=max_value,
        min_lot_sqft=min_lot_sqft,
        absentee_only=absentee_only,
        sfha_only=sfha_only,
        gov_level=gov_level,
        bbox=parsed_bbox,
        limit=limit,
    )
    return {"count": len(rows), "items": rows}


@app.get("/api/parcels/{canonical_id}")
def api_parcel_dossier(
    canonical_id: str,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    dossier = get_parcel_dossier(db, canonical_id)
    if not dossier:
        raise HTTPException(status_code=404, detail="Parcel not found")
    # Attach latest promoted AI deal + 7-desk verdicts (if any) so Workbench hydrates immediately!
    try:
        with db.connection() as conn:
            deal = conn.execute(
                """
                SELECT a.id, a.exploration_id, a.mandate_code, a.action_type, a.headline,
                       a.consensus_score::float8 AS consensus_score, a.desks_aligned,
                       a.offer_guidance, a.bear_summary, a.decision, a.decision_reason, a.created_at
                FROM ai.deal_approvals AS a
                WHERE a.canonical_id = %s::uuid
                ORDER BY a.created_at DESC
                LIMIT 1
                """,
                (canonical_id,),
            ).fetchone()
            exp_id = deal["exploration_id"] if deal else None
            if not exp_id:
                exp = conn.execute(
                    "SELECT id FROM ai.explorations WHERE canonical_id = %s::uuid ORDER BY updated_at DESC LIMIT 1",
                    (canonical_id,),
                ).fetchone()
                exp_id = exp["id"] if exp else None
            verdicts = []
            if exp_id:
                verdicts = conn.execute(
                    """
                    SELECT desk_code, stance, confidence::float8 AS confidence, fatal_veto,
                           summary, key_metrics, invalidation_rule, verified_provenance
                    FROM ai.desk_verdicts
                    WHERE exploration_id = %s AND NOT is_stale
                    ORDER BY desk_code
                    """,
                    (exp_id,),
                ).fetchall()
            deal_dict = dict(deal) if deal else None
            if deal_dict and user.get("is_public"):
                deal_dict["decision_reason"] = None
            dossier["ai_deal"] = deal_dict
            dossier["ai_exploration_id"] = exp_id
            dossier["ai_verdicts"] = [dict(v) for v in verdicts]
    except Exception:
        dossier["ai_deal"] = None
        dossier["ai_verdicts"] = []
    if user.get("is_public") and isinstance(dossier.get("identity_links"), list):
        dossier["identity_links"] = [
            lnk for lnk in dossier["identity_links"]
            if not (
                isinstance(lnk, dict)
                and any(tok in str(lnk.get("evidence_source") or lnk.get("link_kind") or "").lower() for tok in ("voter", "fec"))
            )
        ]
    return dossier


@app.get("/api/parcels/{canonical_id}/comps")
def api_parcel_comps(
    canonical_id: str,
    radius_miles: float = 1.0,
    days: int = 365,
    limit: int = 15,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    comps = find_comps(db, canonical_id, radius_miles=radius_miles, days=days, limit=limit)
    return {"canonical_id": canonical_id, "count": len(comps), "comps": comps}


@app.get("/api/parcels/{canonical_id}/improvements")
def api_parcel_improvements(
    canonical_id: str,
    proposed: str | None = None,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    res = analyze_parcel_improvements(db, canonical_id, proposed_improvement=proposed)
    if not res:
        raise HTTPException(status_code=404, detail="Parcel not found")
    return res


@app.get("/api/listings/summary")
def api_listings_summary(
    state_fips: str = "37",
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Live active listing counts across Commercial, Industrial, Residential, Multifamily & Land."""
    st = state_fips.strip().upper()
    st_clause = "AND state_fips = %s" if st != "ALL" else ""
    params: list[Any] = [st.zfill(2)] if st != "ALL" else []
    with db.connection() as conn:
        row = conn.execute(
            f"""
            SELECT
                COUNT(*)::int AS total,
                COUNT(*) FILTER (WHERE asset_class IN ('commercial', 'retail', 'office', 'mixed_use'))::int AS commercial,
                COUNT(*) FILTER (WHERE asset_class = 'industrial')::int AS industrial,
                COUNT(*) FILTER (WHERE asset_class = 'residential')::int AS residential,
                COUNT(*) FILTER (WHERE asset_class = 'multifamily')::int AS multifamily,
                COUNT(*) FILTER (WHERE asset_class = 'land')::int AS land,
                COUNT(*) FILTER (WHERE listing_url IS NOT NULL AND btrim(listing_url) <> '')::int AS with_url
            FROM market.listings
            WHERE status = 'active' {st_clause}
            """,
            params,
        ).fetchone()
        sources = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT source_name, COALESCE(MAX(brokerage_name), source_name) AS label,
                       COUNT(*)::int AS cnt
                FROM market.listings
                WHERE status = 'active' {st_clause}
                GROUP BY source_name
                ORDER BY cnt DESC
                """,
                params,
            ).fetchall()
        ]
        q_row = conn.execute(
            f"""
            SELECT
                COUNT(*) FILTER (WHERE quality_tier IN ('TROPHY_TOP_TIER', 'TOP_TIER'))::int AS top_tier,
                COUNT(*) FILTER (WHERE quality_tier = 'TROPHY_TOP_TIER')::int AS trophy,
                COUNT(*) FILTER (WHERE quality_tier = 'SOLID')::int AS solid,
                COUNT(*) FILTER (WHERE quality_tier IN ('MEDIOCRE', 'PASS_RISK'))::int AS mediocre,
                COUNT(*) FILTER (WHERE has_cell_tower OR has_billboard OR billboard_eligible_new)::int AS passive_infra
            FROM enrichment.listing_quality_scores
            WHERE 1=1 {st_clause}
            """,
            params,
        ).fetchone()
    return {**(dict(row) if row else {}), "quality": dict(q_row) if q_row else {}, "sources": sources}


@app.get("/api/listings/search")
def api_listings_search(
    state_fips: str = "37",
    asset_class: str | None = None,
    listing_type: str | None = None,
    quality_tier: str | None = None,
    infra_only: bool = False,
    sort_by: str = "quality",
    status: str | None = "active",
    q: str | None = None,
    address: str | None = None,
    city: str | None = None,
    agent: str | None = None,
    min_price: float | None = None,
    max_price: float | None = None,
    bbox: str | None = None,
    limit: int = 50,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    parsed_bbox = None
    if bbox:
        parts = [float(x) for x in bbox.split(",")]
        if len(parts) == 4:
            parsed_bbox = (parts[0], parts[1], parts[2], parts[3])
    items = search_listings(
        db,
        state_fips=state_fips,
        asset_class=asset_class,
        listing_type=listing_type,
        quality_tier=quality_tier,
        infra_only=infra_only,
        sort_by=sort_by,
        status=status,
        q=q,
        address=address,
        city=city,
        agent=agent,
        min_price=min_price,
        max_price=max_price,
        bbox=parsed_bbox,
        limit=limit,
    )
    return {"count": len(items), "items": items}


@app.get("/api/listings/geojson")
def api_listings_geojson(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    state_fips: str = "ALL",
    asset_class: str | None = None,
    listing_type: str | None = None,
    quality_tier: str | None = None,
    limit: int = 800,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    parts = [float(x) for x in bbox.split(",")]
    if len(parts) != 4:
        raise HTTPException(status_code=400, detail="bbox must be min_lon,min_lat,max_lon,max_lat")
    items = search_listings(
        db,
        state_fips=state_fips,
        asset_class=asset_class,
        listing_type=listing_type,
        quality_tier=quality_tier,
        sort_by="quality",
        status="active",
        bbox=(parts[0], parts[1], parts[2], parts[3]),
        limit=min(int(limit), 800),
    )
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
            "properties": {
                "uid": r["listing_uid"],
                "cid": r["canonical_id"],
                "addr": r["address_raw"],
                "city": r["city"],
                "headline": r.get("headline"),
                "price": float(r["asking_price"]) if r.get("asking_price") is not None else None,
                "lease_psf": float(r["lease_rate_psf"]) if r.get("lease_rate_psf") is not None else None,
                "lease_type": r.get("lease_type"),
                "cap_rate": float(r["cap_rate"]) if r.get("cap_rate") is not None else None,
                "sqft": float(r["building_sqft"]) if r.get("building_sqft") is not None else None,
                "lot_sqft": float(r["lot_sqft"]) if r.get("lot_sqft") is not None else None,
                "asset_class": r["asset_class"],
                "property_type": r.get("property_type"),
                "listing_type": r["listing_type"],
                "agent": r["agent_name"],
                "brokerage": r["brokerage_name"],
                "url": r["listing_url"],
                "source_name": r.get("source_name"),
                "source_listing_id": r.get("source_listing_id"),
                "mls_number": r.get("mls_number"),
                "dom": r.get("days_on_market"),
                "match_method": r.get("match_method"),
                "match_confidence": float(r["match_confidence"]) if r.get("match_confidence") is not None else None,
                "last_seen": str(r["last_seen_at"])[:10] if r.get("last_seen_at") is not None else None,
                "q_grade": r.get("quality_grade"),
                "q_score": r.get("quality_score"),
                "q_tier": r.get("quality_tier"),
                "passive_mo": r.get("est_passive_rent_mo"),
                "has_tower": bool(r.get("has_cell_tower")),
                "has_bb": bool(r.get("has_billboard")),
                "bb_elig": bool(r.get("billboard_eligible_new")),
                "verdict": r.get("verdict_summary"),
            },
        }
        for r in items
        if r.get("lat") is not None and r.get("lon") is not None
    ]
    return {"type": "FeatureCollection", "features": features}


def _parse_bbox_param(bbox: str) -> tuple[float, float, float, float]:
    parts = [float(x) for x in bbox.split(",")]
    if len(parts) != 4:
        raise HTTPException(status_code=400, detail="bbox must be min_lon,min_lat,max_lon,max_lat")
    return parts[0], parts[1], parts[2], parts[3]


_COUNTY_OVERLAY_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


@app.get("/api/map/counties")
def api_map_counties(
    state_fips: str = "37",
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Cached simplified county choropleth polygons carrying Crime, Political Party (2024), Income, Pop Growth & FMR."""
    import json as _json
    import time as _time

    st_key = state_fips.strip().upper()
    cached = _COUNTY_OVERLAY_CACHE.get(st_key)
    if cached and (_time.monotonic() - cached[0]) < 600.0:
        return cached[1]

    st_clause = "AND state_fips = %s" if st_key != "ALL" else ""
    params: list[Any] = [st_key.zfill(2)] if st_key != "ALL" else []
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                county_geoid, state_fips, county_fips, county_name,
                county_violent_crime_rate::float8 AS violent_crime_rate,
                crime_score::float8 AS crime_score,
                crime_tier,
                election_year,
                pres_dem_pct::float8 AS pres_dem_pct,
                pres_rep_pct::float8 AS pres_rep_pct,
                pres_margin_r_minus_d::float8 AS pres_margin_r_minus_d,
                pres_winning_party,
                gov_dem_pct::float8 AS gov_dem_pct,
                gov_rep_pct::float8 AS gov_rep_pct,
                gov_margin_r_minus_d::float8 AS gov_margin_r_minus_d,
                reg_total_voters,
                reg_dem_pct::float8 AS reg_dem_pct,
                reg_rep_pct::float8 AS reg_rep_pct,
                reg_unaffiliated_pct::float8 AS reg_unaffiliated_pct,
                saipe_median_hh_income,
                pep_population_2024,
                pep_pop_growth_4y_pct::float8 AS pop_growth_4y_pct,
                fema_disaster_count,
                hud_fmr_2br,
                ST_AsGeoJSON(geom, 4) AS geom_json
            FROM enrichment.county_intel
            WHERE geom IS NOT NULL
              {st_clause}
            ORDER BY county_geoid
            """,
            params,
        ).fetchall()

    features = [
        {
            "type": "Feature",
            "geometry": _json.loads(r["geom_json"]),
            "properties": {k: v for k, v in r.items() if k != "geom_json"},
        }
        for r in rows
        if r.get("geom_json")
    ]
    fc = {"type": "FeatureCollection", "features": features}
    _COUNTY_OVERLAY_CACHE[st_key] = (_time.monotonic(), fc)
    return fc


@app.get("/api/map/tracts")
def api_map_tracts(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    state_fips: str = "37",
    limit: int = 350,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Simplified Census Tract overlay polygons in viewport (Median Income, FEMA NRI Risk, Opportunity Zone, QCT, SVI)."""
    import json as _json

    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    st_clause = "AND t.state_fips = %s" if state_fips.upper() != "ALL" else ""
    params: list[Any] = [x1, y1, x2, y2]
    if st_clause:
        params.append(state_fips.strip().zfill(2))
    params.append(max(1, min(int(limit), 500)))
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                t.tract_geoid, t.state_fips, t.county_fips, t.tract_name,
                a.median_household_income, a.median_home_value, a.median_gross_rent,
                t.nri_risk_score::float8 AS nri_risk_score, t.nri_risk_rating,
                t.is_opportunity_zone, t.is_lihtc_qct,
                t.svi_overall::float8 AS svi_overall,
                t.walkability_index::float8 AS walkability_index,
                ST_AsGeoJSON(ST_SimplifyPreserveTopology(t.geom, 0.0012), 4) AS geom_json
            FROM enrichment.tract_intel AS t
            LEFT JOIN enrichment.census_acs_tract AS a ON a.tract_geoid = t.tract_geoid
            WHERE t.geom IS NOT NULL
              AND t.geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
              {st_clause}
            LIMIT %s
            """,
            params,
        ).fetchall()

    features = [
        {
            "type": "Feature",
            "geometry": _json.loads(r["geom_json"]),
            "properties": {k: v for k, v in r.items() if k != "geom_json"},
        }
        for r in rows
        if r.get("geom_json")
    ]
    return {"type": "FeatureCollection", "features": features}


@app.get("/api/map/traffic")
def api_map_traffic(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    state_fips: str = "ALL",
    min_vpd: int = 1000,
    limit: int = 1000,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """DOT AADT traffic count stations in viewport colored by Vehicles Per Day (VPD)."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    st_clause = "AND state_fips = %s" if state_fips.upper() != "ALL" else ""
    params: list[Any] = [x1, y1, x2, y2, max(0, int(min_vpd))]
    if st_clause:
        params.append(state_fips.strip().zfill(2))
    params.append(max(1, min(int(limit), 1500)))
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                station_uid, route_name AS road_name, route_class, latest_aadt AS vpd,
                latest_aadt_year AS aadt_year, aadt_5y_growth_pct::float8 AS growth_5y_pct,
                ST_X(geom) AS lon, ST_Y(geom) AS lat
            FROM enrichment.traffic_stations
            WHERE geom IS NOT NULL
              AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
              AND COALESCE(latest_aadt, 0) >= %s
              {st_clause}
            ORDER BY latest_aadt DESC NULLS LAST
            LIMIT %s
            """,
            params,
        ).fetchall()

    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
            "properties": {
                "uid": r["station_uid"],
                "road": r["road_name"],
                "route_class": r["route_class"],
                "vpd": r["vpd"],
                "year": r["aadt_year"],
                "growth_5y": r["growth_5y_pct"],
            },
        }
        for r in rows
        if r.get("lon") is not None and r.get("lat") is not None
    ]
    return {"type": "FeatureCollection", "features": features}


@app.get("/api/map/sales")
def api_map_sales(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    state_fips: str = "37",
    days: int = 730,
    min_price: float = 10000,
    limit: int = 500,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Recent parcel sales / deed transfers in viewport for the Recent Sales map toggle."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    st_clause = "AND p.state_fips = %s" if state_fips.upper() != "ALL" else ""
    params: list[Any] = [x1, y1, x2, y2, max(30, min(int(days), 3650)), max(0.0, float(min_price))]
    if st_clause:
        params.append(state_fips.strip().zfill(2))
    params.append(max(1, min(int(limit), 800)))
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                p.canonical_id::text AS cid,
                p.situs_address AS addr,
                p.situs_city AS city,
                p.county_fips AS co,
                p.last_sale_date::text AS sale_date,
                p.last_sale_price::float8 AS price,
                p.last_sale_price_basis AS price_basis,
                p.last_transfer_parcel_count AS parcel_count,
                p.owner_name AS grantee,
                t.grantor_name AS grantor,
                t.deed_book,
                t.deed_page,
                p.latitude AS lat,
                p.longitude AS lon
            FROM core.parcels AS p
            LEFT JOIN core.parcel_transfers AS t ON t.transfer_id = p.last_transfer_id
            WHERE p.centroid IS NOT NULL
              AND p.centroid && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
              AND p.last_sale_date >= (CURRENT_DATE - (%s || ' days')::interval)
              AND p.last_sale_price >= %s
              {st_clause}
            ORDER BY p.last_sale_date DESC NULLS LAST, p.last_sale_price DESC NULLS LAST
            LIMIT %s
            """,
            params,
        ).fetchall()

    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
            "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")},
        }
        for r in rows
        if r.get("lon") is not None and r.get("lat") is not None
    ]
    return {"type": "FeatureCollection", "features": features}


@app.get("/api/map/car-washes")
def api_map_car_washes(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    state_fips: str = "37",
    lifecycle_status: str = "all",
    wash_format: str = "all",
    vintage_cohort: str = "all",
    touch_free_only: bool = False,
    limit: int = 500,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Car wash lifecycle, format & opening-vintage pins in viewport."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    clauses = ["cw.geom IS NOT NULL", "cw.geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)"]
    params: list[Any] = [x1, y1, x2, y2]
    if state_fips.upper() != "ALL":
        clauses.append("cw.state_fips = %s")
        params.append(state_fips.strip().zfill(2))
    if lifecycle_status and lifecycle_status.lower() != "all":
        clauses.append("cw.lifecycle_status = %s")
        params.append(lifecycle_status.strip().lower())
    if wash_format and wash_format.lower() != "all":
        wf = wash_format.strip().lower()
        if wf == "touch_free":
            clauses.append("(cw.wash_format = 'touch_free_iba' OR cw.is_touch_free IS TRUE)")
        elif wf == "hand_mobile":
            clauses.append("cw.wash_format IN ('full_service_hand', 'mobile_detail')")
        else:
            clauses.append("cw.wash_format = %s")
            params.append(wf)
    if vintage_cohort and vintage_cohort.lower() != "all":
        vc = vintage_cohort.strip().lower()
        if vc == "legacy":
            clauses.append("cw.vintage_cohort IN ('legacy_pre_2010', 'established_pre_2014')")
        else:
            clauses.append("cw.vintage_cohort = %s")
            params.append(vc)
    if touch_free_only:
        clauses.append("(cw.wash_format = 'touch_free_iba' OR cw.is_touch_free IS TRUE)")
    params.append(max(1, min(int(limit), 800)))
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                cw.carwash_uid AS uid,
                cw.canonical_id::text AS cid,
                cw.lifecycle_status AS status,
                cw.wash_format,
                cw.is_touch_free,
                cw.has_fuel_ust,
                cw.format_evidence,
                cw.opened_year,
                cw.opened_is_pre_2014,
                cw.opened_source,
                cw.vintage_cohort,
                cw.status_evidence AS evidence,
                cw.name,
                cw.brand_name AS brand,
                cw.address AS addr,
                cw.city,
                cw.permit_number,
                cw.permit_date::text AS permit_date,
                pi.direct_vpd AS vpd,
                ST_X(cw.geom) AS lon,
                ST_Y(cw.geom) AS lat
            FROM enrichment.car_washes AS cw
            LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = cw.canonical_id
            WHERE {' AND '.join(clauses)}
            ORDER BY CASE cw.lifecycle_status WHEN 'future_planned' THEN 1 WHEN 'non_operating' THEN 2 ELSE 3 END, pi.direct_vpd DESC NULLS LAST
            LIMIT %s
            """,
            params,
        ).fetchall()
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
            "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")},
        }
        for r in rows
        if r.get("lon") is not None and r.get("lat") is not None
    ]
    return {"type": "FeatureCollection", "features": features}


@app.get("/api/map/projects")
def api_map_projects(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    state_fips: str = "37",
    category: str = "all",
    limit: int = 400,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Planned commercial, car wash, QSR, multifamily, rezoning & subdivision projects in viewport."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    clauses = ["geom IS NOT NULL", "geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)"]
    params: list[Any] = [x1, y1, x2, y2]
    if state_fips.upper() != "ALL":
        clauses.append("state_fips = %s")
        params.append(state_fips.strip().zfill(2))
    if category and category.lower() != "all":
        clauses.append("project_category = %s")
        params.append(category.strip().lower())
    params.append(max(1, min(int(limit), 600)))
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                project_uid AS uid,
                canonical_id::text AS cid,
                project_name AS name,
                project_category AS category,
                project_status AS status,
                project_source AS source,
                COALESCE(submitted_date, status_date)::text AS dt,
                valuation::float8 AS val,
                applicant_or_developer AS dev,
                address AS addr,
                project_url AS url,
                ST_X(geom) AS lon,
                ST_Y(geom) AS lat
            FROM enrichment.planned_projects
            WHERE {' AND '.join(clauses)}
            ORDER BY COALESCE(submitted_date, status_date) DESC NULLS LAST, valuation DESC NULLS LAST
            LIMIT %s
            """,
            params,
        ).fetchall()
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
            "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")},
        }
        for r in rows
        if r.get("lon") is not None and r.get("lat") is not None
    ]
    return {"type": "FeatureCollection", "features": features}


@app.get("/api/map/permits")
def api_map_permits(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    state_fips: str = "37",
    days: int = 730,
    limit: int = 400,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Recent matched building permits in viewport."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    st_clause = "AND state_fips = %s" if state_fips.upper() != "ALL" else ""
    params: list[Any] = [x1, x2, y1, y2, max(30, min(int(days), 3650))]
    if st_clause:
        params.append(state_fips.strip().zfill(2))
    params.append(max(1, min(int(limit), 600)))
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                permit_uid AS uid,
                canonical_id::text AS cid,
                permit_number AS num,
                permit_type AS ptype,
                work_class,
                status,
                LEFT(description, 160) AS desc,
                COALESCE(issued_date, applied_date)::text AS dt,
                valuation::float8 AS val,
                site_address AS addr,
                contractor_name AS contractor,
                latitude AS lat,
                longitude AS lon
            FROM core.permits
            WHERE longitude BETWEEN %s AND %s
              AND latitude BETWEEN %s AND %s
              AND (COALESCE(issued_date, applied_date) IS NULL OR COALESCE(issued_date, applied_date) >= (CURRENT_DATE - (%s || ' days')::interval))
              {st_clause}
            ORDER BY COALESCE(issued_date, applied_date) DESC NULLS LAST, valuation DESC NULLS LAST
            LIMIT %s
            """,
            params,
        ).fetchall()
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
            "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")},
        }
        for r in rows
        if r.get("lon") is not None and r.get("lat") is not None
    ]
    return {"type": "FeatureCollection", "features": features}


@app.get("/api/map/tenants")
def api_map_tenants(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    state_fips: str = "37",
    q: str | None = None,
    limit: int = 400,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Parcel tenants / brands in viewport (optional brand filter e.g. q=McDonald's)."""
    import re as _re

    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    clauses = ["geom IS NOT NULL", "geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)", "operating_status = 'open'"]
    params: list[Any] = [x1, y1, x2, y2]
    if state_fips.upper() != "ALL":
        clauses.append("state_fips = %s")
        params.append(state_fips.strip().zfill(2))
    if q and q.strip():
        raw_q = q.strip()
        norm_q = _re.sub(r"\s+", " ", _re.sub(r"[^A-Za-z0-9 ]+", " ", raw_q.upper())).strip()
        clauses.append("(brand_norm ILIKE %s OR name_norm ILIKE %s OR name ILIKE %s)")
        params.extend([f"%{norm_q}%", f"%{norm_q}%", f"%{raw_q}%"])
    else:
        # Without filter, prioritize recognized chains/brands & high-confidence commercial tenants
        clauses.append("(brand_name IS NOT NULL OR primary_category IN ('fast_food_restaurant','coffee_shop','car_wash','supermarket','grocery_store','gas_station','pharmacy','restaurant'))")
    params.append(max(1, min(int(limit), 600)))
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                occupant_uid AS uid,
                canonical_id::text AS cid,
                name,
                brand_name AS brand,
                primary_category AS cat,
                address AS addr,
                city,
                phone,
                ST_X(geom) AS lon,
                ST_Y(geom) AS lat
            FROM enrichment.parcel_occupants
            WHERE {' AND '.join(clauses)}
            ORDER BY (brand_name IS NOT NULL) DESC, confidence DESC NULLS LAST
            LIMIT %s
            """,
            params,
        ).fetchall()
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
            "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")},
        }
        for r in rows
        if r.get("lon") is not None and r.get("lat") is not None
    ]
    return {"type": "FeatureCollection", "features": features}


@app.get("/api/sales/search")
def api_sales_search(
    state_fips: str = "37",
    county_fips: str | None = None,
    address: str | None = None,
    party: str | None = None,
    min_price: float | None = None,
    max_price: float | None = None,
    since_date: str | None = None,
    single_parcel_only: bool = False,
    limit: int = 50,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items = search_sales(
        db,
        state_fips=state_fips,
        county_fips=county_fips,
        address=address,
        party=party,
        min_price=min_price,
        max_price=max_price,
        since_date=since_date,
        single_parcel_only=single_parcel_only,
        limit=limit,
    )
    return {"count": len(items), "items": items}


@app.get("/api/contractors/search")
def api_contractors_search(
    state_fips: str = "37",
    q: str | None = None,
    county_fips: str | None = None,
    min_permits: int = 2,
    limit: int = 25,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items = search_contractors(db, state_fips=state_fips, query=q, county_fips=county_fips, min_permits=min_permits, limit=limit)
    return {"count": len(items), "items": items}


@app.get("/api/portfolios/search")
def api_portfolios_search(
    state_fips: str = "37",
    q: str | None = None,
    owner_type: str | None = None,
    tier: str | None = None,
    min_parcels: int = 2,
    limit: int = 25,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items = search_owner_portfolios(db, state_fips=state_fips, query=q, owner_type=owner_type, tier=tier, min_parcels=min_parcels, limit=limit)
    return {"count": len(items), "items": items}


@app.get("/api/tenants/search")
def api_tenants_search(
    state_fips: str = "37",
    q: str | None = None,
    category: str | None = None,
    operating_status: str = "open",
    county_fips: str | None = None,
    city: str | None = None,
    matched_only: bool = False,
    limit: int = 50,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items = search_tenants(
        db, state_fips=state_fips, query=q, category=category, operating_status=operating_status,
        county_fips=county_fips, city=city, matched_only=matched_only, limit=limit,
    )
    return {"count": len(items), "items": items}


@app.get("/api/car-washes/search")
def api_car_washes_search(
    state_fips: str = "37",
    status: str | None = None,
    lifecycle_status: str | None = None,
    wash_format: str | None = None,
    vintage_cohort: str | None = None,
    touch_free_only: bool = False,
    q: str | None = None,
    county_fips: str | None = None,
    city: str | None = None,
    limit: int = 50,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items = search_car_washes(
        db,
        state_fips=state_fips,
        lifecycle_status=lifecycle_status or status,
        wash_format=wash_format,
        vintage_cohort=vintage_cohort,
        touch_free_only=touch_free_only,
        query=q,
        county_fips=county_fips,
        city=city,
        limit=limit,
    )
    return {"count": len(items), "items": items}


@app.get("/api/car-washes/market-dynamics")
def api_car_washes_market_dynamics(
    state_fips: str = "37",
    canonical_id: str | None = None,
    county_fips: str | None = None,
    radius_miles: float = 5.0,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Local car wash brand market share, HHI, opening entry waves & people-per-tunnel saturation."""
    from pzil.analysis.carwash_vintage import analyze_carwash_market_dynamics

    return analyze_carwash_market_dynamics(
        db,
        state_fips=state_fips,
        canonical_id=canonical_id,
        county_fips=county_fips,
        radius_miles=radius_miles,
    )


@app.get("/api/map/self-storage")
def api_map_self_storage(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    state_fips: str = "37",
    lifecycle_status: str = "all",
    limit: int = 500,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Self-storage facilities in viewport with format, estimated NRSF & canonical brand."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    clauses = ["geom IS NOT NULL", "geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)"]
    params: list[Any] = [x1, y1, x2, y2]
    if state_fips.upper() != "ALL":
        clauses.append("state_fips = %s")
        params.append(state_fips.strip().zfill(2))
    if lifecycle_status and lifecycle_status.lower() != "all":
        clauses.append("lifecycle_status = %s")
        params.append(lifecycle_status.strip().lower())
    params.append(max(1, min(int(limit), 800)))
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT storage_uid AS uid, canonical_id::text AS cid, lifecycle_status AS status,
                   storage_format AS fmt, name, canonical_brand AS brand, address AS addr, city,
                   est_nrsf::float8 AS nrsf, opened_year, vintage_cohort,
                   ST_X(geom) AS lon, ST_Y(geom) AS lat
            FROM enrichment.self_storage_facilities
            WHERE {' AND '.join(clauses)}
            ORDER BY (lifecycle_status = 'future_planned') DESC, est_nrsf DESC NULLS LAST
            LIMIT %s
            """,
            params,
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
                "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")},
            }
            for r in rows
            if r.get("lon") is not None and r.get("lat") is not None
        ],
    }


@app.get("/api/self-storage/market-dynamics")
def api_self_storage_market_dynamics(
    state_fips: str = "37",
    canonical_id: str | None = None,
    county_fips: str | None = None,
    radius_miles: float = 3.0,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Self-storage NRSF per capita, planned pipeline, brand share/HHI & PSA/EXR/CUBE benchmarks."""
    from pzil.collect.self_storage import analyze_self_storage_market

    return analyze_self_storage_market(
        db, state_fips=state_fips, canonical_id=canonical_id, county_fips=county_fips, radius_miles=radius_miles
    )


@app.get("/api/public-sector-intel")
def api_public_sector_intel(
    re_sector: str | None = None,
    ticker: str | None = None,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Distilled 10y SEC 10-K/10-Q & earnings call transcript benchmarks for public real estate operators & REITs."""
    clauses = ["1=1"]
    params: list[Any] = []
    if re_sector and re_sector.lower() != "all":
        clauses.append("re_sector = %s")
        params.append(re_sector.strip().lower())
    if ticker and ticker.strip():
        clauses.append("ticker = %s")
        params.append(ticker.strip().upper())
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT ticker, company_name, re_sector, filings_10k_count, filings_10q_count,
                   transcripts_count, earliest_filing_date::text AS earliest_filing_date,
                   latest_filing_date::text AS latest_filing_date,
                   latest_transcript_date::text AS latest_transcript_date,
                   latest_tone_score::float8 AS latest_tone_score,
                   guidance_raised_flag, key_quotes_json, sector_metrics_json,
                   recent_filings_json, recent_transcripts_json, updated_at
            FROM enrichment.public_sector_intel
            WHERE {' AND '.join(clauses)}
            ORDER BY re_sector, ticker
            """,
            params,
        ).fetchall()
    return {"count": len(rows), "items": [dict(r) for r in rows]}


@app.get("/api/strategies")
def api_list_strategies(_user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    """Catalog of pzil's 6 multi-strategy real estate investment mandates."""
    from pzil.analysis.strategies import STRATEGY_CATALOG

    return {"count": len(STRATEGY_CATALOG), "strategies": STRATEGY_CATALOG}


@app.get("/api/strategies/{strategy_code}/screen")
def api_screen_strategy(
    strategy_code: str,
    state_fips: str = "37",
    county_fips: str | None = None,
    limit: int = 30,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Screen & rank NC investment opportunities under a specific strategy + public operator benchmarks."""
    from pzil.analysis.strategies import screen_by_strategy

    return screen_by_strategy(
        db, strategy_code=strategy_code, state_fips=state_fips, county_fips=county_fips, limit=limit
    )


@app.get("/api/parcels/{canonical_id}/rent-incentives")
def api_parcel_rent_incentives(
    canonical_id: str,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """ZIP-level Section 8 SAFMR yields (100%/110% PHA), DSCR, stacked tax credits & nearby NCDOT STIP."""
    from pzil.analysis.strategies import compute_parcel_rent_and_incentives

    return compute_parcel_rent_and_incentives(db, canonical_id)


@app.get("/api/macro-rates")
def api_macro_rates(
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Live macro & CRE financing rates (10Y Treasury, 30Y Mortgage, Prime, SBA 504 Est, CPI, Unemp)."""
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT series_id, label, obs_date::text AS obs_date, value_num::float8 AS value, unit, source
            FROM enrichment.macro_financing_rates
            ORDER BY series_id
            """
        ).fetchall()
    return {"count": len(rows), "rates": {r["series_id"]: dict(r) for r in rows}, "items": [dict(r) for r in rows]}


@app.get("/api/map/brownfields")
def api_map_brownfields(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    limit: int = 400,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Official NC DEQ Brownfields sites (5-yr 90%/75%/50%/30%/10% property tax exclusion) in viewport."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT bf_number AS uid, canonical_id::text AS cid, bf_name AS name,
                   address AS addr, city, county, bf_mgr AS mgr,
                   ST_X(geom) AS lon, ST_Y(geom) AS lat
            FROM enrichment.nc_brownfields
            WHERE geom IS NOT NULL AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
            LIMIT %s
            """,
            (x1, y1, x2, y2, max(1, min(int(limit), 600))),
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
                "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")},
            }
            for r in rows
            if r.get("lon") is not None and r.get("lat") is not None
        ],
    }


@app.get("/api/map/ncdot-stip")
def api_map_ncdot_stip(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    limit: int = 400,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Funded NCDOT 2026-2035 STIP highway & interchange projects in viewport."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT stip_uid AS uid, tip_id AS tip, route, LEFT(description, 160) AS desc,
                   mode, counties, construction_year AS cy, project_cost_usd AS cost,
                   ST_X(geom) AS lon, ST_Y(geom) AS lat
            FROM enrichment.ncdot_stip_projects
            WHERE geom IS NOT NULL AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
            ORDER BY project_cost_usd DESC NULLS LAST
            LIMIT %s
            """,
            (x1, y1, x2, y2, max(1, min(int(limit), 600))),
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
                "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")},
            }
            for r in rows
            if r.get("lon") is not None and r.get("lat") is not None
        ],
    }


@app.get("/api/map/hud-lihtc")
def api_map_hud_lihtc(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    limit: int = 400,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Active NC HUD LIHTC tax-credit multifamily properties in viewport."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT hud_id AS uid, canonical_id::text AS cid, project_name AS name,
                   address AS addr, city, developer_company AS dev, total_units AS units,
                   low_income_units AS li_units, alloc_amount_usd AS alloc,
                   credit_type AS credit, year_placed_in_service AS yr_pis,
                   ST_X(geom) AS lon, ST_Y(geom) AS lat
            FROM enrichment.hud_lihtc_projects
            WHERE geom IS NOT NULL AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
            ORDER BY total_units DESC NULLS LAST
            LIMIT %s
            """,
            (x1, y1, x2, y2, max(1, min(int(limit), 600))),
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
                "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")},
            }
            for r in rows
            if r.get("lon") is not None and r.get("lat") is not None
        ],
    }


@app.get("/api/map/fdic-branches")
def api_map_fdic_branches(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    state_fips: str = "37",
    institution: str | None = None,
    limit: int = 500,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Geocoded FDIC bank branches in viewport with deposits, county market share % & 3y CAGR."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    clauses = ["geom IS NOT NULL", "geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)"]
    params: list[Any] = [x1, y1, x2, y2]
    if state_fips.upper() != "ALL":
        clauses.append("state_fips = %s")
        params.append(state_fips.strip().zfill(2))
    if institution and institution.strip():
        clauses.append("institution_name ILIKE %s")
        params.append(f"%{institution.strip()}%")
    params.append(max(1, min(int(limit), 800)))
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                branch_uid AS uid,
                canonical_id::text AS cid,
                cert,
                institution_name AS bank,
                branch_name AS branch,
                address AS addr,
                city,
                county_name AS county,
                sod_year,
                is_main_office AS hq,
                deposits_usd AS deposits,
                deposits_3y_cagr_pct::float8 AS cagr_3y,
                county_bank_market_share_pct::float8 AS bank_share_pct,
                county_branch_market_share_pct::float8 AS branch_share_pct,
                state_bank_market_share_pct::float8 AS state_share_pct,
                bank_rank_in_county AS rank,
                ST_X(geom) AS lon,
                ST_Y(geom) AS lat
            FROM enrichment.fdic_branches
            WHERE {' AND '.join(clauses)}
            ORDER BY deposits_usd DESC
            LIMIT %s
            """,
            params,
        ).fetchall()
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
            "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")},
        }
        for r in rows
        if r.get("lon") is not None and r.get("lat") is not None
    ]
    return {"type": "FeatureCollection", "features": features}


@app.get("/api/fdic/market-share")
def api_fdic_market_share(
    state_fips: str = "37",
    county_fips: str = "000",
    limit: int = 25,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """County or statewide ('000') FDIC bank deposit market share leaderboard & HHI."""
    st = state_fips.strip().zfill(2)
    cf = county_fips.strip().zfill(3) if county_fips else "000"
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT cert, institution_name, branch_count, total_deposits_usd,
                   market_share_pct::float8 AS market_share_pct,
                   county_total_deposits_usd, county_hhi,
                   deposits_3y_cagr_pct::float8 AS deposits_3y_cagr_pct,
                   rank_in_county, sod_year
            FROM enrichment.fdic_bank_market_share
            WHERE state_fips = %s AND county_fips = %s
            ORDER BY rank_in_county ASC
            LIMIT %s
            """,
            (st, cf, max(1, min(int(limit), 100))),
        ).fetchall()
    return {
        "state_fips": st,
        "county_fips": cf,
        "sod_year": rows[0]["sod_year"] if rows else None,
        "total_deposits_usd": rows[0]["county_total_deposits_usd"] if rows else 0,
        "hhi": rows[0]["county_hhi"] if rows else None,
        "count": len(rows),
        "banks": [dict(r) for r in rows],
    }


@app.get("/api/corporate-buyers")
def api_corporate_buyers(
    category: str | None = None,
    q: str | None = None,
    limit: int = 50,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """List institutional, PE SFR landlord, homebuilder, retail/QSR, storage & car wash parent rollups."""
    clauses = ["parcel_count > 0"]
    params: list[Any] = []
    if category and category.lower() != "all":
        clauses.append("category = %s")
        params.append(category.strip().lower())
    if q and q.strip():
        clauses.append("(parent_name ILIKE %s OR COALESCE(ticker, '') ILIKE %s OR sample_entities_json::text ILIKE %s)")
        pat = f"%{q.strip()}%"
        params.extend([pat, pat, pat])
    params.append(max(1, min(int(limit), 100)))
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT parent_code, parent_name, category, ticker, headquarters, description,
                   parcel_count, entity_variant_count, counties_count,
                   total_assessed_usd, total_acres::float8 AS total_acres,
                   acquisitions_12m, acquisitions_12m_usd,
                   top_counties_json, sample_entities_json
            FROM identity.corporate_parents
            WHERE {' AND '.join(clauses)}
            ORDER BY parcel_count DESC, total_assessed_usd DESC
            LIMIT %s
            """,
            params,
        ).fetchall()
    return {"count": len(rows), "items": [dict(r) for r in rows]}


@app.get("/api/map/corporate-buyers")
def api_map_corporate_buyers(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    state_fips: str = "37",
    category: str = "all",
    parent_code: str | None = None,
    limit: int = 500,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Viewport pins of parcels owned by tracked PE SFR landlords, builders, retail/QSR expanders & REITs."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    st = state_fips.strip().zfill(2) if state_fips.upper() != "ALL" else "37"
    clauses = [
        "l.state_fips = %s",
        "p.centroid IS NOT NULL",
        "p.centroid && ST_MakeEnvelope(%s, %s, %s, %s, 4326)",
    ]
    params: list[Any] = [st, x1, y1, x2, y2]
    if category and category.lower() != "all":
        clauses.append("l.category = %s")
        params.append(category.strip().lower())
    if parent_code and parent_code.strip():
        clauses.append("l.parent_code = %s")
        params.append(parent_code.strip().lower())
    params.append(max(1, min(int(limit), 800)))
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                l.canonical_id::text AS cid,
                l.parent_code,
                cp.parent_name AS parent,
                l.category,
                cp.ticker,
                l.matched_owner_name AS shell_llc,
                p.situs_address AS addr,
                p.situs_city AS city,
                l.assessed_total AS assessed,
                l.lot_acres::float8 AS acres,
                l.last_sale_date::text AS sale_dt,
                l.last_sale_price AS sale_price,
                ST_X(p.centroid) AS lon,
                ST_Y(p.centroid) AS lat
            FROM identity.corporate_parcel_links AS l
            JOIN identity.corporate_parents AS cp ON cp.parent_code = l.parent_code
            JOIN core.parcels_{st} AS p ON p.canonical_id = l.canonical_id
            WHERE {' AND '.join(clauses)}
            ORDER BY l.assessed_total DESC NULLS LAST
            LIMIT %s
            """,
            params,
        ).fetchall()
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
            "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")},
        }
        for r in rows
        if r.get("lon") is not None and r.get("lat") is not None
    ]
    return {"type": "FeatureCollection", "features": features}


@app.get("/api/projects/search")
def api_projects_search(
    state_fips: str = "37",
    category: str | None = None,
    q: str | None = None,
    county_fips: str | None = None,
    since_date: str | None = None,
    limit: int = 50,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items = search_planned_projects(
        db, state_fips=state_fips, category=category, query=q,
        county_fips=county_fips, since_date=since_date, limit=limit,
    )
    return {"count": len(items), "items": items}


class RuleAtlasRequest(BaseModel):
    jurisdiction_id: str
    project_type: str
    district: str | None = None
    inputs: dict[str, Any]
    split_zoned: bool | None = None
    overlays: list[str] | None = None
    canonical_id: str | None = None
    save_receipt: bool = True


@app.post("/api/rule-atlas/evaluate")
def api_rule_atlas_evaluate(
    req: RuleAtlasRequest,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return evaluate_rule_atlas_from_db(
        db,
        jurisdiction_id=req.jurisdiction_id,
        project_type=req.project_type,
        district=req.district,
        inputs=req.inputs,
        split_zoned=req.split_zoned,
        overlays=req.overlays,
        canonical_id=req.canonical_id,
        save_receipt=False if user.get("is_public") else req.save_receipt,
    )


class K1ScreenRequest(BaseModel):
    lot_sqft: float | None = None
    asking_or_basis_usd: float | None = None
    est_arv_usd: float | None = None
    target_new_sqft: float | None = None
    build_cost_per_sqft: float = 225.0
    demo_and_site_usd: float = 35000.0
    fema_sfha: bool | None = None
    split_zoned: bool | None = None
    zoning_code: str | None = None


@app.post("/api/k1/screen")
def api_k1_screen(req: K1ScreenRequest, _user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    inp = K1UnderwriteInputs(
        lot_sqft=Decimal(str(req.lot_sqft)) if req.lot_sqft is not None else None,
        asking_or_basis_usd=Decimal(str(req.asking_or_basis_usd)) if req.asking_or_basis_usd is not None else None,
        est_arv_usd=Decimal(str(req.est_arv_usd)) if req.est_arv_usd is not None else None,
        target_new_sqft=Decimal(str(req.target_new_sqft)) if req.target_new_sqft is not None else None,
        build_cost_per_sqft=Decimal(str(req.build_cost_per_sqft)),
        demo_and_site_usd=Decimal(str(req.demo_and_site_usd)),
        fema_sfha=req.fema_sfha,
        split_zoned=req.split_zoned,
        zoning_code=req.zoning_code,
    )
    return run_k1_teardown_screen(inp)


@app.get("/api/owners/portfolio")
def api_owner_portfolio(
    q: str,
    state_fips: str = "37",
    limit: int = 50,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return resolve_owner_portfolio(db, q, state_fips=state_fips, limit=limit)


@app.get("/api/codes/docs")
def api_codes_docs(
    state_fips: str = "37",
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    docs = list_building_code_docs(db, state_fips=state_fips)
    return {"state_fips": state_fips, "count": len(docs), "docs": docs}


@app.get("/api/codes/search")
def api_codes_search(
    q: str,
    state_fips: str = "37",
    code_family: str | None = None,
    limit: int = 15,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    hits = search_building_codes(db, q, state_fips=state_fips, code_family=code_family, limit=limit)
    return {"query": q, "state_fips": state_fips, "count": len(hits), "items": hits}


@app.get("/api/freshness")
def api_freshness(
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return get_data_freshness(db)


# ---------------------------------------------------------------------------
# Autonomous Dual-Graph Property Intelligence AI Endpoints (/api/ai/*)
# ---------------------------------------------------------------------------

@app.get("/api/ai/overview")
def api_ai_overview(
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Returns active mandates, latest morning briefing, pending AI deals, and recent radar events."""
    with db.connection() as conn:
        mandates = conn.execute(
            """
            SELECT code, name, description, state_fips, enabled, daily_trigger_cap,
                   min_consensus_score::float8 AS min_consensus_score, min_desks_reporting, criteria
            FROM ai.mandates ORDER BY enabled DESC, code
            """
        ).fetchall()
        deals = conn.execute(
            """
            SELECT
                a.id, a.exploration_id, a.canonical_id::text AS canonical_id, a.mandate_code,
                a.action_type, a.headline, a.consensus_score::float8 AS consensus_score,
                a.desks_aligned, a.bullish_desks, a.bearish_desks, a.desks_reporting,
                a.bear_summary, a.offer_guidance, a.proposal, a.decision, a.decision_reason,
                a.created_at, p.situs_address, p.situs_city, p.owner_name,
                p.assessed_total::float8 AS assessed_total, p.lot_acres::float8 AS lot_acres,
                p.latitude, p.longitude, pi.direct_vpd
            FROM ai.deal_approvals AS a
            LEFT JOIN core.parcels AS p ON p.canonical_id = a.canonical_id
            LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = a.canonical_id
            WHERE a.decision IN ('pending', 'approved', 'watching')
            ORDER BY (a.decision = 'pending') DESC, a.consensus_score DESC, a.created_at DESC
            LIMIT 25
            """
        ).fetchall()
        events = conn.execute(
            """
            SELECT
                e.id, e.canonical_id::text AS canonical_id, e.mandate_code, e.event_type,
                e.severity, e.title, e.summary, e.detected_at, e.processed_at,
                p.latitude, p.longitude
            FROM ai.market_events AS e
            LEFT JOIN core.parcels AS p ON p.canonical_id = e.canonical_id
            ORDER BY e.severity DESC, e.detected_at DESC
            LIMIT 25
            """
        ).fetchall()
        briefing = conn.execute(
            "SELECT briefing_date, headline, summary_md, stats, top_deals, created_at FROM ai.morning_briefings ORDER BY briefing_date DESC LIMIT 1"
        ).fetchone()
    if user.get("is_public"):
        deals = [{**dict(d), "decision_reason": None} for d in deals]
    return {
        "mandates": mandates,
        "deals": deals,
        "events": events,
        "briefing": briefing,
        "pending_count": sum(1 for d in deals if d["decision"] == "pending"),
    }


class DealDecisionRequest(BaseModel):
    decision: str  # approved | watching | passed
    reason: str | None = None


@app.post("/api/ai/deals/{approval_id}/decide")
def api_ai_decide_deal(
    approval_id: int,
    req: DealDecisionRequest,
    user: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    from pzil.ai.engine import record_deal_decision

    try:
        out = record_deal_decision(
            db,
            approval_id,
            decision=req.decision,
            reason=req.reason,
            decided_via=f"web:{user.get('email', 'user')}",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not out:
        raise HTTPException(status_code=404, detail="Deal approval not found")
    return out


class MandateToggleRequest(BaseModel):
    enabled: bool


@app.post("/api/ai/mandates/{code}/toggle")
def api_ai_toggle_mandate(
    code: str,
    req: MandateToggleRequest,
    _user: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    with db.connection() as conn:
        row = conn.execute(
            "UPDATE ai.mandates SET enabled = %s, updated_at = now() WHERE code = %s RETURNING code, name, enabled",
            (req.enabled, code),
        ).fetchone()
        conn.commit()
    if not row:
        raise HTTPException(status_code=404, detail="Mandate not found")
    return dict(row)


class MandateUpdateRequest(BaseModel):
    code: str
    name: str | None = None
    description: str | None = None
    enabled: bool | None = None
    daily_trigger_cap: int | None = None
    min_consensus_score: float | None = None
    criteria: dict[str, Any] | None = None


@app.post("/api/ai/mandates")
def api_ai_upsert_mandate(
    req: MandateUpdateRequest,
    _user: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Create or update a Buy-Box Mandate's criteria, daily cap, consensus threshold, or enabled state."""
    import json as _json

    code = req.code.strip().lower().replace(" ", "_")
    if not code:
        raise HTTPException(status_code=400, detail="Mandate code is required")
    with db.connection() as conn:
        existing = conn.execute("SELECT * FROM ai.mandates WHERE code = %s", (code,)).fetchone()
        if existing:
            merged_crit = dict(existing.get("criteria") or {})
            if req.criteria:
                merged_crit.update(req.criteria)
            row = conn.execute(
                """
                UPDATE ai.mandates
                SET name = COALESCE(%s, name),
                    description = COALESCE(%s, description),
                    enabled = COALESCE(%s, enabled),
                    daily_trigger_cap = COALESCE(%s, daily_trigger_cap),
                    min_consensus_score = COALESCE(%s, min_consensus_score),
                    criteria = %s::jsonb,
                    updated_at = now()
                WHERE code = %s
                RETURNING code, name, description, enabled, daily_trigger_cap,
                          min_consensus_score::float8 AS min_consensus_score, criteria
                """,
                (
                    req.name, req.description, req.enabled,
                    req.daily_trigger_cap, req.min_consensus_score,
                    _json.dumps(merged_crit), code,
                ),
            ).fetchone()
        else:
            row = conn.execute(
                """
                INSERT INTO ai.mandates (code, name, description, state_fips, enabled, daily_trigger_cap, min_consensus_score, criteria)
                VALUES (%s, %s, %s, '37', %s, %s, %s, %s::jsonb)
                RETURNING code, name, description, enabled, daily_trigger_cap,
                          min_consensus_score::float8 AS min_consensus_score, criteria
                """,
                (
                    code,
                    req.name or code.replace("_", " ").title(),
                    req.description or "Custom NC buy-box mandate",
                    True if req.enabled is None else req.enabled,
                    req.daily_trigger_cap or 10,
                    req.min_consensus_score if req.min_consensus_score is not None else 0.35,
                    _json.dumps(req.criteria or {}),
                ),
            ).fetchone()
        conn.commit()
    return dict(row)


@app.post("/api/ai/radar/run")
def api_ai_run_radar(
    mandate_code: str | None = None,
    max_new: int = 5,
    _user: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Triggers Tier-1 Deterministic NC Radar ($0 SQL) on demand from the Web UI."""
    from pzil.ai.radar import run_tier1_radar

    return run_tier1_radar(db, mandate_code=mandate_code, max_new_explorations=max(1, min(int(max_new), 15)))


@app.post("/api/ai/cycle/run")
def api_ai_run_cycle(
    max_explorations: int = 3,
    _user: dict[str, Any] = Depends(require_admin),
    settings: Settings = Depends(get_settings),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Triggers a live Dual-Graph Multi-Desk cycle + calibration on demand."""
    from pzil.ai.engine import PzilDualGraphEngine
    from pzil.ai.learning import run_learning_cycle
    from pzil.ai.radar import run_tier1_radar

    cap = max(1, min(int(max_explorations), 8))
    radar = run_tier1_radar(db, max_new_explorations=cap)
    cycle = PzilDualGraphEngine(settings, db).run_cycle(max_explorations=cap)
    learning = run_learning_cycle(db)
    return {"radar": radar, "cycle": cycle, "learning": learning}


@app.get("/api/ai/learning")
def api_ai_learning(
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Returns live Phase 4 Desk Calibration Scorecard, Deal Outcomes, and Event Invalidations."""
    with db.connection() as conn:
        calibration = conn.execute(
            """
            SELECT c.desk_code, d.name, d.lab_family, d.model_tier,
                   c.total_verdicts, c.verified_verdicts, c.provenance_rate_pct::float8 AS provenance_rate_pct,
                   c.scored_outcomes, c.directional_hits, c.hit_rate_pct::float8 AS hit_rate_pct,
                   c.avg_confidence::float8 AS avg_confidence, c.suggested_weight::float8 AS suggested_weight,
                   c.calibrated_at
            FROM ai.desk_calibration AS c
            JOIN ai.desk_registry AS d ON d.code = c.desk_code
            ORDER BY c.desk_code
            """
        ).fetchall()
        outcomes = conn.execute(
            """
            SELECT o.id, o.exploration_id, o.canonical_id::text AS canonical_id, o.mandate_code,
                   o.outcome_kind, o.user_decision, o.outcome_score::float8 AS outcome_score,
                   o.observed_price::float8 AS observed_price, o.price_delta_pct::float8 AS price_delta_pct,
                   o.notes, o.observed_at, p.situs_address, p.situs_city
            FROM ai.deal_outcomes AS o
            LEFT JOIN core.parcels AS p ON p.canonical_id = o.canonical_id
            ORDER BY o.observed_at DESC LIMIT 20
            """
        ).fetchall()
        invalidations = conn.execute(
            """
            SELECT i.id, i.exploration_id, i.canonical_id::text AS canonical_id,
                   i.trigger_reason, i.verdicts_invalidated, i.reopened_exploration, i.created_at,
                   p.situs_address
            FROM ai.invalidation_log AS i
            LEFT JOIN core.parcels AS p ON p.canonical_id = i.canonical_id
            ORDER BY i.created_at DESC LIMIT 20
            """
        ).fetchall()
    return {"calibration": calibration, "outcomes": outcomes, "invalidations": invalidations}


@app.get("/api/ai/explorations/{exploration_id}")
def api_ai_exploration_graph(
    exploration_id: int,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Returns full Dual-Graph DAG trace, 7-desk verdicts, provenance quotes, and frozen Comps + Trade Area."""
    with db.connection() as conn:
        exp = conn.execute("SELECT * FROM ai.explorations WHERE id = %s", (exploration_id,)).fetchone()
        if not exp:
            raise HTTPException(status_code=404, detail="Exploration not found")
        nodes = conn.execute(
            "SELECT id, kind, desk_code, state, origin, payload, verified_provenance, evidence_snapshot_id::text AS evidence_snapshot_id, as_of_ts, valid_until FROM ai.exploration_nodes WHERE exploration_id = %s ORDER BY id ASC",
            (exploration_id,),
        ).fetchall()
        edges = conn.execute(
            "SELECT src_id, dst_id, rel FROM ai.exploration_edges WHERE exploration_id = %s",
            (exploration_id,),
        ).fetchall()
        verdicts = conn.execute(
            "SELECT desk_code, stance, confidence::float8 AS confidence, fatal_veto, summary, key_metrics, invalidation_rule, verified_provenance, evidence_snapshot_id::text AS evidence_snapshot_id, as_of_ts FROM ai.desk_verdicts WHERE exploration_id = %s ORDER BY desk_code",
            (exploration_id,),
        ).fetchall()
        snap_id = next((v["evidence_snapshot_id"] for v in verdicts if v.get("evidence_snapshot_id")), None)
        snapshot_summary: dict[str, Any] = {}
        if snap_id:
            snap = conn.execute("SELECT payload, sha256, as_of_ts FROM ai.evidence_snapshots WHERE id = %s::uuid", (snap_id,)).fetchone()
            if snap and isinstance(snap.get("payload"), dict):
                pl = snap["payload"]
                snapshot_summary = {
                    "snapshot_id": snap_id,
                    "sha256": snap["sha256"],
                    "as_of_ts": snap["as_of_ts"],
                    "sales_comps_2_5mi": pl.get("sales_comps_2_5mi") or [],
                    "carwash_trade_area": pl.get("carwash_trade_area") or {},
                    "nearby_planned_projects_2mi": pl.get("nearby_planned_projects_2mi") or [],
                    "owner_intelligence": pl.get("owner_intelligence") or {},
                }
    return {
        "exploration": exp,
        "nodes": nodes,
        "edges": edges,
        "verdicts": verdicts,
        "snapshot_summary": snapshot_summary,
    }


@app.post("/api/ai/parcels/{canonical_id}/review")
def api_ai_review_parcel(
    canonical_id: str,
    mandate_code: str = "nc_carwash_ops",
    _user: dict[str, Any] = Depends(require_admin),
    settings: Settings = Depends(get_settings),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Runs an on-demand 7-desk + Bear Critic + Deal Structurer deep dive on a parcel."""
    from pzil.ai.engine import PzilDualGraphEngine

    return PzilDualGraphEngine(settings, db).run_manual_parcel_review(canonical_id, mandate_code=mandate_code)


class CopilotRequest(BaseModel):
    question: str
    canonical_id: str | None = None


@app.post("/api/ai/copilot")
def api_ai_copilot(
    req: CopilotRequest,
    _user: dict[str, Any] = Depends(require_admin),
    settings: Settings = Depends(get_settings),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    from pzil.ai.engine import ask_pzil_copilot

    return ask_pzil_copilot(settings, db, req.question, canonical_id=req.canonical_id)


@app.get("/api/map/ai-deals")
def api_map_ai_deals(
    bbox: str | None = None,
    decisions: str = "pending,approved,watching",
    mandate_code: str | None = None,
    limit: int = 200,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Promoted Dual-Graph AI Deals rendered directly on the map with consensus & motivation."""
    dec_list = [d.strip().lower() for d in decisions.split(",") if d.strip()] or ["pending", "approved", "watching"]
    clauses = ["p.latitude IS NOT NULL", "p.longitude IS NOT NULL", "a.decision = ANY(%s)"]
    params: list[Any] = [dec_list]
    if bbox:
        x1, y1, x2, y2 = _parse_bbox_param(bbox)
        clauses.append("p.longitude BETWEEN %s AND %s AND p.latitude BETWEEN %s AND %s")
        params.extend([x1, x2, y1, y2])
    if mandate_code and mandate_code.lower() != "all":
        clauses.append("a.mandate_code = %s")
        params.append(mandate_code.strip())
    params.append(max(1, min(int(limit), 400)))
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                a.id AS approval_id,
                a.exploration_id,
                a.canonical_id::text AS cid,
                a.mandate_code,
                a.action_type,
                a.decision,
                a.headline,
                a.consensus_score::float8 AS score,
                a.desks_aligned,
                a.offer_guidance,
                p.situs_address AS addr,
                p.situs_city AS city,
                p.assessed_total::float8 AS assessed,
                pi.direct_vpd AS vpd,
                c.motivation_score::float8 AS motivation,
                p.latitude AS lat,
                p.longitude AS lon
            FROM ai.deal_approvals AS a
            JOIN core.parcels AS p ON p.canonical_id = a.canonical_id
            LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = a.canonical_id
            LEFT JOIN identity.entities AS e ON e.state_fips = p.state_fips AND e.entity_name_norm = p.owner_name_norm
            LEFT JOIN identity.owner_clusters AS c ON c.cluster_id = e.cluster_id
            WHERE {' AND '.join(clauses)}
            ORDER BY a.consensus_score DESC, a.created_at DESC
            LIMIT %s
            """,
            params,
        ).fetchall()
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
            "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")},
        }
        for r in rows
    ]
    return {"type": "FeatureCollection", "features": features}


@app.get("/api/map/tax-delinquent")
def api_map_tax_delinquent(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    state_fips: str = "37",
    foreclosure_only: bool = False,
    limit: int = 400,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Live Tax Delinquent & Active Tax Foreclosure parcels in viewport."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    st = state_fips.strip().zfill(2)
    clauses = [
        "td.state_fips = %s",
        "td.canonical_id IS NOT NULL",
        "p.longitude BETWEEN %s AND %s",
        "p.latitude BETWEEN %s AND %s",
    ]
    params: list[Any] = [st, x1, x2, y1, y2]
    if foreclosure_only:
        clauses.append("td.status = 'tax_foreclosure'")
    params.append(max(1, min(int(limit), 600)))
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                td.record_uid AS uid,
                td.canonical_id::text AS cid,
                td.status,
                td.amount_due::float8 AS amount_due,
                td.tax_year,
                td.owner_name AS owner,
                COALESCE(td.site_address, p.situs_address) AS addr,
                p.situs_city AS city,
                p.assessed_total::float8 AS assessed,
                pi.direct_vpd AS vpd,
                td.source_id,
                p.latitude AS lat,
                p.longitude AS lon
            FROM core.tax_delinquency AS td
            JOIN core.parcels AS p ON p.canonical_id = td.canonical_id AND p.state_fips = %s
            LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = td.canonical_id
            WHERE {' AND '.join(clauses)}
            ORDER BY (td.status = 'tax_foreclosure') DESC, td.amount_due DESC NULLS LAST
            LIMIT %s
            """,
            [st, *params],
        ).fetchall()
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
            "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")},
        }
        for r in rows
    ]
    return {"type": "FeatureCollection", "features": features}


@app.get("/api/map/growth-pipeline")
def api_map_growth_pipeline(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    pillar: str | None = None,
    limit: int = 500,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """GeoJSON pins of upcoming 2-3yr NC residential neighborhoods, commercial/industrial job creators & retail developments."""
    parts = [float(x) for x in bbox.split(",")]
    if len(parts) != 4:
        raise HTTPException(status_code=400, detail="bbox must be min_lon,min_lat,max_lon,max_lat")
    clauses = [
        "state_fips = '37'",
        "geom IS NOT NULL",
        "growth_pillar IS NOT NULL",
        "COALESCE(submitted_date, status_date, CURRENT_DATE) >= '2023-01-01'",
        "geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)",
    ]
    params: list[Any] = [parts[0], parts[1], parts[2], parts[3]]
    if pillar and pillar.lower() != "all":
        pl = pillar.strip().lower()
        if pl == "jobs":
            clauses.append("growth_pillar IN ('commercial_jobs', 'industrial_jobs')")
        else:
            clauses.append("growth_pillar = %s")
            params.append(pl)
    params.append(max(1, min(int(limit), 700)))
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                project_uid, canonical_id::text AS cid, project_name AS name,
                project_source AS src, project_status AS status,
                growth_pillar AS pillar, wealth_tier,
                units_or_lots AS units, est_jobs_created AS est_jobs,
                est_new_residents AS est_res, valuation::float8 AS val,
                est_delivery_window AS win, applicant_or_developer AS dev,
                address AS addr, city, zip5,
                ST_X(geom) AS lon, ST_Y(geom) AS lat
            FROM enrichment.planned_projects
            WHERE {' AND '.join(clauses)}
            ORDER BY COALESCE(valuation, 0) DESC, COALESCE(units_or_lots, 0) DESC, submitted_date DESC NULLS LAST
            LIMIT %s
            """,
            params,
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {"type": "Feature", "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]}, "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")}}
            for r in rows
            if r.get("lon") is not None and r.get("lat") is not None
        ],
    }


@app.get("/api/growth-forecast/zips")
def api_growth_forecast_zips(
    county_fips: str | None = None,
    tier: str | None = None,
    limit: int = 40,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Ranked NC 2-3 Year Growth, Incoming Wealth Shift, Net Jobs & Retail Gravity leaderboard by ZIP."""
    clauses = ["state_fips = '37'"]
    params: list[Any] = []
    if county_fips:
        clauses.append("county_fips = %s")
        params.append(county_fips.strip().zfill(3))
    if tier and tier.lower() != "all":
        clauses.append("forecast_tier = %s")
        params.append(tier.strip().upper())
    params.append(max(1, min(int(limit), 100)))
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                zip5, county_fips, city,
                baseline_med_income::float8 AS baseline_med_income,
                baseline_med_home_val::float8 AS baseline_med_home_val,
                incoming_res_projects, incoming_res_units, builder_landbank_lots,
                new_sfr_permits_24m, avg_new_sfr_permit_val::float8 AS avg_new_sfr_permit_val,
                est_new_residents_2_3yr, incoming_wealth_tier, wealth_shift_label,
                incoming_job_projects, incoming_job_val_usd::float8 AS incoming_job_val_usd,
                est_new_jobs_2_3yr, warn_jobs_lost_2026, net_jobs_2_3yr,
                incoming_retail_projects, incoming_retail_val_usd::float8 AS incoming_retail_val_usd,
                retail_expander_buys_12m, stip_highway_projects,
                growth_forecast_score, forecast_tier, top_catalysts_json,
                ST_Y(centroid) AS lat, ST_X(centroid) AS lon
            FROM enrichment.zip_growth_forecast_2_3yr
            WHERE {' AND '.join(clauses)}
            ORDER BY growth_forecast_score DESC, est_new_residents_2_3yr DESC, net_jobs_2_3yr DESC
            LIMIT %s
            """,
            params,
        ).fetchall()
    return {"count": len(rows), "items": [dict(r) for r in rows]}


@app.get("/api/map/opportunity-signals")
def api_map_opportunity_signals(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    tag: str | None = None,
    limit: int = 500,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """GeoJSON pins of NC parcels flagged with Wave 4 opportunity signals (Heirs/Estate, IOS, Teardown, UST/DSCA, WARN)."""
    parts = [float(x) for x in bbox.split(",")]
    if len(parts) != 4:
        raise HTTPException(status_code=400, detail="bbox must be min_lon,min_lat,max_lon,max_lat")
    clauses = ["p.centroid IS NOT NULL", "p.centroid && ST_MakeEnvelope(%s, %s, %s, %s, 4326)"]
    params: list[Any] = [parts[0], parts[1], parts[2], parts[3]]
    if tag and tag.lower() != "all":
        clauses.append("%s = ANY(f.opportunity_tags)")
        params.append(tag.strip().lower())
    params.append(max(1, min(int(limit), 700)))
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                f.canonical_id::text AS cid,
                p.situs_address AS addr,
                p.situs_city AS city,
                p.owner_name AS owner,
                p.assessed_total::float8 AS assessed,
                p.lot_acres::float8 AS acres,
                p.use_category AS use_cat,
                f.opportunity_score AS score,
                f.opportunity_tags AS tags,
                f.excess_land_coverage_pct::float8 AS cov_pct,
                f.env_site_label,
                f.warn_company_label,
                f.nearest_substation_mi::float8 AS sub_mi,
                f.nearest_substation_kv::float8 AS sub_kv,
                p.latitude AS lat,
                p.longitude AS lon
            FROM enrichment.parcel_opportunity_flags AS f
            JOIN core.parcels_37 AS p ON p.canonical_id = f.canonical_id
            WHERE {' AND '.join(clauses)}
            ORDER BY f.opportunity_score DESC, p.assessed_total DESC NULLS LAST
            LIMIT %s
            """,
            params,
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
                "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")},
            }
            for r in rows
            if r.get("lon") is not None and r.get("lat") is not None
        ],
    }


@app.get("/api/opportunity-signals/search")
def api_search_opportunity_signals(
    tag: str = "heir_estate",
    county_fips: str | None = None,
    limit: int = 40,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Search top NC parcels matching a Wave 4 opportunity signal tag (heir_estate, excess_land_ios, covered_land_teardown, etc.)."""
    clauses = ["%s = ANY(f.opportunity_tags)"]
    params: list[Any] = [tag.strip().lower()]
    if county_fips:
        clauses.append("f.county_fips = %s")
        params.append(county_fips.strip().zfill(3))
    params.append(max(1, min(int(limit), 100)))
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                f.canonical_id::text AS canonical_id,
                p.situs_address, p.situs_city, p.situs_zip5, p.county_fips,
                p.owner_name, p.owner_type, p.mail_state, p.is_absentee,
                p.assessed_total::float8 AS assessed_total,
                p.land_value::float8 AS land_value,
                p.improvement_value::float8 AS improvement_value,
                p.lot_acres::float8 AS lot_acres,
                p.use_category, p.map_label, p.zoning_code,
                f.opportunity_score, f.opportunity_tags,
                f.excess_land_coverage_pct::float8 AS excess_land_coverage_pct,
                f.env_site_label, f.warn_company_label,
                f.nearest_substation_mi::float8 AS nearest_substation_mi,
                f.nearest_substation_kv::float8 AS nearest_substation_kv,
                p.latitude, p.longitude
            FROM enrichment.parcel_opportunity_flags AS f
            JOIN core.parcels_37 AS p ON p.canonical_id = f.canonical_id
            WHERE {' AND '.join(clauses)}
            ORDER BY f.opportunity_score DESC, p.assessed_total DESC NULLS LAST
            LIMIT %s
            """,
            params,
        ).fetchall()
    return {"tag": tag, "count": len(rows), "items": [dict(r) for r in rows]}


@app.get("/api/map/warn-notices")
def api_map_warn_notices(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    limit: int = 200,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """GeoJSON pins of 2026 NC Commerce WARN Act plant closings & layoffs."""
    parts = [float(x) for x in bbox.split(",")]
    if len(parts) != 4:
        raise HTTPException(status_code=400, detail="bbox must be min_lon,min_lat,max_lon,max_lat")
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT warn_uid, company_name, notice_type, layoff_permanence, workers_affected,
                   notice_date::text AS notice_date, effective_date::text AS effective_date,
                   address_raw AS addr, city, county_name, canonical_id::text AS cid,
                   ST_X(geom) AS lon, ST_Y(geom) AS lat
            FROM enrichment.nc_warn_notices
            WHERE geom IS NOT NULL AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
            ORDER BY workers_affected DESC NULLS LAST
            LIMIT %s
            """,
            (parts[0], parts[1], parts[2], parts[3], max(1, min(int(limit), 300))),
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {"type": "Feature", "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]}, "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")}}
            for r in rows
        ],
    }


@app.get("/api/map/substations")
def api_map_substations(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    min_kv: float = 69.0,
    limit: int = 400,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """GeoJSON pins of NC Electric Power Substations (HIFLD) with kV voltage & line counts."""
    parts = [float(x) for x in bbox.split(",")]
    if len(parts) != 4:
        raise HTTPException(status_code=400, detail="bbox must be min_lon,min_lat,max_lon,max_lat")
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT substation_uid, name, city, county_name, status, lines_count,
                   max_volt_kv::float8 AS max_kv, min_volt_kv::float8 AS min_kv,
                   ST_X(geom) AS lon, ST_Y(geom) AS lat
            FROM enrichment.nc_power_substations
            WHERE geom IS NOT NULL
              AND COALESCE(max_volt_kv, 0) >= %s
              AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
            ORDER BY max_volt_kv DESC NULLS LAST
            LIMIT %s
            """,
            (min_kv, parts[0], parts[1], parts[2], parts[3], max(1, min(int(limit), 600))),
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {"type": "Feature", "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]}, "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")}}
            for r in rows
        ],
    }


@app.get("/api/map/parcel-labels")
def api_map_parcel_labels(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    state_fips: str = "37",
    label_type: str | None = None,
    limit: int = 450,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """GeoJSON points of labeled NC parcels (QSRs, Schools, Gov Buildings, Retail/Gas, Banks, Car Washes, Storage, Medical, Parks, Churches)."""
    parts = [float(x) for x in bbox.split(",")]
    if len(parts) != 4:
        raise HTTPException(status_code=400, detail="bbox must be min_lon,min_lat,max_lon,max_lat")
    st = "37" if state_fips.upper() == "ALL" else state_fips.strip().zfill(2)
    clauses = [
        "map_label IS NOT NULL",
        "centroid IS NOT NULL",
        "centroid && ST_MakeEnvelope(%s, %s, %s, %s, 4326)",
    ]
    params: list[Any] = [parts[0], parts[1], parts[2], parts[3]]
    if label_type and label_type.lower() != "all":
        lt = label_type.strip().lower()
        if lt == "wash_storage":
            clauses.append("map_label_type IN ('car_wash', 'self_storage')")
        elif lt == "parks_worship":
            clauses.append("map_label_type IN ('park_rec', 'worship')")
        else:
            clauses.append("map_label_type = %s")
            params.append(lt)
    params.append(max(1, min(int(limit), 700)))
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                canonical_id::text AS cid,
                map_label AS lbl,
                map_label_type AS ltype,
                use_category AS use_cat,
                situs_address AS addr,
                situs_city AS city,
                owner_name AS owner,
                gov_level,
                assessed_total::float8 AS assessed,
                latitude AS lat,
                longitude AS lon
            FROM core.parcels_{st}
            WHERE {' AND '.join(clauses)}
            ORDER BY
                CASE map_label_type
                    WHEN 'qsr_food' THEN 1
                    WHEN 'school_edu' THEN 2
                    WHEN 'gov_building' THEN 3
                    WHEN 'car_wash' THEN 4
                    WHEN 'self_storage' THEN 5
                    WHEN 'medical' THEN 6
                    WHEN 'retail_gas' THEN 7
                    WHEN 'bank' THEN 8
                    WHEN 'park_rec' THEN 9
                    WHEN 'multifamily' THEN 10
                    WHEN 'worship' THEN 11
                    WHEN 'industrial_auto' THEN 12
                    ELSE 13
                END ASC,
                assessed_total DESC NULLS LAST
            LIMIT %s
            """,
            params,
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
                "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")},
            }
            for r in rows
            if r.get("lon") is not None and r.get("lat") is not None
        ],
    }


@app.get("/api/map/gov-parcels")
def api_map_gov_parcels(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    state_fips: str = "37",
    gov_level: str | None = None,
    limit: int = 500,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """GeoJSON pins of Federal, State, County, Municipal, School, Special District & Tribal parcels in viewport."""
    parts = [float(x) for x in bbox.split(",")]
    if len(parts) != 4:
        raise HTTPException(status_code=400, detail="bbox must be min_lon,min_lat,max_lon,max_lat")
    st = "37" if state_fips.upper() == "ALL" else state_fips.strip().zfill(2)
    clauses = [
        "gov_level IS NOT NULL",
        "centroid IS NOT NULL",
        "centroid && ST_MakeEnvelope(%s, %s, %s, %s, 4326)",
    ]
    params: list[Any] = [parts[0], parts[1], parts[2], parts[3]]
    if gov_level and gov_level.lower() != "all":
        clauses.append("gov_level = %s")
        params.append(gov_level.strip().lower())
    params.append(max(1, min(int(limit), 800)))
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                canonical_id::text AS cid,
                situs_address AS addr,
                situs_city AS city,
                county_fips AS co,
                owner_name AS owner,
                gov_level,
                gov_agency_type,
                lot_acres::float8 AS acres,
                assessed_total::float8 AS assessed,
                latitude AS lat,
                longitude AS lon
            FROM core.parcels_{st}
            WHERE {' AND '.join(clauses)}
            ORDER BY lot_acres DESC NULLS LAST, assessed_total DESC NULLS LAST
            LIMIT %s
            """,
            params,
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
                "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")},
            }
            for r in rows
            if r.get("lon") is not None and r.get("lat") is not None
        ],
    }


@app.get("/api/brands/expansion")
def api_brands_expansion(
    sector: str | None = None,
    saturation_tier: str | None = None,
    q: str | None = None,
    limit: int = 80,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Lists all 65 tracked QSR, Grocery/Fuel, Big-Box & Hotel brands with NC saturation, recent vs plan & white-space ZIPs."""
    clauses = ["1=1"]
    params: list[Any] = []
    if sector and sector.lower() != "all":
        clauses.append("sector = %s")
        params.append(sector.strip().lower())
    if saturation_tier and saturation_tier.lower() != "all":
        clauses.append("saturation_tier = %s")
        params.append(saturation_tier.strip().upper())
    if q and q.strip():
        pat = f"%{q.strip()}%"
        clauses.append("(brand_name ILIKE %s OR parent_company ILIKE %s OR sub_sector ILIKE %s OR stated_growth_strategy ILIKE %s)")
        params.extend([pat, pat, pat, pat])
    params.append(max(1, min(int(limit), 100)))
    with db.connection() as conn:
        items = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT
                    brand_code, brand_name, sector, sub_sector, ticker, parent_company,
                    stated_growth_strategy, stated_annual_us_openings, stated_annual_nc_target,
                    target_prototype_summary, min_acres::float8 AS min_acres, max_acres::float8 AS max_acres,
                    min_vpd, min_med_income, target_wealth_tiers, re_structure,
                    existing_nc_locations, counties_present, zips_present,
                    nc_stores_per_1m_pop::float8 AS nc_stores_per_1m_pop,
                    saturation_tier, recent_additions_24m, planned_announced_count,
                    pace_vs_plan_pct::float8 AS pace_vs_plan_pct, pace_vs_plan_status,
                    top_expansion_counties_json, top_whitespace_zips_json
                FROM enrichment.brand_expansion_profiles
                WHERE {' AND '.join(clauses)}
                ORDER BY (planned_announced_count + recent_additions_24m) DESC, stated_annual_nc_target DESC, existing_nc_locations DESC
                LIMIT %s
                """,
                params,
            ).fetchall()
        ]
    return {"count": len(items), "items": items}


@app.get("/api/brands/{brand_code}")
def api_brand_detail(
    brand_code: str,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Deep-dive brand scorecard: stated strategy, NC footprint, planned/announced sites & top predicted white-space ZIPs + candidate parcels."""
    bc = brand_code.strip().lower()
    with db.connection() as conn:
        prof = conn.execute(
            """
            SELECT
                brand_code, brand_name, sector, sub_sector, ticker, parent_company,
                stated_growth_strategy, stated_annual_us_openings, stated_annual_nc_target,
                target_prototype_summary, min_acres::float8 AS min_acres, max_acres::float8 AS max_acres,
                min_vpd, min_med_income, target_wealth_tiers, re_structure,
                existing_nc_locations, counties_present, zips_present,
                nc_stores_per_1m_pop::float8 AS nc_stores_per_1m_pop,
                saturation_tier, recent_additions_24m, planned_announced_count,
                pace_vs_plan_pct::float8 AS pace_vs_plan_pct, pace_vs_plan_status,
                top_expansion_counties_json, top_whitespace_zips_json
            FROM enrichment.brand_expansion_profiles
            WHERE brand_code = %s
            """,
            (bc,),
        ).fetchone()
        if not prof:
            raise HTTPException(status_code=404, detail="Brand not found")

        planned_sites = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    location_uid, status, canonical_id::text AS canonical_id,
                    county_fips, city, zip5, address, location_name,
                    evidence_source, evidence_detail, event_date::text AS event_date,
                    valuation::float8 AS valuation, vpd,
                    ST_X(geom) AS lon, ST_Y(geom) AS lat
                FROM enrichment.brand_locations
                WHERE state_fips = '37' AND brand_code = %s AND status IN ('planned_announced', 'recent_opening')
                ORDER BY event_date DESC NULLS LAST, valuation DESC NULLS LAST
                LIMIT 60
                """,
                (bc,),
            ).fetchall()
        ]
        whitespace = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    prediction_uid, zip5, city, county_fips,
                    likelihood_score, likelihood_tier, existing_in_zip, planned_in_zip,
                    nearest_brand_store_mi::float8 AS nearest_brand_store_mi,
                    peer_brands_present_count, peer_brands_present,
                    zip_growth_score, zip_forecast_tier, est_new_residents_2_3yr,
                    net_jobs_2_3yr, baseline_med_income, max_corridor_vpd,
                    matching_candidate_parcels, top_candidate_parcels_json, rationale,
                    ST_X(centroid) AS lon, ST_Y(centroid) AS lat
                FROM enrichment.brand_whitespace_predictions
                WHERE state_fips = '37' AND brand_code = %s
                ORDER BY likelihood_score DESC
                LIMIT 15
                """,
                (bc,),
            ).fetchall()
        ]
    return {
        "profile": dict(prof),
        "planned_and_recent": planned_sites,
        "whitespace_predictions": whitespace,
    }


@app.get("/api/map/brand-expansion")
def api_map_brand_expansion(
    brand_code: str = Query(..., description="Brand code e.g. wawa, 7_brew, dutch_bros, publix, walmart, hilton"),
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """GeoJSON FeatureCollection of a brand's existing NC stores, planned/announced sites, AND top white-space target ZIPs."""
    bc = brand_code.strip().lower()
    features: list[dict[str, Any]] = []
    with db.connection() as conn:
        for r in conn.execute(
            """
            SELECT location_uid, brand_name, status, canonical_id::text AS cid,
                   city, zip5, address, location_name, evidence_source,
                   event_date::text AS dt, valuation::float8 AS val, vpd,
                   ST_X(geom) AS lon, ST_Y(geom) AS lat
            FROM enrichment.brand_locations
            WHERE state_fips = '37' AND brand_code = %s AND geom IS NOT NULL
            LIMIT 1200
            """,
            (bc,),
        ).fetchall():
            if r["lon"] is None or r["lat"] is None:
                continue
            features.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
                    "properties": {
                        "kind": r["status"],
                        "cid": r["cid"],
                        "brand": r["brand_name"],
                        "title": r["location_name"] or r["brand_name"],
                        "addr": r["address"],
                        "city": r["city"],
                        "zip5": r["zip5"],
                        "src": r["evidence_source"],
                        "dt": r["dt"],
                        "val": r["val"],
                        "vpd": r["vpd"],
                    },
                }
            )
        for r in conn.execute(
            """
            SELECT zip5, city, brand_name, likelihood_score, likelihood_tier,
                   est_new_residents_2_3yr, baseline_med_income, max_corridor_vpd,
                   matching_candidate_parcels, rationale,
                   ST_X(centroid) AS lon, ST_Y(centroid) AS lat
            FROM enrichment.brand_whitespace_predictions
            WHERE state_fips = '37' AND brand_code = %s AND centroid IS NOT NULL
            ORDER BY likelihood_score DESC
            LIMIT 15
            """,
            (bc,),
        ).fetchall():
            if r["lon"] is None or r["lat"] is None:
                continue
            features.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
                    "properties": {
                        "kind": "whitespace_target",
                        "brand": r["brand_name"],
                        "title": f"🎯 {r['brand_name']} White-Space: {r['city'] or r['zip5']} ({r['zip5']})",
                        "score": r["likelihood_score"],
                        "tier": r["likelihood_tier"],
                        "est_res": r["est_new_residents_2_3yr"],
                        "med_inc": r["baseline_med_income"],
                        "vpd": r["max_corridor_vpd"],
                        "cands": r["matching_candidate_parcels"],
                        "rationale": r["rationale"],
                    },
                }
            )
    return {"type": "FeatureCollection", "features": features}


@app.get("/api/map/billboards")
def api_map_billboards(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    mode: str = "all",
    limit: int = 600,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """NC NCDOT-permitted billboards (Digital / Scarce / All) OR new-billboard-eligible highway parcels."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    lim = max(1, min(int(limit), 1000))
    m = (mode or "all").strip().lower()
    with db.connection() as conn:
        if m == "eligible_new":
            rows = conn.execute(
                """
                SELECT
                    p.canonical_id::text AS cid,
                    p.situs_address AS addr,
                    p.situs_city AS city,
                    p.owner_name AS owner,
                    p.zoning_code AS zone,
                    p.lot_acres::float8 AS acres,
                    p.assessed_total::float8 AS assessed,
                    COALESCE(pi.direct_vpd, pi.nearby_vpd) AS vpd,
                    ST_X(p.centroid) AS lon,
                    ST_Y(p.centroid) AS lat
                FROM core.parcels_37 p
                LEFT JOIN enrichment.parcel_intel pi ON pi.canonical_id = p.canonical_id AND pi.state_fips = '37'
                WHERE p.billboard_eligible_new = TRUE
                  AND p.centroid IS NOT NULL
                  AND p.centroid && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
                ORDER BY COALESCE(pi.direct_vpd, pi.nearby_vpd, 0) DESC
                LIMIT %s
                """,
                (x1, y1, x2, y2, lim),
            ).fetchall()
            return {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
                        "properties": {**{k: v for k, v in r.items() if k not in ("lon", "lat")}, "kind": "eligible_new"},
                    }
                    for r in rows
                    if r.get("lon") is not None and r.get("lat") is not None
                ],
            }

        clauses = ["state_fips = '37'", "geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)"]
        params: list[Any] = [x1, y1, x2, y2]
        if m == "digital":
            clauses.append("is_digital = TRUE")
        elif m == "scarce":
            clauses.append("scarcity_tier = 'TROPHY_SCARCE'")
        params.append(lim)
        rows = conn.execute(
            f"""
            SELECT
                billboard_uid AS uid,
                canonical_id::text AS cid,
                permit_tag AS tag,
                route_name AS route,
                operator_group AS op,
                operator_name AS op_raw,
                structure_type AS stype,
                sign_type AS sgtype,
                face_type AS face,
                is_digital AS dig,
                sign_area_sqft::float8 AS area,
                nearby_vpd AS vpd,
                jurisdiction_status AS jstat,
                est_monthly_rent_low AS r_lo,
                est_monthly_rent_high AS r_hi,
                scarcity_tier AS scarce,
                city_name AS city,
                county_name AS county,
                ST_X(geom) AS lon,
                ST_Y(geom) AS lat
            FROM enrichment.billboards
            WHERE {' AND '.join(clauses)}
            ORDER BY is_digital DESC, est_monthly_rent_high DESC NULLS LAST
            LIMIT %s
            """,
            params,
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
                "properties": {**{k: v for k, v in r.items() if k not in ("lon", "lat")}, "kind": "digital" if r.get("dig") else "static"},
            }
            for r in rows
            if r.get("lon") is not None and r.get("lat") is not None
        ],
    }


@app.get("/api/map/cell-towers")
def api_map_cell_towers(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    filter_mode: str = "all",
    limit: int = 600,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Official FCC ASR NC cellular & wireless towers with height, TowerCo & passive landowner lease estimate."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    lim = max(1, min(int(limit), 1000))
    fm = (filter_mode or "all").strip().lower()
    clauses = ["state_fips = '37'", "geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)"]
    params: list[Any] = [x1, y1, x2, y2]
    if fm == "landowner_lease":
        clauses.append("parcel_owner_is_towerco = FALSE AND est_monthly_rent_high > 0")
    elif fm == "major_towerco":
        clauses.append("towerco_group IN ('American Tower', 'Crown Castle', 'SBA Communications', 'Vertical Bridge', 'Verizon Wireless', 'AT&T Mobility', 'T-Mobile')")
    params.append(lim)
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                tower_uid AS uid,
                canonical_id::text AS cid,
                fcc_reg_num AS reg,
                lifecycle_status AS status,
                structure_type AS stype,
                height_agl_ft::float8 AS h_ft,
                constructed_date::text AS built,
                towerco_group AS towerco,
                owner_name AS owner_raw,
                parcel_owner_is_towerco AS fee_owned,
                est_monthly_rent_low AS r_lo,
                est_monthly_rent_high AS r_hi,
                site_address AS addr,
                site_city AS city,
                ST_X(geom) AS lon,
                ST_Y(geom) AS lat
            FROM enrichment.cell_towers
            WHERE {' AND '.join(clauses)}
            ORDER BY est_monthly_rent_high DESC NULLS LAST, height_agl_ft DESC NULLS LAST
            LIMIT %s
            """,
            params,
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [float(r["lon"]), float(r["lat"])]},
                "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")},
            }
            for r in rows
            if r.get("lon") is not None and r.get("lat") is not None
        ],
    }


@app.get("/api/billboards/ordinances")
def api_billboard_ordinances(
    status: str | None = None,
    q: str | None = None,
    level: str | None = None,
    limit: int = 160,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """NC Billboard Moratorium, Cap-and-Replace & Allowed Jurisdictions Matrix with spacing, zoning & 5-step process."""
    clauses = ["state_fips = '37'"]
    params: list[Any] = []
    if status and status.lower() != "all":
        clauses.append("ordinance_status = %s")
        params.append(status.strip().upper())
    if level and level.lower() != "all":
        clauses.append("jurisdiction_level = %s")
        params.append(level.strip().lower())
    if q and q.strip():
        pat = f"%{q.strip()}%"
        clauses.append("(jurisdiction_name ILIKE %s OR county_name ILIKE %s OR eligible_zoning_summary ILIKE %s)")
        params.extend([pat, pat, pat])
    params.append(max(1, min(int(limit), 200)))
    with db.connection() as conn:
        items = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT
                    jurisdiction_key, jurisdiction_level, jurisdiction_name,
                    county_fips, county_name, ordinance_status,
                    new_static_allowed, digital_allowed, cap_and_replace_credits,
                    moratorium_since_year, min_spacing_interstate_ft, min_spacing_primary_ft,
                    max_height_ft, max_area_sqft, eligible_zoning_summary,
                    location_rules_summary, permitting_process_steps, ordinance_citation,
                    scarcity_investment_thesis, existing_ncdot_billboards, existing_digital_count
                FROM enrichment.nc_billboard_ordinances
                WHERE {' AND '.join(clauses)}
                ORDER BY
                    CASE jurisdiction_level WHEN 'state' THEN 0 WHEN 'municipality' THEN 1 ELSE 2 END,
                    CASE ordinance_status WHEN 'CAP_AND_REPLACE_DIGITAL' THEN 1 WHEN 'PROHIBITED_MORATORIUM' THEN 2 ELSE 3 END,
                    existing_ncdot_billboards DESC,
                    jurisdiction_name ASC
                LIMIT %s
                """,
                params,
            ).fetchall()
        ]
    return {"count": len(items), "items": items}


@app.get("/api/mixed-use/summary")
def api_mixed_use_summary(
    state_fips: str = "37",
    limit: int = 25,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Summary of multi-use parcel components, parcel lineage, and top mixed-use/redeveloping NC parcels."""
    st = state_fips.strip().zfill(2)
    lim = max(1, min(int(limit), 100))
    with db.connection() as conn:
        by_component = [
            dict(r)
            for r in conn.execute(
                """
                SELECT horizon, component_use, COUNT(*)::int AS cnt,
                       SUM(COALESCE(units_or_spaces, 0))::bigint AS total_units_or_spaces,
                       ROUND(SUM(COALESCE(area_sqft, 0))::numeric, 0)::float8 AS total_sqft
                FROM core.parcel_use_components
                WHERE state_fips = %s
                GROUP BY horizon, component_use
                ORDER BY horizon, cnt DESC
                """,
                (st,),
            ).fetchall()
        ]
        by_lineage = [
            dict(r)
            for r in conn.execute(
                """
                SELECT event_type, COUNT(*)::int AS cnt, COUNT(DISTINCT group_key)::int AS groups
                FROM core.parcel_lineage
                WHERE state_fips = %s
                GROUP BY event_type
                ORDER BY cnt DESC
                """,
                (st,),
            ).fetchall()
        ]
        top_parcels = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    canonical_id::text AS canonical_id,
                    county_fips, situs_address, situs_city, situs_zip5,
                    owner_name, use_category, is_mixed_use,
                    use_mix_summary, planned_use_mix_summary, component_count,
                    assessed_total::float8 AS assessed_total,
                    latitude, longitude
                FROM core.parcels
                WHERE state_fips = %s AND is_mixed_use = TRUE
                ORDER BY component_count DESC, assessed_total DESC NULLS LAST
                LIMIT %s
                """,
                (st, lim),
            ).fetchall()
        ]
    return {
        "state_fips": st,
        "components": by_component,
        "lineage": by_lineage,
        "top_mixed_use_parcels": top_parcels,
    }


@app.get("/api/gov-ownership/summary")
def api_gov_ownership_summary(
    state_fips: str = "37",
    county_fips: str = "000",
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Returns NC statewide ('000') or county-level breakdown of government-owned parcels by tier and agency type."""
    st = state_fips.strip().zfill(2)
    cf = county_fips.strip().zfill(3)
    with db.connection() as conn:
        by_level = [
            dict(r)
            for r in conn.execute(
                """
                SELECT gov_level,
                       SUM(parcel_count)::int AS parcel_count,
                       ROUND(SUM(total_acres)::numeric, 1)::float8 AS total_acres,
                       ROUND(SUM(total_assessed)::numeric, 0)::float8 AS total_assessed
                FROM enrichment.gov_ownership_summary
                WHERE state_fips = %s AND county_fips = %s
                GROUP BY gov_level
                ORDER BY parcel_count DESC
                """,
                (st, cf),
            ).fetchall()
        ]
        by_agency = [
            dict(r)
            for r in conn.execute(
                """
                SELECT gov_level, gov_agency_type, parcel_count,
                       total_acres::float8 AS total_acres,
                       total_assessed::float8 AS total_assessed
                FROM enrichment.gov_ownership_summary
                WHERE state_fips = %s AND county_fips = %s
                ORDER BY parcel_count DESC
                """,
                (st, cf),
            ).fetchall()
        ]
    return {
        "state_fips": st,
        "county_fips": cf,
        "total_gov_parcels": sum(x["parcel_count"] for x in by_level),
        "total_gov_acres": round(sum(x["total_acres"] or 0 for x in by_level), 1),
        "by_level": by_level,
        "by_agency": by_agency,
    }


# ---------------------------------------------------------------------------
# Owner Identity & Knowledge Graph APIs (Graph A Extension / Standalone API)
# ---------------------------------------------------------------------------


@app.get("/api/identity/parcel/{canonical_id}")
def api_identity_parcel_network(
    canonical_id: str,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Evidence-backed Owner Knowledge Graph network for any parcel."""
    from pzil.queries import get_owner_network

    res = get_owner_network(db, canonical_id)
    if not res.get("found"):
        raise HTTPException(status_code=404, detail="Parcel not found")
    if user.get("is_public"):
        return _sanitize_public_owner_network(res)
    return res


@app.get("/api/identity/pilot-metrics")
def api_identity_pilot_metrics(
    state_fips: str = "37",
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Returns live Go/No-Go Pilot metrics across all NC Car Washes."""
    from pzil.identity_graph.owner_graph import compute_carwash_pilot_metrics

    res = compute_carwash_pilot_metrics(db, state_fips=state_fips)
    if user.get("is_public"):
        return _sanitize_public_pilot_metrics(res)
    return res


class IdentityOverrideRequest(BaseModel):
    action: str
    entity_id: str | None = None
    target_entity_id: str | None = None
    edge_id: str | None = None
    reason: str | None = None


@app.post("/api/identity/override")
def api_identity_override(
    req: IdentityOverrideRequest,
    user: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Human-in-the-loop reversible Confirm / Split / Merge / Reject override."""
    from pzil.queries import record_identity_override

    try:
        return record_identity_override(
            db,
            action=req.action,
            entity_id=req.entity_id,
            target_entity_id=req.target_entity_id,
            edge_id=req.edge_id,
            actor=str(user.get("email") or user.get("sub") or "user"),
            reason=req.reason,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# === Schema 33: NC Rental Listings Ledger & Self-Calibrating Rent AVM ===


@app.get("/api/parcels/{canonical_id}/rent-estimate")
def api_parcel_rent_estimate(
    canonical_id: str,
    beds: int | None = Query(default=None, ge=0, le=6),
    radius_miles: float = Query(default=2.5, ge=0.5, le=10.0),
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Self-calibrating parcel Rent AVM blending live rental comps, Zillow ZORI, HUD SAFMR, Tract ACS & ZIP calibration."""
    from pzil.analysis.rent_engine import estimate_parcel_rent

    res = estimate_parcel_rent(db, canonical_id, beds_override=beds, radius_miles=radius_miles)
    if res.get("error"):
        raise HTTPException(status_code=404, detail=res["error"])
    return res


@app.get("/api/map/rentals")
def api_map_rentals(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    state_fips: str = "37",
    property_type: str = "all",
    status: str = "active",
    limit: int = 800,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Live & recently leased rental listings in viewport for map overlay."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    lim = max(1, min(int(limit), 1200))
    clauses = ["r.geom IS NOT NULL", "r.geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)", "r.rent_mid IS NOT NULL"]
    params: list[Any] = [x1, y1, x2, y2]
    if state_fips and state_fips.upper() != "ALL":
        clauses.append("r.state_fips = %s")
        params.append(state_fips.strip().zfill(2))
    if property_type and property_type != "all":
        if property_type == "th_condo":
            clauses.append("r.property_type IN ('townhouse', 'condo')")
        elif property_type == "apt_mf":
            clauses.append("r.property_type IN ('apartment', 'duplex_mf')")
        else:
            clauses.append("r.property_type = %s")
            params.append(property_type)
    if status == "active":
        clauses.append("r.status = 'active'")
    elif status == "leased":
        clauses.append("r.status = 'leased_or_delisted'")
    elif status == "price_cut":
        clauses.append("r.status = 'active' AND r.price_cut_count > 0")
    params.append(lim)

    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                r.rental_uid, r.canonical_id::text AS cid,
                r.property_type AS ptype, r.property_name AS pname,
                r.address AS addr, r.city, r.zip5,
                r.rent_min::float8 AS rmin, r.rent_max::float8 AS rmax, r.rent_mid::float8 AS rmid,
                r.beds_min::float8 AS beds, r.baths_min::float8 AS baths,
                r.sqft_min AS sqft, r.rent_psf_monthly::float8 AS psf,
                r.available_units AS units, r.days_on_market AS dom,
                r.price_cut_count AS cuts, r.price_change_pct::float8 AS chg_pct,
                r.status, r.feed_source AS src, r.listing_url AS url,
                r.longitude AS lon, r.latitude AS lat
            FROM market.rental_listings r
            WHERE {' AND '.join(clauses)}
            ORDER BY (r.property_type = 'sfr') DESC, r.last_seen_at DESC
            LIMIT %s
            """,
            params,
        ).fetchall()

    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
            "properties": {k: v for k, v in r.items() if k not in ("lon", "lat")},
        }
        for r in rows
        if r.get("lon") is not None and r.get("lat") is not None
    ]
    return {"type": "FeatureCollection", "features": features}


@app.get("/api/rentals/search")
def api_search_rentals(
    q: str = "",
    state_fips: str = "37",
    property_type: str = "all",
    status: str = "active",
    limit: int = 40,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Search tracked NC rental listings + summary & calibration health."""
    lim = max(1, min(int(limit), 100))
    clauses = ["r.rent_mid IS NOT NULL"]
    params: list[Any] = []
    if state_fips and state_fips.upper() != "ALL":
        clauses.append("r.state_fips = %s")
        params.append(state_fips.strip().zfill(2))
    if property_type and property_type != "all":
        if property_type == "th_condo":
            clauses.append("r.property_type IN ('townhouse', 'condo')")
        elif property_type == "apt_mf":
            clauses.append("r.property_type IN ('apartment', 'duplex_mf')")
        else:
            clauses.append("r.property_type = %s")
            params.append(property_type)
    if status == "active":
        clauses.append("r.status = 'active'")
    elif status == "leased":
        clauses.append("r.status = 'leased_or_delisted'")
    elif status == "price_cut":
        clauses.append("r.status = 'active' AND r.price_cut_count > 0")
    if q.strip():
        like = f"%{q.strip()}%"
        clauses.append("(r.address ILIKE %s OR r.city ILIKE %s OR r.zip5 ILIKE %s OR r.property_name ILIKE %s)")
        params.extend([like, like, like, like])

    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                r.rental_uid, r.canonical_id::text AS canonical_id,
                r.property_type, r.property_name, r.address, r.city, r.zip5,
                r.rent_min::float8 AS rent_min, r.rent_max::float8 AS rent_max, r.rent_mid::float8 AS rent_mid,
                r.beds_min::float8 AS beds_min, r.beds_max::float8 AS beds_max,
                r.baths_min::float8 AS baths_min, r.sqft_min, r.sqft_max,
                r.rent_psf_monthly::float8 AS rent_psf_monthly,
                r.available_units, r.days_on_market, r.price_cut_count,
                r.price_change_pct::float8 AS price_change_pct,
                r.status, r.feed_source, r.listing_url,
                r.latitude, r.longitude, r.first_seen_at, r.last_seen_at
            FROM market.rental_listings r
            WHERE {' AND '.join(clauses)}
            ORDER BY r.last_seen_at DESC, r.rent_mid DESC
            LIMIT %s
            """,
            [*params, lim],
        ).fetchall()

        summary = conn.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE status = 'active') AS active_total,
                COUNT(*) FILTER (WHERE status = 'active' AND property_type = 'sfr') AS active_sfr,
                COUNT(*) FILTER (WHERE status = 'active' AND property_type IN ('townhouse', 'condo')) AS active_th_condo,
                COUNT(*) FILTER (WHERE status = 'active' AND property_type IN ('apartment', 'duplex_mf')) AS active_apt_mf,
                COUNT(*) FILTER (WHERE status = 'leased_or_delisted') AS leased_total,
                COUNT(*) FILTER (WHERE status = 'active' AND price_cut_count > 0) AS price_cut_total,
                ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY rent_mid) FILTER (WHERE status = 'active' AND property_type = 'sfr')::numeric, 0) AS median_sfr_rent,
                ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY rent_mid) FILTER (WHERE status = 'active' AND property_type IN ('apartment', 'duplex_mf'))::numeric, 0) AS median_apt_rent
            FROM market.rental_listings
            WHERE state_fips = '37'
            """
        ).fetchone()

        cal = conn.execute(
            """
            SELECT run_at, sample_size, raw_mape_pct::float8 AS raw_mape_pct,
                   calibrated_mape_pct::float8 AS calibrated_mape_pct,
                   sfr_mape_pct::float8 AS sfr_mape_pct,
                   median_abs_error_usd::float8 AS median_abs_error_usd,
                   within_10pct_rate::float8 AS within_10pct_rate,
                   within_15pct_rate::float8 AS within_15pct_rate,
                   snapshot_rows_count
            FROM enrichment.rental_model_calibration
            WHERE state_fips = '37'
            ORDER BY run_at DESC
            LIMIT 1
            """
        ).fetchone()

    return {
        "count": len(rows),
        "summary": dict(summary) if summary else {},
        "calibration": dict(cal) if cal else None,
        "results": rows,
    }


@app.get("/api/rentals/calibration")
def api_rentals_calibration(
    state_fips: str = "37",
    limit: int = 30,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Historical Rent AVM calibration & accuracy tracking ledger."""
    with db.connection() as conn:
        runs = conn.execute(
            """
            SELECT id, run_at, active_listings_count, leased_history_count, snapshot_rows_count,
                   sample_size, raw_mape_pct::float8 AS raw_mape_pct,
                   calibrated_mape_pct::float8 AS calibrated_mape_pct,
                   sfr_mape_pct::float8 AS sfr_mape_pct, apt_mape_pct::float8 AS apt_mape_pct,
                   median_abs_error_usd::float8 AS median_abs_error_usd,
                   within_10pct_rate::float8 AS within_10pct_rate,
                   within_15pct_rate::float8 AS within_15pct_rate,
                   notes
            FROM enrichment.rental_model_calibration
            WHERE state_fips = %s
            ORDER BY run_at DESC
            LIMIT %s
            """,
            (state_fips.strip().zfill(2), max(1, min(int(limit), 100))),
        ).fetchall()
    return {"count": len(runs), "runs": runs}


@app.get("/api/map/historic-districts")
def api_map_historic_districts(
    state_fips: str = "37",
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Official municipal Local Historic District (HDO) overlay polygons."""
    import json as _json

    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT district_uid, municipality, district_name, overlay_code,
                   demo_delay_days, coa_required, design_standards_url,
                   ST_AsGeoJSON(geom, 5) AS geom_json
            FROM enrichment.local_historic_districts
            WHERE state_fips = %s AND geom IS NOT NULL
            ORDER BY district_name
            """,
            (state_fips.strip().zfill(2),),
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": _json.loads(r["geom_json"]),
                "properties": {k: v for k, v in r.items() if k != "geom_json"},
            }
            for r in rows
            if r.get("geom_json")
        ],
    }


@app.get("/api/map/broadband-hex")
def api_map_broadband_hex(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    limit: int = 1200,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Statewide NC FCC BDC v8 Level-6 Hexbin Fiber & Broadband availability polygons."""
    import json as _json

    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    lim = max(1, min(int(limit), 2000))
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT hex_id, county, total_bsl,
                   pct_served::float8 AS pct_served,
                   pct_unserved::float8 AS pct_unserved,
                   pct_fiber::float8 AS pct_fiber,
                   pct_cable::float8 AS pct_cable,
                   pct_lfw::float8 AS pct_lfw,
                   ST_AsGeoJSON(geom, 4) AS geom_json
            FROM enrichment.nc_broadband_hex6_map
            WHERE geom IS NOT NULL
              AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
            LIMIT %s
            """,
            (x1, y1, x2, y2, lim),
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": _json.loads(r["geom_json"]),
                "properties": {k: v for k, v in r.items() if k != "geom_json"},
            }
            for r in rows
            if r.get("geom_json")
        ],
    }


@app.get("/api/map/power-utilities")
def api_map_power_utilities(
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Statewide NC Electric Retail Service Territories with EIA-861 2025 rates & SAIDI reliability."""
    import json as _json

    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT utility_uid, eia_utility_id, utility_name, ownership_type, holding_co,
                   rate_year,
                   res_rate_cents_kwh::float8 AS res_rate_cents_kwh,
                   com_rate_cents_kwh::float8 AS com_rate_cents_kwh,
                   ind_rate_cents_kwh::float8 AS ind_rate_cents_kwh,
                   reliability_year,
                   saidi_all_min::float8 AS saidi_all_min,
                   saifi_all_cnt::float8 AS saifi_all_cnt,
                   saidi_no_med_min::float8 AS saidi_no_med_min,
                   highest_dist_kv::float8 AS highest_dist_kv,
                   ST_AsGeoJSON(ST_SimplifyPreserveTopology(geom, 0.002), 4) AS geom_json
            FROM enrichment.nc_electric_utilities
            WHERE state_fips = '37' AND geom IS NOT NULL
            """
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": _json.loads(r["geom_json"]),
                "properties": {k: v for k, v in r.items() if k != "geom_json"},
            }
            for r in rows
            if r.get("geom_json")
        ],
    }


@app.get("/api/map/transmission-lines")
def api_map_transmission_lines(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    limit: int = 1200,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """HIFLD NC High-Voltage Electric Power Transmission Lines (69kV-500kV)."""
    import json as _json

    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    lim = max(1, min(int(limit), 2500))
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT line_uid, owner, line_type, status,
                   voltage_kv::float8 AS voltage_kv, volt_class, sub_1, sub_2,
                   ST_AsGeoJSON(ST_Simplify(geom, 0.0002), 5) AS geom_json
            FROM enrichment.nc_transmission_lines
            WHERE state_fips = '37'
              AND geom IS NOT NULL
              AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
            ORDER BY voltage_kv DESC NULLS LAST
            LIMIT %s
            """,
            (x1, y1, x2, y2, lim),
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": _json.loads(r["geom_json"]),
                "properties": {k: v for k, v in r.items() if k != "geom_json"},
            }
            for r in rows
            if r.get("geom_json")
        ],
    }


@app.get("/api/map/ev-chargers")
def api_map_ev_chargers(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    dcfc_only: bool = False,
    limit: int = 800,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """USDOT BTS / NREL AFDC NC Public EV Charging Stations (DC Fast & Level 2)."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    lim = max(1, min(int(limit), 2000))
    dcfc_sql = "AND dc_fast_count > 0" if dcfc_only else ""
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT station_uid, station_name, street_address, city, zip5,
                   ev_network, dc_fast_count, level2_count, funding_sources,
                   open_date::text AS open_date, latitude, longitude
            FROM enrichment.nc_ev_charging_stations
            WHERE state_fips = '37'
              AND geom IS NOT NULL
              {dcfc_sql}
              AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
            ORDER BY dc_fast_count DESC, level2_count DESC
            LIMIT %s
            """,
            (x1, y1, x2, y2, lim),
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [r["longitude"], r["latitude"]]},
                "properties": {k: v for k, v in r.items() if k not in ("latitude", "longitude")},
            }
            for r in rows
            if r.get("latitude") is not None and r.get("longitude") is not None
        ],
    }


@app.get("/api/map/power-generators")
def api_map_power_generators(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    stage: str = "all",
    limit: int = 600,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """EIA-860M Operating & Planned NC Power Plants, Solar Farms & Battery Storage (BESS)."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    lim = max(1, min(int(limit), 1500))
    st_filter = "AND lifecycle_stage = %s" if stage in ("operating", "planned", "retired") else "AND lifecycle_stage IN ('operating','planned')"
    params: list[Any] = [x1, y1, x2, y2]
    if stage in ("operating", "planned", "retired"):
        params.append(stage)
    params.append(lim)
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT plant_id, plant_name, entity_name, county_name, lifecycle_stage,
                   MIN(technology) AS technology, MIN(status_code) AS status_code,
                   ROUND(SUM(nameplate_mw)::numeric, 1)::float8 AS total_mw,
                   ROUND(COALESCE(SUM(energy_capacity_mwh), 0)::numeric, 1)::float8 AS total_mwh,
                   MIN(planned_op_year) AS planned_op_year,
                   MIN(operating_year) AS operating_year,
                   AVG(latitude)::float8 AS latitude,
                   AVG(longitude)::float8 AS longitude
            FROM enrichment.nc_power_generators
            WHERE state_fips = '37'
              AND geom IS NOT NULL
              AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
              {st_filter}
            GROUP BY plant_id, plant_name, entity_name, county_name, lifecycle_stage
            ORDER BY CASE WHEN lifecycle_stage = 'planned' THEN 0 ELSE 1 END, total_mw DESC NULLS LAST
            LIMIT %s
            """,
            params,
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [r["longitude"], r["latitude"]]},
                "properties": {k: v for k, v in r.items() if k not in ("latitude", "longitude")},
            }
            for r in rows
            if r.get("latitude") is not None and r.get("longitude") is not None
        ],
    }


@app.get("/api/map/public-assistance-tracts")
def api_map_public_assistance_tracts(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    limit: int = 800,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Schema 37 NC Tract-level Public Assistance (HUD Section 8 HCV + ACS5 SNAP/TANF/SSI/Medicaid/Severe Rent Burden)."""
    import json as _json

    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    lim = max(1, min(int(limit), 1500))
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT tract_geoid, tract_name, county_fips,
                   hcv_voucher_count, hcv_voucher_pct::float8 AS hcv_voucher_pct,
                   snap_pct::float8 AS snap_pct, cash_assist_pct::float8 AS cash_assist_pct,
                   ssi_pct::float8 AS ssi_pct, medicaid_pct::float8 AS medicaid_pct,
                   severe_rent_burden_pct::float8 AS severe_rent_burden_pct,
                   assistance_index::float8 AS assistance_index,
                   ST_AsGeoJSON(ST_SimplifyPreserveTopology(geom, 0.001), 4) AS geom_json
            FROM enrichment.nc_tract_public_assistance
            WHERE state_fips = '37' AND geom IS NOT NULL
              AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
            LIMIT %s
            """,
            (x1, y1, x2, y2, lim),
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": _json.loads(r["geom_json"]),
                "properties": {k: v for k, v in r.items() if k != "geom_json"},
            }
            for r in rows
            if r.get("geom_json")
        ],
    }


@app.get("/api/map/hud-housing")
def api_map_hud_housing(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    limit: int = 600,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Schema 37 NC HUD Public Housing Developments & Project-Based Section 8 Complexes."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    lim = max(1, min(int(limit), 1200))
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT housing_uid, program_type, property_name, pha_or_owner_name,
                   address, city, total_units, assisted_units,
                   pct_occupied::float8 AS pct_occupied, reac_score::float8 AS reac_score,
                   client_group, is_sec8, latitude, longitude
            FROM enrichment.nc_hud_assisted_housing
            WHERE state_fips = '37' AND geom IS NOT NULL
              AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
            ORDER BY assisted_units DESC NULLS LAST
            LIMIT %s
            """,
            (x1, y1, x2, y2, lim),
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [r["longitude"], r["latitude"]]},
                "properties": {k: v for k, v in r.items() if k not in ("latitude", "longitude")},
            }
            for r in rows
            if r.get("latitude") is not None and r.get("longitude") is not None
        ],
    }


@app.get("/api/map/social-facilities")
def api_map_social_facilities(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    limit: int = 700,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Schema 37 NC Homeless Shelters, Food Banks, Behavioral/Opioid Clinics & Correctional Facilities."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    lim = max(1, min(int(limit), 1500))
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT facility_uid, facility_category, facility_name, subtype,
                   street_address, city, capacity_or_pop, source_name, canonical_id, latitude, longitude
            FROM enrichment.nc_social_facilities
            WHERE state_fips = '37' AND geom IS NOT NULL
              AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
            LIMIT %s
            """,
            (x1, y1, x2, y2, lim),
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [r["longitude"], r["latitude"]]},
                "properties": {k: v for k, v in r.items() if k not in ("latitude", "longitude")},
            }
            for r in rows
            if r.get("latitude") is not None and r.get("longitude") is not None
        ],
    }


@app.get("/api/map/nonprofit-land")
def api_map_nonprofit_land(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    land_rich_only: bool = True,
    limit: int = 500,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Schema 37 IRS 990 Land-Rich / Revenue-Light Churches & Non-Profits (off-market infill land radar)."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    lim = max(1, min(int(limit), 1200))
    lr_sql = "AND is_land_rich_rev_light = TRUE" if land_rich_only else ""
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT ein, org_name, org_category, ntee_cd, street_address, city,
                   asset_amt, revenue_amt, canonical_id,
                   assessed_total::float8 AS assessed_total,
                   ROUND((lot_sqft / 43560.0)::numeric, 2)::float8 AS acres,
                   land_to_revenue_ratio::float8 AS land_to_revenue_ratio,
                   latitude, longitude
            FROM enrichment.nc_nonprofit_land_targets
            WHERE state_fips = '37' AND geom IS NOT NULL
              {lr_sql}
              AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
            ORDER BY assessed_total DESC NULLS LAST
            LIMIT %s
            """,
            (x1, y1, x2, y2, lim),
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [r["longitude"], r["latitude"]]},
                "properties": {k: v for k, v in r.items() if k not in ("latitude", "longitude")},
            }
            for r in rows
            if r.get("latitude") is not None and r.get("longitude") is not None
        ],
    }


@app.get("/api/map/alt-microlocation")
def api_map_alt_microlocation(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    layer: str = Query("transit", description="transit | tri | blight311 | emergency"),
    limit: int = 700,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Schema 38 NC Alternative Micro-Location overlays (LYNX Transit, EPA TRI, Charlotte 311, Fire/Hospitals)."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    lim = max(1, min(int(limit), 1500))
    with db.connection() as conn:
        if layer == "transit":
            rows = conn.execute(
                """
                SELECT stop_uid, mode, stop_name, line_or_routes,
                       avg_daily_boardings::float8 AS avg_daily_boardings, latitude, longitude
                FROM enrichment.nc_transit_stops
                WHERE state_fips = '37' AND geom IS NOT NULL
                  AND mode IN ('light_rail', 'streetcar')
                  AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
                LIMIT %s
                """,
                (x1, y1, x2, y2, lim),
            ).fetchall()
        elif layer == "tri":
            rows = conn.execute(
                """
                SELECT tri_facility_id, facility_name, parent_company, city, is_closed, latitude, longitude
                FROM enrichment.nc_epa_tri_facilities
                WHERE state_fips = '37' AND is_closed = FALSE AND geom IS NOT NULL
                  AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
                LIMIT %s
                """,
                (x1, y1, x2, y2, lim),
            ).fetchall()
        elif layer == "blight311":
            rows = conn.execute(
                """
                SELECT request_uid, signal_category, request_type, received_date::text AS received_date,
                       full_address, neighborhood_area, latitude, longitude
                FROM enrichment.nc_311_blight_signals
                WHERE state_fips = '37' AND geom IS NOT NULL
                  AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
                ORDER BY received_date DESC NULLS LAST
                LIMIT %s
                """,
                (x1, y1, x2, y2, lim),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT facility_uid, facility_type, facility_name, subtype, city, beds_or_pop, latitude, longitude
                FROM enrichment.nc_emergency_medical
                WHERE state_fips = '37' AND geom IS NOT NULL
                  AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
                LIMIT %s
                """,
                (x1, y1, x2, y2, lim),
            ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [r["longitude"], r["latitude"]]},
                "properties": {k: v for k, v in r.items() if k not in ("latitude", "longitude")},
            }
            for r in rows
            if r.get("latitude") is not None and r.get("longitude") is not None
        ],
    }


@app.get("/api/map/retail-quality-tracts")
def api_map_retail_quality_tracts(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    limit: int = 800,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Schema 39 NC Tract Retail Tenant Quality Index (Pawn/Vape/Payday vs Prime Anchors + Implied NNN $/SF)."""
    import json as _json

    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    lim = max(1, min(int(limit), 1500))
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT tract_geoid, tract_name, county_fips, total_classified_pois,
                   affluent_cnt, emerging_cnt, service_strip_cnt, subprime_distress_cnt,
                   pawn_cnt, payday_cnt, vape_smoke_cnt, cell_prepaid_cnt, dollar_cnt, nail_salon_cnt,
                   retail_quality_score::float8 AS retail_quality_score,
                   retail_grade,
                   est_retail_nnn_psf::float8 AS est_retail_nnn_psf,
                   ST_AsGeoJSON(ST_SimplifyPreserveTopology(geom, 0.001), 4) AS geom_json
            FROM enrichment.nc_tract_retail_quality
            WHERE state_fips = '37' AND geom IS NOT NULL
              AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
            LIMIT %s
            """,
            (x1, y1, x2, y2, lim),
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": _json.loads(r["geom_json"]),
                "properties": {k: v for k, v in r.items() if k != "geom_json"},
            }
            for r in rows
            if r.get("geom_json")
        ],
    }


@app.get("/api/map/retail-quality-pois")
def api_map_retail_quality_pois(
    bbox: str = Query(..., description="min_lon,min_lat,max_lon,max_lat"),
    limit: int = 900,
    _user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Schema 39 NC Classified Retail Quality POIs (Pawn/Payday/Vape/Cell Repair/Nail vs Whole Foods/Pilates/Brewery)."""
    x1, y1, x2, y2 = _parse_bbox_param(bbox)
    lim = max(1, min(int(limit), 2000))
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT poi_uid, canonical_id, tenant_name, tier, category,
                   quality_weight::float8 AS quality_weight, latitude, longitude
            FROM enrichment.nc_retail_quality_pois
            WHERE state_fips = '37' AND geom IS NOT NULL
              AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
            ORDER BY ABS(quality_weight) DESC
            LIMIT %s
            """,
            (x1, y1, x2, y2, lim),
        ).fetchall()
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [r["longitude"], r["latitude"]]},
                "properties": {k: v for k, v in r.items() if k not in ("latitude", "longitude")},
            }
            for r in rows
            if r.get("latitude") is not None and r.get("longitude") is not None
        ],
    }
