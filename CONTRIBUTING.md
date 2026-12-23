# Contributing to Propzilla (`pzil`)

Thank you for helping build the open-source real estate intelligence stack!

We welcome contributions across four high-impact areas:

1. **New State Packs (`states/<xx>/`)** — Add your U.S. state in a weekend! Copy [`states/sc/`](states/sc/) (`pack.yaml` + `connector.py`), wire your state's free statewide parcel ArcGIS/GeoJSON layer and State DOT AADT traffic counts, and immediately inherit all 15+ nationwide federal overlays (Census ACS, FEMA Flood/NRI, FCC Broadband, EIA Power Grid, FDIC Branches, HUD Section 8 FMR, SBA Loans, SEC Form D, EPA Brownfields, Overture POIs).
2. **YAML Buy-Box Strategies (`strategies/*.yaml`)** — Contribute reusable investment strategies (e.g., RV/boat storage, industrial outdoor storage, adaptive reuse, manufactured housing, veterinary/dental pads, short-term rental arbitrage).
3. **Optional Data Connectors (`connectors/`)** — Subclass `DataConnector` from [`pzil/plugins/base.py`](pzil/plugins/base.py) for paid or regional feeds (Regrid, Attom, RentCast, RESO/MLS, county Accela/CAMA adapters).
4. **Core Engine, Deterministic Underwriting & MapLibre UX** — PostGIS performance, MVT tile overlays, Rule Atlas deterministic gates, MCP tools, and parcel dossiers.

---

## Core Architectural & Privacy Invariants

Before opening a PR, please ensure your change respects these five rules:

1. **Composite State-Partitioned Keys:** Every parcel table uses `(state_fips, county_fips, parcel_id)` + deterministic UUIDv5 `canonical_id`. Never hardcode a single state in core queries.
2. **Zero Personal Privacy / Voter PII:** Never commit voter-registration scrapers, individual phone/DOB lookups, or non-public residential PII. Stick strictly to public property/tax assessments, public corporate/LLC filings, public permits, and official federal datasets.
3. **Zero Mandatory Paid Paywalls:** Core features must work 100% free out of the box. Paid connectors must degrade gracefully when their API key is unset.
4. **Respect Government & Third-Party ToS:** Always send a descriptive `User-Agent` (`PZIL_USER_AGENT`), rate-limit bulk county GIS pulls, and never bundle fragile CAPTCHA-bypassing scrapers.
5. **Deterministic Truth First:** Keep Graph 1 (`core`, `enrichment`, `zoning`) deterministic and provenance-dated (`effective_date`, `retrieved_at`, `built_at`, `served_at`).

---

## AI-Assisted Pull Request Policy

Propzilla is an AI-native project and welcomes PRs built with Claude Code, Codex, Gemini, or Cursor — **provided a human verifies and stands behind every line**:
- Disclose AI assistance in your PR description.
- Keep PRs focused (one State Pack, one YAML strategy, one connector, or one bug fix per PR).
- Run `pytest -q` locally and confirm all tests pass before opening the PR.

---

## Local Development Workflow

```bash
git clone https://github.com/jdw2111/propzilla.git
cd propzilla
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]" pytest
pytest -q
```
