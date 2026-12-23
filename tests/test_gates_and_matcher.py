"""Tests for refusing ETL quality gates, DuckDB Parquet build, and county-bounded matcher."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

from pzil.etl.build_parcels import build_state_parcels_parquet
from pzil.etl.gates import run_parcel_gates
from pzil.etl.matcher import match_record_in_memory
from pzil.identity import canonical_parcel_id, normalize_address


def _sample_row(pid: str, county: str = "119", lon: float = -80.84, lat: float = 35.22, lot_sqft: float | None = 10000.0) -> dict:
    return {
        "state_fips": "37",
        "county_fips": county,
        "parcel_id": pid,
        "canonical_id": str(canonical_parcel_id("37", county, pid)),
        "longitude": lon,
        "latitude": lat,
        "lot_sqft": lot_sqft,
        "last_sale_date": None,
    }


def test_gates_pass_clean_rows_and_refuse_duplicates() -> None:
    clean = [_sample_row(f"P{i}", lot_sqft=8000.0 + i * 100) for i in range(10)]
    rep = run_parcel_gates(clean, state_fips="37", prior_row_count=10)
    assert rep.passed is True

    duped = clean + [_sample_row("P0")]
    rep_dup = run_parcel_gates(duped, state_fips="37")
    assert rep_dup.passed is False
    assert any(r.name == "composite_key_unique" and not r.passed for r in rep_dup.results)


def test_gates_refuse_wrong_state_and_sentinel_spike_and_silent_drop() -> None:
    # Wrong state row
    bad_state = [_sample_row("P1")]
    bad_state[0]["state_fips"] = "45"
    assert run_parcel_gates(bad_state, state_fips="37").passed is False

    # Sentinel 43,560 sqft spike across 60 rows in one county (Lesson L2)
    sentinel_rows = [_sample_row(f"S{i}", lot_sqft=43560.0) for i in range(60)]
    rep_sent = run_parcel_gates(sentinel_rows, state_fips="37")
    assert rep_sent.passed is False
    assert any(r.name == "sentinel_value_frequency" and not r.passed for r in rep_sent.results)

    # Retain-ratio drop (prior 100 -> now 50, Lesson L14)
    small = [_sample_row(f"P{i}", lot_sqft=7000 + i * 50) for i in range(50)]
    rep_drop = run_parcel_gates(small, state_fips="37", prior_row_count=100)
    assert rep_drop.passed is False
    assert any(r.name == "retain_and_inflation_bounds" and not r.passed for r in rep_drop.results)


def test_build_parcels_parquet_direct_county_overrides_onemap(tmp_path: Path) -> None:
    onemap_gz = tmp_path / "onemap.ndjson.gz"
    meck_gz = tmp_path / "meck.ndjson.gz"

    f_onemap = {
        "attributes": {"parno": "111222", "siteadd": "100 Tryon St", "ownname": "OLD NAME", "parval": 400000},
        "geometry": {"rings": [[[-80.84, 35.22], [-80.83, 35.22], [-80.83, 35.23], [-80.84, 35.23], [-80.84, 35.22]]]},
    }
    f_meck = {
        "attributes": {"pid": "111222", "siteadd": "100 Tryon St", "ownname": "FRESH MECK OWNER", "ZoneDes": "N1-B", "parval": 450000},
        "geometry": {"rings": [[[-80.84, 35.22], [-80.83, 35.22], [-80.83, 35.23], [-80.84, 35.23], [-80.84, 35.22]]]},
    }
    with gzip.open(onemap_gz, "wt") as fh:
        fh.write(json.dumps(f_onemap) + "\n")
    with gzip.open(meck_gz, "wt") as fh:
        fh.write(json.dumps(f_meck) + "\n")

    out_pq = tmp_path / "nc.parquet"
    path, report = build_state_parcels_parquet(
        raw_files=[
            ("nc_onemap_119", "119", onemap_gz, False),
            ("nc_meck_direct", "119", meck_gz, True),
        ],
        state_fips="37",
        build_id="v=test-1",
        out_parquet=out_pq,
    )
    assert report.passed is True
    assert path.exists()
    import pyarrow.parquet as pq

    tbl = pq.read_table(path).to_pylist()
    assert len(tbl) == 1
    assert tbl[0]["owner_name"] == "FRESH MECK OWNER"
    assert tbl[0]["zoning_code"] == "N1-B"


def test_matcher_never_crosses_county_boundary() -> None:
    # Lesson L53: address matching MUST be bounded strictly by (state_fips, county_fips)
    wake_parcel = {
        "canonical_id": str(canonical_parcel_id("37", "183", "W1")),
        "parcel_id": "W1",
    }
    by_addr = {("37", "183", normalize_address("100 Main Street")): wake_parcel}

    # Same address in Mecklenburg (119) must NOT match Wake (183)
    miss = match_record_in_memory(
        state_fips="37",
        county_fips="119",
        raw_parcel_id=None,
        raw_address="100 Main Street",
        parcel_by_key={},
        parcel_by_county_addr=by_addr,
    )
    assert miss.lane == "unmatched"
    assert miss.canonical_id is None

    # Same address in Wake (183) matches cleanly
    hit = match_record_in_memory(
        state_fips="37",
        county_fips="183",
        raw_parcel_id=None,
        raw_address="100 Main St",
        parcel_by_key={},
        parcel_by_county_addr=by_addr,
    )
    assert hit.lane == "county_address"
    assert hit.matched_parcel_id == "W1"
