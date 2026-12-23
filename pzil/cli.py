"""Unified `pzil` CLI for seeding, collection, DuckDB builds, publishing, Rule Atlas, web & MCP."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import click

from pzil.collect.arcgis import pull_arcgis_to_raw_landing
from pzil.collect.building_codes import ingest_nc_building_codes
from pzil.collect.enrichment import fetch_census_acs5_tracts, pull_fema_nfhl_county, upsert_census_acs5
from pzil.collect.http import PoliteHttpClient
from pzil.collect.identity_sources import load_nc_sos_master_csv
from pzil.collect.nc_pipeline import (
    NC_COUNTY_FIPS,
    NC_PRIORITY_COUNTIES,
    ingest_fema_county_and_join,
    ingest_mecklenburg_sales,
    ingest_nconemap_county,
    sync_zoning_onto_parcels,
)
from pzil.collect.permits_deeds import ingest_nc_permits
from pzil.collect.regional_pipeline import ingest_state_parcels, ingest_state_permits
from pzil.collect.seed_sources import seed_sources_db
from pzil.collect.zoning import load_zoning_batch_dir
from pzil.config import load_settings
from pzil.db import Database
from pzil.etl.build_parcels import build_state_parcels_parquet
from pzil.etl.matcher import run_postgis_permit_matcher
from pzil.etl.publish_pg import publish_state_partition
from pzil.etl.tiles import build_state_pmtiles
from pzil.identity_graph.resolver import rebuild_nc_identity_graph
from pzil.mcp.server import run_mcp_stdio
from pzil.queries import get_data_freshness
from pzil.rule_atlas.loader import seed_rule_atlas_db


@click.group()
def main() -> None:
    """Propzilla (pzil) — Open-Source Spatial Real Estate Intelligence CLI."""


@main.command()
@click.option("--seeds-dir", type=click.Path(path_type=Path), default=Path("seeds"))
@click.option("--include-sc-bundles", is_flag=True, default=False)
def seed(seeds_dir: Path, include_sc_bundles: bool) -> None:
    """Seed ops.sources (NC active + SC/TN/VA staged) and Rule Atlas bundles."""
    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        src_counts = seed_sources_db(db, seeds_dir, include_staged_regional=True)
        ra_count = seed_rule_atlas_db(db, seeds_dir, include_sc=include_sc_bundles)
        click.echo(json.dumps({"sources_seeded": src_counts, "rule_atlas_bundles_seeded": ra_count}, indent=2))
    finally:
        db.close()


@main.command("collect-source")
@click.argument("source_id")
@click.option("--max-records", type=int, default=None)
def collect_source(source_id: str, max_records: int | None) -> None:
    """Pull a single enabled ArcGIS source into immutable raw_landing/ and log to ops.pulls."""
    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        with db.connection() as conn:
            src = conn.execute("SELECT * FROM ops.sources WHERE source_id = %s", (source_id,)).fetchone()
            if not src:
                raise click.ClickException(f"Unknown source_id: {source_id}")
        with PoliteHttpClient(user_agent=settings.user_agent) as client:
            where = "1=1"
            if src["adapter"] == "nconemap" and src["county_fips"]:
                where = f"cntyfips = '{src['county_fips']}'"
            receipt = pull_arcgis_to_raw_landing(
                client,
                source_id=source_id,
                endpoint=src["endpoint"],
                raw_dir=settings.data_dir,
                where=where,
                max_records=max_records,
            )
        with db.connection() as conn:
            conn.execute(
                """
                INSERT INTO ops.pulls (
                    source_id, state_fips, county_fips, finished_at, status,
                    row_count, byte_size, sha256, local_path
                )
                VALUES (%s, %s, %s, now(), 'delivered', %s, %s, %s, %s)
                """,
                (
                    source_id,
                    src["state_fips"],
                    src["county_fips"],
                    receipt.row_count,
                    receipt.byte_size,
                    receipt.sha256,
                    str(receipt.local_path),
                ),
            )
            conn.execute(
                "UPDATE ops.sources SET last_attempt_at = now(), last_success_at = now(), consecutive_fails = 0 WHERE source_id = %s",
                (source_id,),
            )
            conn.commit()
        click.echo(json.dumps({"source_id": source_id, "rows": receipt.row_count, "path": str(receipt.local_path)}, indent=2))
    finally:
        db.close()


@main.command("load-zoning")
@click.argument("batch_dir", type=click.Path(exists=True, path_type=Path))
@click.option("--prefix", multiple=True, default=("nc-",))
def load_zoning_cmd(batch_dir: Path, prefix: tuple[str, ...]) -> None:
    """Load archived Propzilla zoning Parquet batches into zoning.*."""
    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        stats = load_zoning_batch_dir(db, batch_dir, state_prefixes=prefix)
        click.echo(json.dumps(stats, indent=2))
    finally:
        db.close()


@main.command("load-census")
@click.option("--state", "state_fips", default="37")
@click.option("--year", default=2023, type=int)
def load_census_cmd(state_fips: str, year: int) -> None:
    """Fetch and load live Census ACS 5-Year tract demographics."""
    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        with PoliteHttpClient(user_agent=settings.user_agent) as client:
            rows = fetch_census_acs5_tracts(client, state_fips=state_fips, year=year, api_key=settings.census_api_key)
        n = upsert_census_acs5(db, rows)
        click.echo(json.dumps({"state_fips": state_fips, "year": year, "tracts_upserted": n}, indent=2))
    finally:
        db.close()


@main.command("pull-fema")
@click.option("--state", "state_fips", default="37")
@click.option("--county", "county_fips", required=True)
@click.option("--max-records", type=int, default=None)
def pull_fema_cmd(state_fips: str, county_fips: str, max_records: int | None) -> None:
    """Pull live FEMA NFHL flood hazard polygons for a county into raw_landing/."""
    settings = load_settings()
    with PoliteHttpClient(user_agent=settings.user_agent) as client:
        res = pull_fema_nfhl_county(
            client,
            state_fips=state_fips,
            county_fips=county_fips,
            raw_dir=settings.data_dir,
            max_records=max_records,
        )
    click.echo(json.dumps(res, indent=2))


@main.command("load-sos")
@click.argument("csv_path", type=click.Path(exists=True, path_type=Path))
def load_sos_cmd(csv_path: Path) -> None:
    """Load an official NC SOS Business Registration Master File CSV/TSV."""
    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        n = load_nc_sos_master_csv(db, csv_path)
        click.echo(json.dumps({"sos_entities_loaded": n}, indent=2))
    finally:
        db.close()


@main.command("rebuild-identity")
@click.option("--state", "state_fips", default="37")
def rebuild_identity_cmd(state_fips: str) -> None:
    """Rebuild NC Identity Graph entities and evidence-backed person links."""
    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        stats = rebuild_nc_identity_graph(db, state_fips=state_fips)
        click.echo(json.dumps(stats, indent=2))
    finally:
        db.close()


@main.command("match-permits")
@click.option("--state", "state_fips", default="37")
def match_permits_cmd(state_fips: str) -> None:
    """Match permits using true PostGIS ST_Contains + county-bounded address lanes."""
    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        stats = run_postgis_permit_matcher(db, state_fips=state_fips)
        click.echo(json.dumps(stats, indent=2))
    finally:
        db.close()


@main.command("publish-state")
@click.option("--state", "state_fips", default="37")
@click.option("--parquet", "parquet_path", type=click.Path(exists=True, path_type=Path), required=True)
@click.option("--build-id", default=None)
def publish_state_cmd(state_fips: str, parquet_path: Path, build_id: str | None) -> None:
    """Atomically stage, index, and swap a gated Parquet build into core.parcels_<state>."""
    settings = load_settings()
    bid = build_id or f"v={datetime.now(timezone.utc).strftime('%Y-%m-%d-%H%M')}-{state_fips}"
    db = Database.from_settings(settings, role="etl")
    try:
        n = publish_state_partition(db, state_fips=state_fips, build_id=bid, parquet_path=parquet_path)
        click.echo(json.dumps({"build_id": bid, "state_fips": state_fips, "published_rows": n}, indent=2))
    finally:
        db.close()


@main.command("build-tiles")
@click.option("--state", "state_fips", default="37")
def build_tiles_cmd(state_fips: str) -> None:
    """Compile PMTiles for a state partition using tippecanoe."""
    settings = load_settings()
    db = Database.from_settings(settings, role="app")
    try:
        out = build_state_pmtiles(
            db,
            state_fips=state_fips,
            tiles_dir=settings.tiles_dir,
            work_dir=settings.data_dir / "tile_work",
        )
        click.echo(json.dumps({"state_fips": state_fips, "pmtiles": str(out)}, indent=2))
    finally:
        db.close()


@main.command("freshness")
def freshness_cmd() -> None:
    """Print serving build versions, source health, and loaded Rule Atlas bundles."""
    settings = load_settings()
    db = Database.from_settings(settings, role="app")
    try:
        click.echo(json.dumps(get_data_freshness(db), default=str, indent=2))
    finally:
        db.close()


@main.command("mcp-stdio")
@click.option("--handle", default="local")
def mcp_stdio_cmd(handle: str) -> None:
    """Run strict read-only JSON-RPC 2.0 MCP server over stdin/stdout."""
    settings = load_settings()
    run_mcp_stdio(settings, handle=handle)


@main.command("web")
@click.option("--host", default="127.0.0.1")
@click.option("--port", default=8081, type=int)
def web_cmd(host: str, port: int) -> None:
    """Run FastAPI + MapLibre web application."""
    import uvicorn

    uvicorn.run("pzil.web.app:app", host=host, port=port)


@main.command("ingest-nc")
@click.option("--counties", default="priority", help="'priority' (top 12 metros), 'all' (100 counties), or comma-separated 3-digit FIPS e.g. '119,183'")
@click.option("--max-records", type=int, default=None, help="Optional per-county cap for fast canary tests")
@click.option("--with-fema", is_flag=True, default=False)
@click.option("--with-meck-sales", is_flag=True, default=False)
@click.option("--with-tiles", is_flag=True, default=False)
@click.option("--skip-loaded", is_flag=True, default=False, help="Skip counties already populated in core.parcels_37")
def ingest_nc_cmd(
    counties: str,
    max_records: int | None,
    with_fema: bool,
    with_meck_sales: bool,
    with_tiles: bool,
    skip_loaded: bool,
) -> None:
    """Resumable end-to-end NC ingestion (NC OneMap parcels + zoning sync + FEMA + sales + PMTiles)."""
    settings = load_settings()
    if counties == "all":
        rest = [c for c in NC_COUNTY_FIPS if c not in NC_PRIORITY_COUNTIES]
        target = NC_PRIORITY_COUNTIES + rest
    elif counties == "priority":
        target = list(NC_PRIORITY_COUNTIES)
    else:
        target = [c.strip().zfill(3) for c in counties.split(",") if c.strip()]

    build_id = f"v={datetime.now(timezone.utc).strftime('%Y-%m-%d')}-37"
    db = Database.from_settings(settings, role="etl")
    try:
        already: set[str] = set()
        if skip_loaded:
            with db.connection() as conn:
                rows = conn.execute(
                    "SELECT county_fips, count(*) AS cnt FROM core.parcels WHERE state_fips='37' GROUP BY county_fips HAVING count(*) > 500"
                ).fetchall()
                already = {r["county_fips"] for r in rows}

        for co in target:
            if co in already:
                click.echo(f"[skip] county 37-{co} already loaded", err=True)
                continue
            res = ingest_nconemap_county(
                db,
                county_fips=co,
                data_dir=settings.data_dir,
                user_agent=settings.user_agent,
                build_id=build_id,
                max_records=max_records,
            )
            print(json.dumps(res), flush=True)
            if with_fema:
                try:
                    fres = ingest_fema_county_and_join(
                        db,
                        county_fips=co,
                        data_dir=settings.data_dir,
                        user_agent=settings.user_agent,
                        max_records=max_records,
                    )
                    print(json.dumps({"county_fips": co, **fres}), flush=True)
                except Exception as exc:
                    print(json.dumps({"county_fips": co, "fema_status": "error", "error": str(exc)[:200]}), flush=True)

        z_upd = sync_zoning_onto_parcels(db, state_fips="37")
        print(json.dumps({"zoning_parcels_synced": z_upd}), flush=True)

        if with_meck_sales:
            sres = ingest_mecklenburg_sales(
                db,
                data_dir=settings.data_dir,
                user_agent=settings.user_agent,
                max_records=max_records,
            )
            print(json.dumps({"mecklenburg_sales": sres}), flush=True)

        if with_tiles:
            out = build_state_pmtiles(
                db,
                state_fips="37",
                tiles_dir=settings.tiles_dir,
                work_dir=settings.data_dir / "tile_work",
            )
            print(json.dumps({"pmtiles": str(out)}), flush=True)
    finally:
        db.close()


@main.command("ingest-permits-nc")
@click.option("--max-records", type=int, default=None, help="Optional per-source cap for canary runs")
def ingest_permits_nc_cmd(max_records: int | None) -> None:
    """Pull verified NC building permit feeds, run PostGIS matcher, and update parcel permit rollups."""
    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = ingest_nc_permits(
            db,
            data_dir=settings.data_dir,
            user_agent=settings.user_agent,
            max_records_per_source=max_records,
        )
        print(json.dumps(res, indent=2), flush=True)
    finally:
        db.close()


@main.command("ingest-meck-sales")
@click.option("--since-year", default=2022, type=int)
@click.option("--max-records", type=int, default=None)
def ingest_meck_sales_cmd(since_year: int, max_records: int | None) -> None:
    """Pull Mecklenburg TaxParcelSales into multi-parcel-safe core.parcel_transfers."""
    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = ingest_mecklenburg_sales(
            db,
            data_dir=settings.data_dir,
            user_agent=settings.user_agent,
            since_year=since_year,
            max_records=max_records,
        )
        print(json.dumps(res, indent=2), flush=True)
    finally:
        db.close()


@main.command("ingest-state")
@click.option("--state", "state_fips", required=True, help="2-digit state FIPS: 13 (GA), 45 (SC), 47 (TN), 51 (VA)")
@click.option("--with-permits", is_flag=True, default=False)
@click.option("--with-tiles", is_flag=True, default=False)
@click.option("--skip-loaded", is_flag=True, default=True)
@click.option("--max-records", type=int, default=None)
def ingest_state_cmd(
    state_fips: str,
    with_permits: bool,
    with_tiles: bool,
    skip_loaded: bool,
    max_records: int | None,
) -> None:
    """Ingest all enabled county parcel (+ optional permit & PMTiles) sources for GA, SC, TN, or VA."""
    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = ingest_state_parcels(
            db,
            state_fips=state_fips,
            data_dir=settings.data_dir,
            user_agent=settings.user_agent,
            skip_loaded=skip_loaded,
            max_records_per_source=max_records,
        )
        print(json.dumps({"parcels_summary": res}), flush=True)
        if with_permits:
            pres = ingest_state_permits(
                db,
                state_fips=state_fips,
                data_dir=settings.data_dir,
                user_agent=settings.user_agent,
                max_records_per_source=max_records,
            )
            print(json.dumps({"permits_summary": pres}), flush=True)
        if with_tiles:
            out = build_state_pmtiles(
                db,
                state_fips=state_fips,
                tiles_dir=settings.tiles_dir,
                work_dir=settings.data_dir / "tile_work",
            )
            print(json.dumps({"state_fips": state_fips, "pmtiles": str(out)}), flush=True)
    finally:
        db.close()


@main.command("ingest-zoning-charlotte")
def ingest_zoning_charlotte_cmd() -> None:
    """Pull live Charlotte UDO + Mecklenburg towns zoning polygons, spatially join onto 37-119 parcels, and sync all NC zoning."""
    from pzil.collect.zoning import ingest_mecklenburg_charlotte_zoning

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = ingest_mecklenburg_charlotte_zoning(
            db,
            data_dir=settings.data_dir,
            user_agent=settings.user_agent,
        )
        synced = sync_zoning_onto_parcels(db, state_fips="37")
        res["nc_parcels_synced_total"] = synced
        print(json.dumps(res, indent=2), flush=True)
    finally:
        db.close()


@main.command("ingest-codes-nc")
def ingest_codes_nc_cmd() -> None:
    """Download and index official NC OSFM building code PDFs + ncleg.gov G.S. 143/160D + NC UDOs."""
    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = ingest_nc_building_codes(db, data_dir=settings.data_dir, user_agent=settings.user_agent)
        print(json.dumps(res, indent=2), flush=True)
    finally:
        db.close()


@main.command("ingest-nc-sales")
@click.option("--counties", default="buncombe,wake,durham", help="Comma-separated: buncombe,wake,durham,mecklenburg")
@click.option("--since-year", default=2018, type=int)
@click.option("--max-records", default=None, type=int)
def ingest_nc_sales_cmd(counties: str, since_year: int, max_records: int | None) -> None:
    """Ingest official multi-parcel-safe NC county sales records (Wake, Buncombe, Durham, Mecklenburg)."""
    from pzil.collect.nc_sales import ingest_buncombe_sales, ingest_durham_sales, ingest_wake_sales

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    wanted = [c.strip().lower() for c in counties.split(",") if c.strip()]
    results: dict[str, Any] = {}
    try:
        for co in wanted:
            try:
                if co in ("buncombe", "021"):
                    res = ingest_buncombe_sales(db, data_dir=settings.data_dir, user_agent=settings.user_agent, since_year=since_year, max_records=max_records)
                elif co in ("wake", "183"):
                    res = ingest_wake_sales(db, data_dir=settings.data_dir, user_agent=settings.user_agent, since_year=since_year, max_records=max_records)
                elif co in ("durham", "063"):
                    res = ingest_durham_sales(db, data_dir=settings.data_dir, user_agent=settings.user_agent, since_year=since_year, max_records=max_records)
                elif co in ("mecklenburg", "119"):
                    res = ingest_mecklenburg_sales(db, data_dir=settings.data_dir, user_agent=settings.user_agent, since_year=since_year, max_records=max_records)
                else:
                    res = {"error": f"Unknown NC sales county: {co}"}
                results[co] = res
                print(json.dumps({co: res}), flush=True)
            except Exception as exc:
                results[co] = {"error": str(exc)[:300]}
                print(json.dumps({co: results[co]}), flush=True)
    finally:
        db.close()


@main.command("ingest-listings")
@click.option("--provider", type=click.Choice(["rentcast", "reso", "apify"]), required=True)
@click.option("--state", "state_fips", default="37", help="State FIPS (default 37=NC)")
@click.option("--cities", default=None, help="Optional comma-separated city list for RentCast")
@click.option("--listing-type", default="for_sale", type=click.Choice(["for_sale", "for_lease"]))
@click.option("--dataset-id", default=None, help="Apify dataset ID (for --provider apify)")
@click.option("--asset-class", default="commercial", help="Default asset class for Apify dataset")
@click.option("--source-name", default=None, help="Custom source tag (e.g. apify_crexi, apify_loopnet, reso_canopy)")
def ingest_listings_cmd(
    provider: str,
    state_fips: str,
    cities: str | None,
    listing_type: str,
    dataset_id: str | None,
    asset_class: str,
    source_name: str | None,
) -> None:
    """Ingest active residential & commercial listings into market.listings and match onto parcels."""
    from pzil.collect.listings import ingest_apify_dataset, ingest_rentcast_listings, ingest_reso_listings

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        if provider == "rentcast":
            city_list = [c.strip() for c in cities.split(",") if c.strip()] if cities else None
            res = ingest_rentcast_listings(
                db,
                api_key=settings.rentcast_api_key,
                state_fips=state_fips,
                cities=city_list,
                listing_type=listing_type,
            )
        elif provider == "reso":
            res = ingest_reso_listings(
                db,
                base_url=settings.reso_api_url,
                token=settings.reso_api_token,
                state_fips=state_fips,
                source_name=source_name or "reso_mls",
            )
        else:
            if not dataset_id:
                raise click.UsageError("--dataset-id is required for --provider apify")
            res = ingest_apify_dataset(
                db,
                api_token=settings.apify_api_token,
                dataset_id=dataset_id,
                source_name=source_name or "apify_crexi",
                default_asset_class=asset_class,
                default_state_fips=state_fips,
            )
        print(json.dumps(res, indent=2), flush=True)
    finally:
        db.close()


@main.command("import-listings")
@click.argument("file_path", type=click.Path(exists=True, path_type=Path))
@click.option("--source-name", default="csv_import")
@click.option("--asset-class", default="commercial", help="Default asset class if not in file (commercial|residential|industrial|retail|office|land|multifamily)")
@click.option("--state", "state_fips", default="37")
def import_listings_cmd(file_path: Path, source_name: str, asset_class: str, state_fips: str) -> None:
    """Import residential or commercial listings from a CSV/JSON/JSONL export (MLS, Crexi, LoopNet, CoStar)."""
    from pzil.collect.listings import import_listings_file

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = import_listings_file(
            db,
            file_path,
            source_name=source_name,
            default_asset_class=asset_class,
            default_state_fips=state_fips,
        )
        print(json.dumps(res, indent=2), flush=True)
    finally:
        db.close()


@main.command("analyze-improvements")
@click.argument("canonical_id")
@click.option("--proposed", default=None, help="Optional filter: adu, addition, teardown, duplex, deck, commercial, flood")
def analyze_improvements_cmd(canonical_id: str, proposed: str | None) -> None:
    """Run the Zoning x NC Building Codes property improvement advisor on a parcel."""
    from pzil.analysis.improvements import analyze_parcel_improvements

    settings = load_settings()
    db = Database.from_settings(settings, role="app")
    try:
        res = analyze_parcel_improvements(db, canonical_id, proposed_improvement=proposed)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("enrich-nc-wave1")
@click.option("--state", "state_fips", default="37", help="State FIPS (default 37=NC)")
@click.option(
    "--stages",
    default=None,
    help="Optional comma-separated stages: tiger_tracts,fema_nri,oz_qct,openfema,crime_chr,hud_fmr,usgs_seismic,nps_historic,dot_aadt,parcel_rollups",
)
@click.option("--county", "county_fips", default=None, help="Optional 3-digit county FIPS filter for parcel_rollups")
@click.option("--fmr-dir", default="/data/seeds/hud_fmr", type=click.Path(path_type=Path))
def enrich_nc_wave1_cmd(state_fips: str, stages: str | None, county_fips: str | None, fmr_dir: Path) -> None:
    """Run NC-first Wave 1 live $0 enrichment pipeline (Propzilla 583-field parity)."""
    from pzil.collect.nc_enrichment_wave1 import run_wave1_pipeline

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    stage_list = [s.strip() for s in stages.split(",") if s.strip()] if stages else None
    try:
        res = run_wave1_pipeline(
            db,
            state_fips=state_fips,
            stages=stage_list,
            county_fips=county_fips,
            fmr_dir=fmr_dir,
            user_agent=settings.user_agent,
        )
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("enrich-nc-wave2")
@click.option("--state", "state_fips", default="37", help="State FIPS (default 37=NC)")
@click.option(
    "--stages",
    default=None,
    help="Optional comma-separated stages: census_pep,census_bps,bls_qcew,irs_soi,census_econ_acs,fhfa_hpi,epa_aqi_walk_superfund,fdic_faa,openfema_nfip,zillow_research,local_distress,local_data_centers,local_cmbs,parcel_wave2_spatial",
)
@click.option("--county", "county_fips", default=None, help="Optional 3-digit county FIPS filter for parcel_wave2_spatial")
@click.option("--seeds-dir", default="/data/seeds/wave2", type=click.Path(path_type=Path))
def enrich_nc_wave2_cmd(state_fips: str, stages: str | None, county_fips: str | None, seeds_dir: Path) -> None:
    """Run NC-first Wave 2 live $0 enrichment pipeline (Macro, Econ, Debt, Climate, Zillow, CMBS)."""
    from pzil.collect.nc_enrichment_wave2 import run_wave2_pipeline

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    stage_list = [s.strip() for s in stages.split(",") if s.strip()] if stages else None
    try:
        res = run_wave2_pipeline(
            db,
            state_fips=state_fips,
            stages=stage_list,
            county_fips=county_fips,
            seeds_dir=seeds_dir,
            census_api_key=settings.census_api_key,
            user_agent=settings.user_agent,
        )
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("enrich-nc-wave3")
@click.option("--state", "state_fips", default="37", help="State FIPS (default 37=NC)")
@click.option(
    "--stages",
    default=None,
    help="Optional comma-separated stages: cdc_svi,cdc_places,cms_healthcare,nfip_bulk,nc_amenities,tiger_districts,contractors,owner_portfolios,parcel_wave3_scoring",
)
@click.option("--county", "county_fips", default=None, help="Optional 3-digit county FIPS filter for parcel_wave3_scoring")
def enrich_nc_wave3_cmd(state_fips: str, stages: str | None, county_fips: str | None) -> None:
    """Run NC-first Wave 3 live $0 enrichment (CDC SVI/PLACES, CMS, NFIP Bulk, Amenities, Districts, Contractors, Portfolios, AVM & Deal Score)."""
    from pzil.collect.nc_enrichment_wave3 import run_wave3_pipeline

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    stage_list = [s.strip() for s in stages.split(",") if s.strip()] if stages else None
    try:
        res = run_wave3_pipeline(
            db,
            state_fips=state_fips,
            stages=stage_list,
            county_fips=county_fips,
            user_agent=settings.user_agent,
        )
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("enrich-nc-occupants")
@click.option("--state", "state_fips", default="37", help="State FIPS (default 37=NC)")
@click.option(
    "--stages",
    default=None,
    help="Optional comma-separated stages: overture_places,osm_carwashes,match_occupants,planned_projects,carwash_lifecycle,resolve_current_use",
)
def enrich_nc_occupants_cmd(state_fips: str, stages: str | None) -> None:
    """Pull Overture Places tenants, OSM car washes, planned projects, car wash lifecycle & resolved current use."""
    from pzil.collect.nc_occupants_projects import run_occupants_projects_pipeline

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    stage_list = [s.strip() for s in stages.split(",") if s.strip()] if stages else None
    try:
        res = run_occupants_projects_pipeline(
            db,
            state_fips=state_fips,
            stages=stage_list,
            user_agent=settings.user_agent,
        )
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("match-permits-deeds")
@click.option("--state", "state_fips", default="37", help="State FIPS (default 37=NC)")
def match_permits_deeds_cmd(state_fips: str) -> None:
    """Run 4-lane permit matcher + normalized-PIN deed matcher and refresh parcel rollups."""
    from pzil.collect.permits_deeds import refresh_parcel_permit_rollups
    from pzil.etl.matcher import run_deed_parcel_matcher, run_postgis_permit_matcher

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        perm = run_postgis_permit_matcher(db, state_fips=state_fips)
        perm_roll = refresh_parcel_permit_rollups(db, state_fips=state_fips)
        deed = run_deed_parcel_matcher(db, state_fips=state_fips)
        print(json.dumps({"permits": perm, "permit_rollups_updated": perm_roll, "deeds": deed}, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("backfill-nc-deeds")
@click.option("--counties", default="durham,buncombe,mecklenburg,nconemap", help="Comma-separated: durham,buncombe,mecklenburg,nconemap")
@click.option("--since-year", default=1900, type=int, help="Earliest deed year for multi-year county feeds (default 1900 = full history)")
def backfill_nc_deeds_cmd(counties: str, since_year: int) -> None:
    """Backfill full NC deed ownership history + reconcile parcel matches across all 100 NC counties."""
    from pzil.collect.nc_sales import (
        backfill_nconemap_baseline_deeds,
        ingest_buncombe_sales,
        ingest_durham_sales,
        ingest_mecklenburg_full_sales,
    )
    from pzil.etl.matcher import run_deed_parcel_matcher

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    wanted = {c.strip().lower() for c in counties.split(",") if c.strip()}
    out: dict[str, Any] = {}
    try:
        if "durham" in wanted:
            out["durham"] = ingest_durham_sales(db, data_dir=settings.data_dir, user_agent=settings.user_agent, since_year=since_year)
            print(json.dumps({"durham": out["durham"]}, default=str), flush=True)
        if "buncombe" in wanted:
            out["buncombe"] = ingest_buncombe_sales(db, data_dir=settings.data_dir, user_agent=settings.user_agent, since_year=since_year)
            print(json.dumps({"buncombe": out["buncombe"]}, default=str), flush=True)
        if "mecklenburg" in wanted:
            out["mecklenburg"] = ingest_mecklenburg_full_sales(db, data_dir=settings.data_dir, user_agent=settings.user_agent, since_year=since_year)
            print(json.dumps({"mecklenburg": out["mecklenburg"]}, default=str), flush=True)
        if "nconemap" in wanted:
            out["nconemap_baseline"] = backfill_nconemap_baseline_deeds(db, state_fips="37")
            print(json.dumps({"nconemap_baseline": out["nconemap_baseline"]}, default=str), flush=True)
        out["reconcile"] = run_deed_parcel_matcher(db, state_fips="37")
        print(json.dumps(out, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("ai-radar")
@click.option("--mandate", default=None, help="Optional mandate code (default: all enabled mandates, e.g. nc_carwash_ops)")
@click.option("--max-new", default=None, type=int, help="Override max new explorations to promote")
def ai_radar_cmd(mandate: str | None, max_new: int | None) -> None:
    """Run Tier-1 deterministic NC Property Radar ($0 SQL) and promote top targets into Dual-Graph explorations."""
    from pzil.ai.radar import run_tier1_radar

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = run_tier1_radar(db, mandate_code=mandate, max_new_explorations=max_new)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("ai-cycle")
@click.option("--max-explorations", default=5, type=int, help="Max open parcel explorations to evaluate this cycle")
@click.option("--run-radar/--no-radar", default=True, help="Run Tier-1 SQL Radar before Tier-2 Multi-Desk AI")
@click.option("--push-telegram/--no-telegram", default=True, help="Push new pending deal cards to Telegram if configured")
def ai_cycle_cmd(max_explorations: int, run_radar: bool, push_telegram: bool) -> None:
    """Run full Dual-Graph Autonomous Cycle: Invalidation Sweep -> Tier-1 Radar -> 7 Desks -> Consensus -> Deal Structurer -> Calibration."""
    from pzil.ai.engine import PzilDualGraphEngine
    from pzil.ai.learning import run_learning_cycle
    from pzil.ai.radar import run_tier1_radar
    from pzil.ai.telegram_alerts import PzilTelegramBridge

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    out: dict[str, Any] = {}
    try:
        out["learning_pre"] = run_learning_cycle(db)
        if run_radar:
            out["radar"] = run_tier1_radar(db, max_new_explorations=max_explorations)
        engine = PzilDualGraphEngine(settings, db)
        out["cycle"] = engine.run_cycle(max_explorations=max_explorations)
        out["calibration"] = run_learning_cycle(db)["calibration"]
        if push_telegram and settings.telegram_bot_token and settings.telegram_chat_id:
            try:
                tg = PzilTelegramBridge(settings, db)
                out["telegram_pushed"] = tg.push_pending_deals()
            except Exception as exc:  # noqa: BLE001
                out["telegram_error"] = str(exc)[:200]
        print(json.dumps(out, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("ai-learn")
def ai_learn_cmd() -> None:
    """Run Phase 4 event invalidation sweep, deal outcome tracking, and specialist desk weight calibration."""
    from pzil.ai.learning import run_learning_cycle

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = run_learning_cycle(db)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("ai-review-parcel")
@click.argument("canonical_id")
@click.option("--mandate", default="nc_carwash_ops")
def ai_review_parcel_cmd(canonical_id: str, mandate: str) -> None:
    """Run an on-demand 7-desk + Bear Critic + Deal Structurer deep dive on any NC parcel."""
    from pzil.ai.engine import PzilDualGraphEngine

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = PzilDualGraphEngine(settings, db).run_manual_parcel_review(canonical_id, mandate_code=mandate)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("ai-telegram-bot")
def ai_telegram_bot_cmd() -> None:
    """Run interactive pzil Telegram Approval & Alert bridge (uses dedicated PZIL_TELEGRAM_BOT_TOKEN)."""
    from pzil.ai.telegram_alerts import PzilTelegramBridge

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        PzilTelegramBridge(settings, db).run_forever()
    finally:
        db.close()


@main.command("ingest-sba-loans")
@click.option("--state", default="NC")
@click.option("--state-fips", default="37")
@click.option("--include-historical-7a/--recent-only", default=True)
def ingest_sba_loans_cmd(state: str, state_fips: str, include_historical_7a: bool) -> None:
    """Ingest free SBA 504 & 7(a) FOIA loans for NC and match to entities/parcels ($0)."""
    from pzil.collect.sba_loans import ingest_nc_sba_loans

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = ingest_nc_sba_loans(
            db, state_abbr=state, state_fips=state_fips, include_historical_7a=include_historical_7a
        )
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("ingest-sec-form-d")
@click.option("--state", default="NC")
@click.option("--state-fips", default="37")
@click.option("--quarters", default=20, type=int, help="Number of recent quarterly ZIPs (default 20 = 5 yrs)")
def ingest_sec_form_d_cmd(state: str, state_fips: str, quarters: int) -> None:
    """Ingest free SEC EDGAR Form D NC real estate syndications & sponsor names ($0)."""
    from pzil.collect.sec_form_d import ingest_nc_sec_form_d

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = ingest_nc_sec_form_d(db, state_abbr=state, state_fips=state_fips, quarters=quarters)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("build-owner-graph")
@click.option("--state-fips", default="37")
def build_owner_graph_cmd(state_fips: str) -> None:
    """Rebuild the evidence-backed NC Owner Identity & Knowledge Graph + reversible clusters."""
    from pzil.identity_graph.owner_graph import rebuild_owner_knowledge_graph

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = rebuild_owner_knowledge_graph(db, state_fips=state_fips)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("ingest-nc-tax-delinquency")
def ingest_nc_tax_delinquency_cmd() -> None:
    """Ingest free NC County Tax Delinquency & Foreclosures (Wake, Mecklenburg, Chatham — $0)."""
    from pzil.collect.nc_tax_delinquency import ingest_nc_tax_delinquency

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = ingest_nc_tax_delinquency(db)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("ingest-nc-licenses")
def ingest_nc_licenses_cmd() -> None:
    """Ingest free NC DEQ Stormwater, Active UST & Air Quality commercial facility registries ($0)."""
    from pzil.collect.nc_state_licenses import ingest_nc_state_licenses

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = ingest_nc_state_licenses(db)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("ingest-nc-violations")
def ingest_nc_violations_cmd() -> None:
    """Ingest free NC Metro Code Violations & Orders to Demolish (Charlotte, Durham, Greensboro — $0)."""
    from pzil.collect.nc_gap_fills import ingest_nc_code_violations

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = ingest_nc_code_violations(db)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("ingest-nc-permits-exp")
def ingest_nc_permits_exp_cmd() -> None:
    """Ingest free 2021-2026 NC building permits (Forsyth/Winston-Salem, Greensboro/Guilford) & scan car washes ($0)."""
    from pzil.collect.nc_gap_fills import ingest_nc_permits_expansion

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = ingest_nc_permits_expansion(db)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("ingest-nc-zoning-exp")
def ingest_nc_zoning_exp_cmd() -> None:
    """Ingest 13 verified NC county/city zoning polygon layers & spatially assign parcel zoning ($0)."""
    from pzil.collect.nc_gap_fills import ingest_nc_zoning_expansion

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = ingest_nc_zoning_expansion(db)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("classify-carwash-formats")
@click.option("--state-fips", default="37")
def classify_carwash_formats_cmd(state_fips: str) -> None:
    """Deterministically classify car washes into Tunnel, Touch-Free IBA, Self-Serve, Gas Station, Hand, and Mobile Detail."""
    from pzil.analysis.carwash_formats import classify_nc_carwash_formats

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = classify_nc_carwash_formats(db, state_fips=state_fips)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("classify-carwash-aerial")
@click.option("--state-fips", default="37")
@click.option("--limit", default=500, type=int)
@click.option("--workers", default=8, type=int)
@click.option("--model", default="openai/gpt-4o-mini")
def classify_carwash_aerial_cmd(state_fips: str, limit: int, workers: int, model: str) -> None:
    """Classify remaining 'unknown' car washes using keyless ESRI World Imagery + Vision."""
    from pzil.analysis.carwash_formats import classify_unknown_carwashes_aerial

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = classify_unknown_carwashes_aerial(
            db, settings, state_fips=state_fips, limit=limit, workers=workers, model=model
        )
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("classify-carwash-vintage")
@click.option("--state-fips", default="37")
def classify_carwash_vintage_cmd(state_fips: str) -> None:
    """Stage A: Triangulate car wash opening dates from permits, assessor year_built, operator deeds & SBA loans."""
    from pzil.analysis.carwash_vintage import estimate_nc_carwash_openings

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = estimate_nc_carwash_openings(db, state_fips=state_fips)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("classify-carwash-wayback")
@click.option("--state-fips", default="37")
@click.option("--limit", default=900, type=int)
@click.option("--workers", default=10, type=int)
@click.option("--model", default="openai/gpt-4o")
@click.option("--recheck-existing", is_flag=True, default=False)
def classify_carwash_wayback_cmd(
    state_fips: str, limit: int, workers: int, model: str, recheck_existing: bool
) -> None:
    """Stage B: Backfill missing car wash opening dates via calibrated z=18 pairwise ESRI Wayback binary search."""
    from pzil.analysis.carwash_vintage import backfill_carwash_openings_wayback

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = backfill_carwash_openings_wayback(
            db,
            settings,
            state_fips=state_fips,
            limit=limit,
            workers=workers,
            model=model,
            recheck_existing=recheck_existing,
        )
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("ingest-fdic-branches")
@click.option("--state-fips", default="37")
def ingest_fdic_branches_cmd(state_fips: str) -> None:
    """Ingest official free FDIC Summary of Deposits branch locations, deposits & county/state bank market shares ($0)."""
    from pzil.collect.fdic_branches import ingest_fdic_branches

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = ingest_fdic_branches(db, state_fips=state_fips)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("build-self-storage-nc")
@click.option("--state-fips", default="37")
def build_self_storage_nc_cmd(state_fips: str) -> None:
    """Build NC Self-Storage Asset Registry (active/dark/planned, format & estimated NRSF)."""
    from pzil.collect.self_storage import build_nc_self_storage_registry

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = build_nc_self_storage_registry(db, state_fips=state_fips)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("sync-public-sector-intel")
@click.option("--bfcap-dsn", envvar="BFCAP_READONLY_DSN", required=True)
def sync_public_sector_intel_cmd(bfcap_dsn: str) -> None:
    """Optional read-only bridge to sync public REIT/operator SEC 10-K/10-Q & transcript intel from an external warehouse."""
    from pzil.collect.public_sector_bridge import sync_public_sector_intel_from_bfcap

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = sync_public_sector_intel_from_bfcap(db, bfcap_dsn=bfcap_dsn)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("ingest-wave3-incentives")
def ingest_wave3_incentives_cmd() -> None:
    """Ingest official free HUD 2025 DDA (30% boost), HUD LIHTC (2,682 NC), NCDOT 2026-2035 STIP & NC Commerce Tiers ($0)."""
    from pzil.collect.section8_incentives import ingest_wave3_incentives_and_stip

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = ingest_wave3_incentives_and_stip(db)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("screen-strategy")
@click.option("--strategy", required=True)
@click.option("--state-fips", default="37")
@click.option("--county-fips", default=None)
@click.option("--limit", default=15, type=int)
def screen_strategy_cmd(strategy: str, state_fips: str, county_fips: str | None, limit: int) -> None:
    """Screen NC opportunities under one of the 6 investment strategies."""
    from pzil.analysis.strategies import screen_by_strategy

    settings = load_settings()
    db = Database.from_settings(settings, role="app")
    try:
        res = screen_by_strategy(db, strategy_code=strategy, state_fips=state_fips, county_fips=county_fips, limit=limit)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("build-corporate-buyers")
@click.option("--state-fips", default="37")
def build_corporate_buyers_cmd(state_fips: str) -> None:
    """Map institutional/PE/builder/retail/storage/car-wash shell LLCs to parent companies & compute 12m acquisition velocity."""
    from pzil.identity_graph.corporate_buyers import build_corporate_buyer_tracker

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = build_corporate_buyer_tracker(db, state_fips=state_fips)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("carwash-market-dynamics")
@click.option("--state-fips", default="37")
@click.option("--county-fips", default=None)
@click.option("--canonical-id", default=None)
@click.option("--radius-miles", default=5.0, type=float)
def carwash_market_dynamics_cmd(
    state_fips: str, county_fips: str | None, canonical_id: str | None, radius_miles: float
) -> None:
    """Compute local car wash brand market share, HHI, entry waves & people-per-tunnel saturation."""
    from pzil.analysis.carwash_vintage import analyze_carwash_market_dynamics

    settings = load_settings()
    db = Database.from_settings(settings, role="app")
    try:
        res = analyze_carwash_market_dynamics(
            db,
            state_fips=state_fips,
            canonical_id=canonical_id,
            county_fips=county_fips,
            radius_miles=radius_miles,
        )
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("owner-pilot-report")
@click.option("--state-fips", default="37")
def owner_pilot_report_cmd(state_fips: str) -> None:
    """Compute the 5 Go/No-Go Pilot metrics across all NC Car Washes."""
    from pzil.identity_graph.owner_graph import compute_carwash_pilot_metrics

    settings = load_settings()
    db = Database.from_settings(settings, role="app")
    try:
        res = compute_carwash_pilot_metrics(db, state_fips=state_fips)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("build-growth-forecast")
def build_growth_forecast_cmd() -> None:
    """Ingest 6 official NC future-development feeds & build the 2-3 Year Predictive Growth & Wealth-Shift Forecast ($0)."""
    from pzil.collect.growth_forecast import run_wave5_growth_forecast

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = run_wave5_growth_forecast(db)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("ingest-wave4-signals")
def ingest_wave4_signals_cmd() -> None:
    """Ingest Wave 4 NC Opportunity Signals (WARN Closings, DEQ UST/DSCA/Hazmat, HIFLD Substations, Public Schools) & compute parcel flags ($0)."""
    from pzil.collect.wave4_signals import run_wave4_all

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = run_wave4_all(db)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("build-brand-expansion")
def build_brand_expansion_cmd() -> None:
    """Run the 65-brand NC QSR, Grocery/Fuel, Big-Box & Hotel Expansion & White-Space Engine ($0)."""
    from pzil.analysis.brand_expansion import run_nc_brand_expansion_engine

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = run_nc_brand_expansion_engine(db)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("build-billboards-towers")
def build_billboards_towers_cmd() -> None:
    """Ingest NC NCDOT billboards, FCC ASR cell towers, billboard ordinances & grade all active NC listings ($0)."""
    from pzil.analysis.listing_quality import grade_nc_active_listings
    from pzil.collect.billboards_towers import run_billboards_and_towers_pipeline

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        infra = run_billboards_and_towers_pipeline(db)
        grades = grade_nc_active_listings(db, state_fips="37")
        print(json.dumps({"infrastructure": infra, "listing_quality": grades}, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("build-use-components")
@click.option("--state-fips", default="37", help="2-digit state FIPS (default 37=NC)")
def build_use_components_cmd(state_fips: str) -> None:
    """Populate Schema 30 multi-use parcel components, parcel lineage & mixed_use rollups."""
    from pzil.analysis.use_components import build_nc_use_components

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = build_nc_use_components(db, state_fips=state_fips)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("classify-nc-land-use")
@click.option("--state-fips", default="37", help="2-digit state FIPS (default 37=NC)")
def classify_nc_land_use_cmd(state_fips: str) -> None:
    """Classify unified 9-category land use and high-signal on-map labels across all NC parcels."""
    from pzil.analysis.land_use_labels import classify_nc_land_use_and_labels

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = classify_nc_land_use_and_labels(db, state_fips=state_fips)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("classify-gov-parcels")
@click.option("--state-fips", default="37", help="2-digit state FIPS (default 37=NC)")
def classify_gov_parcels_cmd(state_fips: str) -> None:
    """Classify all government-owned parcels (Federal, State, County, Municipal, Schools, Special Districts, Tribal)."""
    from pzil.analysis.gov_ownership import classify_nc_gov_parcels

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = classify_nc_gov_parcels(db, state_fips=state_fips)
        print(json.dumps(res, indent=2, default=str), flush=True)
    finally:
        db.close()


@main.command("backfill-nc-addresses")
@click.option("--county-fips", default=None, help="Optional single 3-digit NC county FIPS")
@click.option("--skip-load/--reload-staging", default=True, help="Reuse loaded staging tables if already populated")
@click.option("--cleanup/--keep-staging", default=True, help="Drop staging tables & temp ZIPs after full NC backfill")
def backfill_nc_addresses_cmd(county_fips: str | None, skip_load: bool, cleanup: bool) -> None:
    """Backfill 100% of NC parcel situs addresses, cities & ZIPs via official NC NG911 AddressNC + Road Centerlines ($0)."""
    from pzil.collect.nc_addresses import (
        backfill_nc_parcel_addresses,
        cleanup_ng911_staging,
        load_ng911_staging_tables,
    )

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        out: dict[str, Any] = {}
        out["staging"] = load_ng911_staging_tables(settings, db, skip_load_if_exists=skip_load)
        print(json.dumps({"staging": out["staging"]}), flush=True)
        out["backfill"] = backfill_nc_parcel_addresses(db, county_fips=county_fips)
        print(json.dumps({"backfill": out["backfill"]}), flush=True)
        if cleanup and county_fips is None:
            out["cleanup"] = cleanup_ng911_staging(db, remove_zips=True)
            print(json.dumps({"cleanup": out["cleanup"]}), flush=True)
    finally:
        db.close()


@main.command("sync-broadband")
def sync_broadband_cmd() -> None:
    """Ingest statewide NC FCC BDC v8 H3 broadband coverage, ISP providers & speeds, and NC DIT fiber grant areas."""
    from pzil.collect.nc_broadband import ingest_nc_broadband

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = ingest_nc_broadband(db)
        print(json.dumps(res, default=str, indent=2), flush=True)
    finally:
        db.close()


@main.command("sync-building-conditions")
@click.option("--skip-cama", is_flag=True, default=False, help="Skip full 443k Mecklenburg CAMA building download")
def sync_building_conditions_cmd(skip_cama: bool) -> None:
    """Ingest Charlotte/Mecklenburg Local HDO, Accela new-build/demo blueprints, Community Floodplain & CAMA building conditions."""
    from pzil.collect.building_conditions_hdo import (
        ingest_local_historic_districts,
        ingest_mecklenburg_accela_blueprints,
        ingest_mecklenburg_cama_buildings,
        ingest_mecklenburg_community_floodplain,
    )

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        out: dict[str, Any] = {}
        out["local_historic"] = ingest_local_historic_districts(db)
        print(json.dumps({"local_historic": out["local_historic"]}, default=str), flush=True)
        out["accela_blueprints"] = ingest_mecklenburg_accela_blueprints(db)
        print(json.dumps({"accela_blueprints": out["accela_blueprints"]}, default=str), flush=True)
        out["community_floodplain"] = ingest_mecklenburg_community_floodplain(db)
        print(json.dumps({"community_floodplain": out["community_floodplain"]}, default=str), flush=True)
        if not skip_cama:
            out["cama_buildings"] = ingest_mecklenburg_cama_buildings(db)
            print(json.dumps({"cama_buildings": out["cama_buildings"]}, default=str), flush=True)
    finally:
        db.close()


@main.command("ingest-nc-power-grid")
def ingest_nc_power_grid_cmd() -> None:
    """Ingest Schema 36 NC Power, Grid & Electrification Intelligence (Utilities + EIA-861, HV Tx, EIA-860M, EV DCFC, NatGas)."""
    from pzil.collect.nc_power_grid import run_nc_power_grid_pipeline

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = run_nc_power_grid_pipeline(db)
        print(json.dumps(res, default=str, indent=2), flush=True)
    finally:
        db.close()


@main.command("ingest-nc-public-assistance")
def ingest_nc_public_assistance_cmd() -> None:
    """Ingest Schema 37 NC Public Assistance, Subsidized Housing, SNAP Retailers, Shelters/Clinics/Jails & IRS Non-Profit Land."""
    from pzil.collect.nc_public_assistance import run_nc_public_assistance_pipeline

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = run_nc_public_assistance_pipeline(db, census_api_key=settings.census_api_key)
        print(json.dumps(res, default=str, indent=2), flush=True)
    finally:
        db.close()


@main.command("ingest-nc-alt-microlocation")
def ingest_nc_alt_microlocation_cmd() -> None:
    """Ingest Schema 38 NC Alternative Micro-Location Alpha (Fire/Hospitals, CATS Transit, EPA TRI, Charlotte 311)."""
    from pzil.collect.nc_alt_microlocation import run_nc_alt_microlocation_pipeline

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = run_nc_alt_microlocation_pipeline(db)
        print(json.dumps(res, default=str, indent=2), flush=True)
    finally:
        db.close()


@main.command("build-retail-quality-index")
def build_retail_quality_index_cmd() -> None:
    """Build Schema 39 NC Retail Tenant Quality Index & Commercial NNN Rent Correlation."""
    from pzil.analysis.retail_quality import build_nc_retail_quality_index

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = build_nc_retail_quality_index(db)
        print(json.dumps(res, default=str, indent=2), flush=True)
    finally:
        db.close()


@main.command("sync-rentals")
@click.option("--max-depth", default=2, type=int, help="Quad-tree split depth for dense rental boxes (default 2)")
def sync_rentals_cmd(max_depth: int) -> None:
    """Sweep live NC rental listings (SFR, Townhome, Condo, Apt), snapshot history & recalibrate Rent AVM."""
    from pzil.collect.rentals import sweep_nc_rentals

    settings = load_settings()
    db = Database.from_settings(settings, role="etl")
    try:
        res = sweep_nc_rentals(db, max_depth=max_depth)
        print(json.dumps(res, default=str, indent=2), flush=True)
    finally:
        db.close()


@main.command("run-worker")
@click.option("--poll", default=60, type=int)
def run_worker_cmd(poll: int) -> None:
    """Run lightweight Postgres-backed job worker loop with automated daily NC rental tracking & calibration."""
    from pzil.collect.rentals import sweep_nc_rentals

    settings = load_settings()
    click.echo(f"[pzil-worker] started (active_states={settings.active_states}, poll={poll}s)")
    while True:
        try:
            db = Database.from_settings(settings, role="etl")
            try:
                with db.connection() as conn:
                    last_run = conn.execute(
                        """
                        SELECT EXTRACT(EPOCH FROM (now() - MAX(run_at))) AS age_sec
                        FROM enrichment.rental_model_calibration
                        WHERE state_fips = '37'
                        """
                    ).fetchone()
                age_sec = float(last_run["age_sec"]) if (last_run and last_run["age_sec"] is not None) else 999999.0
                if age_sec >= 20 * 3600:
                    click.echo(f"[pzil-worker] starting daily NC rental sweep & calibration (last run {age_sec/3600:.1f}h ago)")
                    res = sweep_nc_rentals(db, max_depth=2)
                    click.echo(f"[pzil-worker] rental sweep complete: {json.dumps(res, default=str)}")
            finally:
                db.close()
        except Exception as exc:
            click.echo(f"[pzil-worker] rental loop warning: {exc}", err=True)
        time.sleep(max(30, poll))


@main.command("migrate")
def migrate_cmd() -> None:
    """Apply all numbered SQL migrations under db/ idempotently."""
    settings = load_settings()
    db_dir = Path("db")
    if not db_dir.exists():
        db_dir = Path("/app/db")
    sql_files = sorted(db_dir.glob("[0-9][0-9]_*.sql"))
    db = Database.from_settings(settings, role="admin")
    applied = 0
    try:
        with db.connection() as conn:
            for sf in sql_files:
                conn.execute(sf.read_text(encoding="utf-8"))
                applied += 1
            conn.commit()
    finally:
        db.close()
    click.echo(f"[propzilla] applied {applied} SQL schema files cleanly.")


@main.command("list-states")
def list_states_cmd() -> None:
    """List installed Propzilla State Packs under states/."""
    from pzil.plugins import discover_state_packs

    states_dir = Path("states") if Path("states").exists() else Path("/app/states")
    packs = discover_state_packs(states_dir)
    for code, spec in packs.items():
        click.echo(f"  {code} (FIPS {spec.state_fips}) [{spec.status}] — {spec.name} | Default counties: {', '.join(spec.default_counties)}")


@main.command("load-strategies")
def load_strategies_cmd() -> None:
    """Load YAML buy-box strategies from strategies/*.yaml into ai.mandates."""
    import yaml

    strat_dir = Path("strategies") if Path("strategies").exists() else Path("/app/strategies")
    files = sorted(list(strat_dir.glob("*.yaml")) + list(strat_dir.glob("*.yml")))
    settings = load_settings()
    db = Database.from_settings(settings, role="admin")
    loaded = []
    try:
        with db.connection() as conn:
            for yf in files:
                spec = yaml.safe_load(yf.read_text(encoding="utf-8")) or {}
                code = str(spec.get("code") or yf.stem).strip().lower()
                conn.execute(
                    """
                    INSERT INTO ai.mandates (code, name, description, state_fips, enabled, daily_trigger_cap, min_consensus_score, criteria)
                    VALUES (%s, %s, %s, %s, true, 10, 0.35, %s::jsonb)
                    ON CONFLICT (code) DO UPDATE
                    SET name = EXCLUDED.name, description = EXCLUDED.description, criteria = EXCLUDED.criteria, updated_at = now()
                    """,
                    (
                        code,
                        str(spec.get("name") or code),
                        str(spec.get("description") or ""),
                        settings.active_states[0] if settings.active_states else "37",
                        json.dumps(spec.get("criteria") or {}),
                    ),
                )
                loaded.append(code)
            conn.commit()
    finally:
        db.close()
    click.echo(f"[propzilla] loaded {len(loaded)} YAML strategies: {', '.join(loaded)}")


@main.command("init")
@click.option("--state", default="NC", help="Two-letter State Pack code (e.g. NC, SC)")
@click.option("--counties", default="", help="Comma-separated county names or 3-digit FIPS (defaults to pack starter counties)")
@click.option("--strategies", default="", help="Comma-separated strategy YAML codes to enable")
@click.option("--dry-run", is_flag=True, help="Validate pack & print bootstrap plan without writing to DB")
def init_cmd(state: str, counties: str, strategies: str, dry_run: bool) -> None:
    """Bootstrap Propzilla locally for a chosen State Pack, county subset, and YAML strategies."""
    from pzil.plugins import discover_state_packs

    states_dir = Path("states") if Path("states").exists() else Path("/app/states")
    packs = discover_state_packs(states_dir)
    code = state.strip().upper()
    if code not in packs:
        raise click.ClickException(f"State Pack '{code}' not found under {states_dir}. Installed: {', '.join(sorted(packs))}")
    spec = packs[code]
    county_list = [c.strip() for c in counties.split(",") if c.strip()] or list(spec.default_counties)
    strat_list = [s.strip() for s in strategies.split(",") if s.strip()]
    plan = {
        "state": spec.state_code,
        "state_fips": spec.state_fips,
        "status": spec.status,
        "counties": county_list,
        "parcel_source": spec.parcel_source_url,
        "traffic_source": spec.traffic_source_url,
        "strategies": strat_list or ["all"],
    }
    if dry_run:
        click.echo(json.dumps(plan, indent=2))
        return
    ctx = click.get_current_context()
    ctx.invoke(migrate_cmd)
    ctx.invoke(load_strategies_cmd)
    click.echo(f"[propzilla] initialized {spec.name} ({spec.state_fips}) for counties: {', '.join(county_list)}")
    click.echo("[propzilla] open http://localhost:8000 — run county parcel & federal overlays via `pzil --help`.")
