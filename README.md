<p align="center">
  <a href="https://pzil.io">
    <img src="docs/assets/social-preview.png" alt="Propzilla (pzil) — Open-Source PostGIS + Dual-Graph AI Property Intelligence Platform" width="100%"/>
  </a>
</p>

<p align="center">
  <a href="https://github.com/jdw2111/propzilla/actions/workflows/ci.yml"><img src="https://github.com/jdw2111/propzilla/actions/workflows/ci.yml/badge.svg" alt="CI Status"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-22c55e.svg" alt="MIT License"/></a>
  <a href="https://pzil.io"><img src="https://img.shields.io/badge/Live%20Showcase-pzil.io-0ea5e9.svg" alt="Live Showcase pzil.io"/></a>
  <img src="https://img.shields.io/badge/PostGIS-17%20%2B%20DuckDB-3b82f6.svg" alt="PostGIS 17 + DuckDB"/>
  <img src="https://img.shields.io/badge/State%20Packs-NC%20%2B%20SC%20SDK-10b981.svg" alt="State Packs"/>
  <img src="https://img.shields.io/badge/MCP%20Server-Built%20In-8b5cf6.svg" alt="Built-In MCP Server"/>
</p>

<h2 align="center">The Open-Source PostGIS + Dual-Graph AI Real Estate Intelligence Engine — Modular by State.</h2>

<p align="center">
  <a href="https://pzil.io"><strong>Explore Live Showcase (11.6M+ Parcels · No Login) →</strong></a> &nbsp;·&nbsp;
  <a href="docs/Propzilla_Complete_Architecture.pdf"><strong>Architecture Whitepaper (PDF) →</strong></a> &nbsp;·&nbsp;
  <a href="AGENTS.md"><strong>60-Second AI Setup (AGENTS.md) →</strong></a>
</p>

---

## Why Propzilla (`pzil`) Exists

Commercial and residential real estate intelligence is locked behind \$500–\$2,000/month silos (CoStar, Reonomy, PropStream, Placer) — while 90% of the ground-truth data (county parcel polygons, DOT traffic counts, FEMA flood zones, Census demographics, building permits, FCC broadband & cell towers, EIA power grid rates, FDIC bank deposits, HUD Section 8 rents, SBA loans, and Overture POIs) is **public government data**.

**Propzilla (`pzil`)** fuses those datasets into a single self-hosted **PostGIS 17 + DuckDB + MapLibre + MCP** engine with a **Dual-Graph AI Deal Radar**:

1. **Nationwide Federal Core + Plug-In State Packs (`states/`):** Over 15 enrichment layers (Census ACS, FEMA NFHL/NRI, FCC Broadband & Towers, EIA Electric Utilities & Power Grid, FDIC Bank Branches, HUD SAFMR/LIHTC/OZ, SBA Loans, SEC Form D, EPA Brownfields, Overture POIs) work in **all 50 U.S. states out of the box**. Adding a new state takes one lightweight folder (`states/<xx>/pack.yaml` + `connector.py`) for parcel polygons and DOT traffic counts — starting with **North Carolina (`NC`)** as the gold-standard reference pack and **South Carolina (`SC`)** as a copy-paste template.
2. **Dual-Graph Architecture (Ground Truth + AI Deal Radar):**
   - **Graph 1 (Immutable PostGIS Truth):** State-partitioned `(state_fips, county_fips, parcel_id)` parcels, multi-parcel deed transfers, permits & new-build blueprints, zoning/historic overlays, deterministic Rule Atlas, and corporate owner rollups — **100% `$0` SQL/GIS with zero LLM hallucinations on served facts**.
   - **Graph 2 (Domain-Walled Deal Radar + Bear Critic):** YAML buy-box strategies (`strategies/*.yaml`) continuously screen for off-market car washes, urban teardown/rebuilds, self-storage supply gaps, Section 8/LIHTC yields, billboard/cell-tower leases, and QSR expansion corridors — with an adversarial Bear Critic checking every thesis.
3. **Click It Live Before You Clone It (`pzil.io`) + 60-Second AI Setup:** Explore **11.6M+ live parcels (`6.5M+` NC reference showcase + regional partitions)** right now at **[https://pzil.io](https://pzil.io)** with zero login wall, then paste this repo into Claude Code, Codex, Gemini/Antigravity, or Cursor to spin up your own counties on `http://localhost:8000`.

---

## 60-Second Localhost Quickstart (Let Your AI Set It Up)

Paste this prompt into **Claude Code, Codex / ChatGPT, Gemini / Antigravity, or Cursor**:

```text
Clone https://github.com/jdw2111/propzilla, read AGENTS.md, and set up Propzilla on
http://localhost:8000 for Mecklenburg and Cabarrus County, NC focused on Car Washes and Teardowns.
```

Or run manually in **4 commands** (requires Docker):

```bash
git clone https://github.com/jdw2111/propzilla.git
cd propzilla
cp .env.example .env            # Localhost defaults work with $0 keys! Add ONE LLM key for AI Radar
docker compose up -d --build
docker compose exec -T worker pzil init --state NC --counties Mecklenburg,Cabarrus --strategies car_wash_iba,teardown_rebuild
```

Open **`http://localhost:8000`** — zero login wall, zero cloud lock-in, 100% on your machine.

---

## Live Product Tour (Captured from [pzil.io](https://pzil.io))

### 1. Full-Bleed MapLibre Parcel Canvas — Land Use Coloring, POI Labels & Multi-Layer Lenses
<p align="center">
  <img src="docs/assets/map-charlotte-parcels.png" alt="Propzilla MapLibre Parcel Coloring and POI Labels in Charlotte NC" width="100%"/>
</p>

### 2. Deep Parcel Dossier — VPD Traffic, Comps, Historic Overlays, Power Grid, Broadband & Corporate Owner Graph
<p align="center">
  <img src="docs/assets/parcel-dossier.png" alt="Propzilla Deep Parcel Dossier and Comps" width="100%"/>
</p>

### 3. Dual-Graph AI Deal Radar — Off-Market Opportunity Scoring & Multi-Strategy Filtering
<p align="center">
  <img src="docs/assets/ai-deal-radar.png" alt="Propzilla Dual-Graph AI Deal Radar" width="100%"/>
</p>

---

## Architecture at a Glance

```mermaid
flowchart LR
    subgraph CORE["Nationwide Free Federal Core (All 50 States)"]
        F1["Census ACS · HUD SAFMR/OZ/LIHTC<br/>FEMA Flood & Climate NRI"]
        F2["FCC Broadband & Cell Towers<br/>EIA Power Rates & Substations"]
        F3["FDIC Deposits · SBA Loans<br/>SEC Form D · EPA · Overture POIs"]
    end

    subgraph STATE["Plug-In State Packs (states/<xx>/)"]
        S1["Statewide / County Parcels<br/>(NC OneMap · SC ArcGIS · Community PRs)"]
        S2["State DOT Traffic (AADT/VPD)<br/>Permits, CAMA & Historic Overlays"]
    end

    subgraph G1["Graph 1 · PostGIS 17 + DuckDB Ground Truth"]
        PG[("State-Partitioned Parcels<br/>core.parcels_37, _45, ...<br/>4-Date Provenance & Rule Atlas")]
    end

    subgraph G2["Graph 2 · Dual-Graph AI & Delivery"]
        STRAT["YAML Buy-Box Strategies<br/>(strategies/*.yaml)"]
        RADAR["Tier-1 $0 SQL Radar +<br/>Domain-Walled Desks & Bear Critic"]
        UI["MapLibre Web App (pzil.io)<br/>+ Native Stdio MCP Server"]
    end

    CORE --> PG
    STATE --> PG
    PG --> STRAT --> RADAR --> UI
```

---

## 100% Free Out of the Box — Add Any State or Paid Connector

| Layer | Included Free Out of the Box | Optional Plug-Ins (`states/` or `connectors/`) |
|---|---|---|
| **Parcels & Tax Rolls** | `states/nc/` (NC OneMap 100 counties) + `states/sc/` starter template | Community State Packs (`FL`, `TX`, `GA`, `OH`, `PA`, `VA`...) or Regrid / Attom |
| **Traffic & Mobility** | State DOT AADT / VPD FeatureServers + 5-yr growth | Placer.ai / mobility custom `DataConnector` |
| **Demographics & Rents** | U.S. Census ACS 5-Yr + HUD FMR / SAFMR (Section 8) + LIHTC / OZ | RentCast API (`RENTCAST_API_KEY`) |
| **Infrastructure & Risk** | FEMA Flood + NRI Climate + FCC Broadband + EIA Power/SAIDI + FCC Cell Towers + EPA Brownfields | Municipal zoning & sign-ordinance adapters |
| **Commercial & Capital** | FDIC Bank Branches/Deposits + SBA 7(a)/504 + SEC Form D + Overture POIs | RESO Web API / MLS (`RESO_API_URL`) |
| **AI & MCP** | `$0` SQL/GIS Radar + Native `pzil mcp-stdio` server | BYOK: OpenRouter, Gemini, OpenAI, Anthropic, or Local Ollama |

---

## Built to Extend (State Packs, YAML Strategies & MCP)

- **Contribute Your State in 1 Weekend (`states/`):** Copy [`states/sc/`](states/sc/) → `states/fl/` (or any state), add your state's public parcel & DOT AADT endpoints in `pack.yaml` + `connector.py`, and run `pzil list-states`.
- **Add a Custom Buy-Box Strategy (`strategies/*.yaml`):** Drop a 25-line YAML spec under [`strategies/`](strategies/car_wash_iba.yaml) and run `pzil load-strategies`.
- **Plug In Paid Data (`connectors/`):** Subclass `DataConnector` from [`pzil/plugins/base.py`](pzil/plugins/base.py) (see [`connectors/example_listings.py`](connectors/example_listings.py)).
- **Read the Deep Dive:** [`docs/Propzilla_Complete_Architecture.pdf`](docs/Propzilla_Complete_Architecture.pdf) explains the full PostGIS + Dual-Graph + State-Pack architecture.

---

## Contributing, Privacy & Disclaimer

- Contributions welcome! See [`CONTRIBUTING.md`](CONTRIBUTING.md) and [`SECURITY.md`](SECURITY.md).
- **Public Property Intelligence & Research Software Only — Not Legal, Tax, or Investment Advice.** Always conduct independent title examination, Phase I environmental review, physical inspection, and local zoning verification prior to any real estate transaction.

Released under the **[MIT License](LICENSE)**.
