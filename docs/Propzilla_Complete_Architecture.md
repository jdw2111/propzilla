# PROPZILLA (`pzil.io`) — COMPLETE ARCHITECTURE WHITEPAPER

**Open-Source PostGIS 17 + DuckDB + Dual-Graph AI Real Estate Intelligence Engine**
*MIT Open-Source Edition • Reference Showcase: `https://pzil.io` (11.6M+ Parcels) • Repository: `https://github.com/jdw2111/propzilla`*

---

## 1. Executive Summary

Real estate acquisition underwriting is still dominated by closed, \$500–\$2,000/month SaaS terminals that separate parcel geometry, traffic counts, building permits, flood risk, utility infrastructure, corporate ownership, and investment strategy screening into disconnected silos. Yet the foundational truth layer of U.S. real estate — county parcel polygons, tax assessments, state DOT AADT traffic counts, Census ACS demographics, FEMA flood zones, FCC broadband and wireless towers, EIA electric rates and reliability, FDIC bank branch deposits, HUD Section 8 SAFMRs, SBA 7(a)/504 loans, SEC Form D filings, EPA brownfields, and Overture business POIs — is **public government and open data**.

**Propzilla (`pzil`)** unifies these public datasets into a single self-hosted **PostGIS 17 + DuckDB + MapLibre + MCP** platform designed around three architectural principles pioneered in sister project **Bud Fox Capital (`bfcap.ai`)**:

1. **Dual-Graph Separation (Deterministic Truth vs. AI Reasoning):** Graph 1 (`core`, `zoning`, `enrichment`, `identity`) stores immutable, provenance-dated spatial ground truth with zero LLM calls on served paths. Graph 2 (`ai`) runs domain-walled specialist analysts and a brake-only Bear Critic strictly on top of verified Graph 1 snapshots.
2. **Modular by State (`StatePackConnector`):** Over 15 nationwide federal enrichment layers work in all 50 states on Day 1. State-specific parcel polygons, DOT traffic counts, and county permit adapters plug in via lightweight `states/<xx>/` State Packs (`states/nc/` ships as the complete 100-county reference pack; `states/sc/` ships as a copy-paste template).
3. **Click Live Before You Clone (`https://pzil.io`) + 60-Second Localhost AI Setup:** Anyone can explore **11.6M+ live parcels (`6.5M+` NC reference + regional partitions)** read-only at `https://pzil.io` with zero login wall, then clone `propzilla` and let Claude Code, Codex, Gemini/Antigravity, or Cursor configure a custom county subset via `AGENTS.md` on `http://localhost:8000`.

---

## 2. Core Data Model & Storage Guarantees (Graph 1)

Propzilla runs inside a single **PostgreSQL 17 + PostGIS 3.5** instance paired with **DuckDB** for fast columnar bulk ETL and **MapLibre GL + MVT vector tiles** for zero-lag parcel rendering across millions of polygons.

### Key Schema Invariants
* **Composite State-Partitioned Primary Keys:** All parcel tables are list-partitioned by `state_fips` (`core.parcels_37` for NC, `core.parcels_45` for SC, `core.parcels_13` for GA, `core.parcels_47` for TN, `core.parcels_51` for VA) using composite key `(state_fips, county_fips, parcel_id)` plus a deterministic UUIDv5 `canonical_id`.
* **Four-Date Provenance Tracking:** Every parcel and enrichment record tracks `effective_date`, `retrieved_at`, `built_at`, and `served_at`, alongside `source_id` and `withheld_fields` — eliminating silent stale-data drift.
* **Multi-Parcel Deed Transfers:** Bulk/portfolio deed considerations live exclusively on `core.parcel_transfers` with a `parcel_count` flag and are never naively copied onto individual parcels, preventing corrupted comp math.
* **Refusing Pre-Load Quality Gates:** Bulk loaders refuse duplicate composite keys, wrong-state FIPS rows, out-of-bounding-box centroids, sentinel valuation spikes, and silent row drops before swapping partitions.
* **Deterministic Rule Atlas & K1 Underwriting:** Hard zoning, flood, billboard spacing, and buy-box gates execute in exact `Decimal` arithmetic with 3-valued logic (`pass` / `fail` / `unknown` — never silently coercing missing data to `pass`).

---

## 3. Nationwide 50-State Federal Core vs. Plug-In State Packs

| Layer Category | Data Source | Coverage | Key Analytical Signals |
|---|---|---|---|
| **Demographics & Growth** | U.S. Census ACS 5-Yr | All 50 States | 3-mi / 5-mi population, households, MHI, median home value, owner-occupancy, SNAP |
| **Rental & Tax Incentives** | HUD FMR / SAFMR, LIHTC, Opportunity Zones | All 50 States | Section 8 spread vs. market rent, QCT/DDA/OZ tax-credit eligibility |
| **Flood & Climate Risk** | FEMA NFHL + FEMA NRI | All 50 States | SFHA floodway/100-yr flags, composite storm/wildfire/flood risk scores |
| **Power & Broadband** | EIA Electric Utilities, HIFLD Grid, FCC BDC | All 50 States | Commercial/industrial ¢/kWh rates, SAIDI outage minutes, substation proximity, fiber Mbps |
| **Infrastructure & Retail** | FCC ASR Cell Towers, Overture Maps POIs, FDIC | All 50 States | Tower ownership/leases, bank branch deposit share, QSR/anchor saturation & retail quality |
| **Capital & Environmental** | SBA 7(a)/504 Loans, SEC Form D, EPA Brownfields | All 50 States | Owner capital stack, corporate rollups, UST/Superfund/Brownfield proximity |
| **State Pack: Parcels** | `states/<xx>/` (`NC OneMap`, `SC ArcGIS`, etc.) | Per State Pack | Parcel polygons, assessed land vs. improvement split, land-to-improvement teardown ratios |
| **State Pack: Traffic & Permits** | State DOT AADT + County CAMA / Accela | Per State Pack | Direct street VPD & 5-yr trend, year built, foundation/crawlspace/asbestos era, new-build blueprints |

---

## 4. Dual-Graph AI Deal Radar & YAML Buy-Box Strategies (Graph 2)

Propzilla separates **zero-cost SQL/GIS screening** from **targeted LLM underwriting** so an entire state can be monitored for pennies:

1. **YAML Buy-Box Strategies (`strategies/*.yaml`):** Users define repeatable strategies (`car_wash_iba`, `teardown_rebuild`, `self_storage`, `section8_lihtc`, `billboard_cell_tower`, `qsr_retail_pad`, or custom asset classes) specifying VPD floors, lot acreage, land/improvement ratios, saturation caps, and flood exclusions.
2. **Tier-1 Deterministic Radar (`\$0` SQL):** Scans PostGIS continuously against enabled YAML strategies and queues only high-conviction candidates.
3. **Domain-Walled Specialist Desks + Brake-Only Bear Critic:** Each desk inspects strictly its own Graph 1 evidence domain (Traffic/Market, Competition Saturation, Collateral Land Floor, Environmental/Utility, Zoning/Historic, Owner Motivation). An omniscient Bear Critic reviews all peer desks solely to surface fatal vetoes and dampen over-optimistic consensus.
4. **BYOK LLM & `$0` Local Mode:** Supports OpenRouter, Gemini, OpenAI, Anthropic, or `$0` local Ollama — and 100% of the MapLibre UI, parcel dossiers, comps, and SQL/GIS radar operate at `\$0` with no LLM key configured.

---

## 5. Privacy, Security & Read-Only Public Showcase Model

Propzilla is engineered to support **both** private single-user localhost deployments (`PZIL_DEV_NO_AUTH=1`) and high-traffic public read-only showcases like **`https://pzil.io`** (`PZIL_PUBLIC_SHOWCASE=1`):

* **Strict Read/Write Auth Separation:** In showcase mode, read-only `GET` map, tile, comp, strategy, and dossier endpoints are open with zero login wall. All mutating, mandate-editing, override, and LLM-spend `POST` routes enforce `require_admin` (Google OAuth 2.0 allowlist or `PZIL_WEB_TOKEN`), returning `401 Unauthorized` to anonymous traffic.
* **Zero Voter-Registration PII in OSS or Public Showcase:** Individual voter-registration tables and personal residential DOB/phone fields are excluded from the MIT open-source repository and stripped at the API layer (`_sanitize_public_owner_network`) for public showcase visitors.
* **Least-Privilege Database Roles:** Web and MCP traffic run under `pzil_app` rather than database superuser `pzil_admin`.

---

## 6. Developer & AI Agent Integration (MCP + State Pack SDK)

* **60-Second AI Onboarding (`AGENTS.md`):** Point Claude Code, Codex, Gemini/Antigravity, or Cursor at `github.com/jdw2111/propzilla` — the agent interviews you on your target counties and strategies, boots Docker Compose (`PostGIS 17` + `web` + `worker`), runs `pzil init --state NC --counties Mecklenburg,Cabarrus`, and loads your YAML strategies automatically.
* **Native Stdio MCP Server (`pzil mcp-stdio`):** Exposes parcel lookup, comp search, owner corporate portfolio rollups, VPD/FEMA/power/broadband checks, and strategy radar directly inside any MCP-compatible AI chat client.
* **Adding Your State in One Weekend:** Copy `states/sc/` → `states/<xx>/`, fill `pack.yaml` with your state's public parcel & DOT AADT FeatureServer URLs, subclass `StatePackConnector`, verify with `pytest -q`, and open a Pull Request!
