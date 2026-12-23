"""NC Identity Graph public source loaders (NC SBE Voter File + NC SOS Master File drop-in)."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from pzil.db import Database
from pzil.identity import normalize_address, normalize_owner_name, normalize_zip5


def parse_ncsbe_voter_tsv(stream: io.TextIOBase, *, max_rows: int | None = None) -> Iterator[dict[str, Any]]:
    """Streams normalized rows from the official NC State Board of Elections public voter TSV."""
    reader = csv.DictReader(stream, delimiter="\t")
    count = 0
    for row in reader:
        ncid = (row.get("ncid") or "").strip()
        if not ncid:
            continue
        first = (row.get("first_name") or "").strip()
        middle = (row.get("middle_name") or "").strip()
        last = (row.get("last_name") or "").strip()
        full = " ".join(p for p in (first, middle, last) if p)
        res_street = (row.get("res_street_address") or "").strip()
        mail_street = (row.get("mail_addr1") or "").strip()
        reg_raw = (row.get("registr_dt") or "").strip()
        reg_dt = None
        if reg_raw:
            for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
                try:
                    reg_dt = datetime.strptime(reg_raw, fmt).date()
                    break
                except ValueError:
                    continue
        by_raw = (row.get("birth_year") or "").strip()
        yield {
            "ncid": ncid,
            "county_desc": (row.get("county_desc") or "").strip() or None,
            "first_name": first or None,
            "middle_name": middle or None,
            "last_name": last or None,
            "full_name_norm": normalize_owner_name(full),
            "res_street_address": res_street or None,
            "res_city": (row.get("res_city_desc") or "").strip() or None,
            "res_state": ((row.get("state_cd") or "NC").strip()[:2].upper()) or "NC",
            "res_zip5": normalize_zip5(row.get("zip_code")),
            "res_addr_norm": normalize_address(res_street),
            "mail_addr_norm": normalize_address(mail_street),
            "voter_status_desc": (row.get("voter_status_desc") or "").strip() or None,
            "registr_dt": reg_dt,
            "birth_year": int(by_raw) if by_raw.isdigit() else None,
        }
        count += 1
        if max_rows is not None and count >= max_rows:
            break


def load_ncsbe_zip(db: Database, zip_path: Path, *, batch_size: int = 5000, max_rows: int | None = None) -> int:
    """Loads downloaded `ncvoter_Statewide.zip` into `identity.nc_voter_raw` in chunks."""
    total = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        txt_names = [n for n in zf.namelist() if n.lower().endswith((".txt", ".tsv"))]
        if not txt_names:
            return 0
        with zf.open(txt_names[0], "r") as raw_bin:
            stream = io.TextIOWrapper(raw_bin, encoding="latin-1", errors="replace")
            batch: list[tuple[Any, ...]] = []
            with db.connection() as conn:
                for r in parse_ncsbe_voter_tsv(stream, max_rows=max_rows):
                    batch.append(
                        (
                            r["ncid"],
                            r["county_desc"],
                            r["first_name"],
                            r["middle_name"],
                            r["last_name"],
                            r["full_name_norm"],
                            r["res_street_address"],
                            r["res_city"],
                            r["res_state"],
                            r["res_zip5"],
                            r["res_addr_norm"],
                            r["mail_addr_norm"],
                            r["voter_status_desc"],
                            r["registr_dt"],
                            r["birth_year"],
                        )
                    )
                    if len(batch) >= batch_size:
                        _flush_voter_batch(conn, batch)
                        total += len(batch)
                        batch.clear()
                if batch:
                    _flush_voter_batch(conn, batch)
                    total += len(batch)
    return total


def _flush_voter_batch(conn: Any, batch: list[tuple[Any, ...]]) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO identity.nc_voter_raw (
                ncid, county_desc, first_name, middle_name, last_name, full_name_norm,
                res_street_address, res_city, res_state, res_zip5, res_addr_norm,
                mail_addr_norm, voter_status_desc, registr_dt, birth_year
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (ncid) DO UPDATE SET
                res_addr_norm = EXCLUDED.res_addr_norm,
                mail_addr_norm = EXCLUDED.mail_addr_norm,
                voter_status_desc = EXCLUDED.voter_status_desc,
                retrieved_at = now()
            """,
            batch,
        )
    conn.commit()


def load_nc_sos_master_csv(db: Database, csv_path: Path) -> int:
    """Drop-in loader for an official NC SOS Business Registration Master File CSV/TSV."""
    loaded = 0
    with csv_path.open("r", encoding="utf-8", errors="replace") as fh:
        sample = fh.read(2048)
        fh.seek(0)
        delim = "\t" if "\t" in sample else ","
        reader = csv.DictReader(fh, delimiter=delim)
        with db.connection() as conn:
            for row in reader:
                sos_id = (row.get("sos_id") or row.get("SOSID") or row.get("id") or "").strip()
                name = (row.get("entity_name") or row.get("NAME") or row.get("corp_name") or "").strip()
                if not sos_id or not name:
                    continue
                officers = row.get("officers_json") or "[]"
                if not isinstance(officers, str):
                    officers = json.dumps(officers)
                conn.execute(
                    """
                    INSERT INTO identity.nc_sos_entities (
                        sos_id, entity_name, entity_name_norm, entity_type, status,
                        reg_agent_name, reg_agent_addr_norm, principal_addr_norm,
                        mailing_addr_norm, officers_json
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                    ON CONFLICT (sos_id) DO UPDATE SET
                        entity_name = EXCLUDED.entity_name,
                        status = EXCLUDED.status,
                        reg_agent_name = EXCLUDED.reg_agent_name,
                        principal_addr_norm = EXCLUDED.principal_addr_norm,
                        officers_json = EXCLUDED.officers_json,
                        retrieved_at = now()
                    """,
                    (
                        sos_id,
                        name,
                        normalize_owner_name(name) or name.upper(),
                        (row.get("entity_type") or row.get("TYPE") or "").strip() or None,
                        (row.get("status") or row.get("STATUS") or "").strip() or None,
                        (row.get("reg_agent_name") or row.get("REG_AGENT") or "").strip() or None,
                        normalize_address(row.get("reg_agent_addr") or row.get("REG_ADDR")),
                        normalize_address(row.get("principal_addr") or row.get("PRIN_ADDR")),
                        normalize_address(row.get("mailing_addr") or row.get("MAIL_ADDR")),
                        officers,
                    ),
                )
                loaded += 1
            conn.commit()
    return loaded
