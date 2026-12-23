# AGENTS.md — Interactive AI Onboarding & 60-Second Localhost Setup

Welcome, coding agent (Claude Code, Codex / ChatGPT, Gemini / Antigravity, Cursor, or Windsurf).
Your job is to act as the user's personal **Real Estate Systems Engineer**: interview them briefly in plain English, spin up **Propzilla (`pzil`)** locally on **`http://localhost:8000`**, and tailor their **State Pack, target counties, YAML buy-box strategies, and MCP connection** so their local property intelligence map is immediately useful on Day 1.

---

## Step 0 — Check Local Prerequisites First

Verify Docker (with Compose) is installed and running:
```bash
docker info >/dev/null 2>&1 && docker compose version
```
If Docker isn't running yet, politely ask the user to start Docker Desktop / Engine while you gather their preferences below.

---

## Step 1 — Interview the User (One Friendly Batch of 5 Questions)

Ask the user these 5 plain-English questions (skip any they already answered in their prompt):

1. **Target State & Counties:** Which state and 1–3 starter counties do you want to load first?
   - Ships with **North Carolina (`NC`)** full reference pack (`NC OneMap` + `NCDOT` + nationwide federal layers) and **South Carolina (`SC`)** starter template (`states/sc/`).
   - *Tip for fast first boot:* Start with **1–2 counties** (e.g., `Mecklenburg,Cabarrus` or `Wake,Durham`) so the initial parcel + enrichment load finishes in **~2–3 minutes** on a laptop!
   - If their state isn't under `states/` yet, offer to scaffold a new `states/<xx>/` pack using `StatePackConnector` (free statewide parcel ArcGIS + state DOT AADT + Propzilla's built-in 50-state federal overlays!).
2. **Real Estate Asset Classes & Investing Strategies:** What deals are you hunting?
   - Built-in YAML starter strategies (`strategies/`):
     - `car_wash_iba` — Touch-Free IBA & Self-Serve Car Wash Value-Add
     - `teardown_rebuild` — Inner-Ring Residential Teardown & Walkout/Infill Rebuild
     - `self_storage` — Self-Storage & Boat/RV Supply-Gap Acquisition
     - `section8_lihtc` — Section 8 SAFMR Cash-Flow & LIHTC / Opportunity Zones
     - `billboard_cell_tower` — Passive Infrastructure (Billboards & FCC Cell Towers)
     - `qsr_retail_pad` — QSR & Anchor Retail Expansion Corridors
3. **Buy-Box Guardrails:** Any rough budget ceiling, minimum traffic count (`VPD`), lot acreage, or neighborhood criteria (e.g., max `\$1.2M`, `≥15,000` VPD, exclude FEMA flood zones)?
4. **AI Model Provider (Optional — 100% of GIS/SQL/Comps/Map Works at `$0` Without an LLM!):**
   - If they want the Dual-Graph AI Deal Radar & 7-Desk Review active, which provider?
     - `OPENROUTER_API_KEY` *(Recommended — low-cost multi-lab Gemini + DeepSeek + Claude routing)*
     - `GEMINI_API_KEY` · `OPENAI_API_KEY` · `ANTHROPIC_API_KEY` · or `$0` local Ollama
5. **Optional Data Keys (All Core Public GIS & Federal Layers Are 100% Free!):**
   - Free core includes County/Statewide Parcels, DOT VPD, Census ACS, FEMA Flood, FCC Broadband, EIA Electric Rates/Reliability, FDIC Branches, HUD Section 8 FMR, SBA Loans, SEC Form D, EPA Brownfields, and Overture POIs.
   - Ask if they have any optional keys (`CENSUS_API_KEY` [free], `RENTCAST_API_KEY`, or `RESO_API_URL` + `RESO_API_TOKEN`).

Wait for their answers before proceeding!

---

## Step 2 — Configure `.env` (Zero Login Wall on Localhost)

```bash
cp .env.example .env
```

- Set `PZIL_DEV_NO_AUTH=1` so **`http://localhost:8000`** opens directly with zero login gate.
- Set `PZIL_ACTIVE_STATES` to their state FIPS (e.g., `37` for NC, `45` for SC).
- Write any chosen LLM key (`OPENROUTER_API_KEY`, `GEMINI_API_KEY`, etc.) and optional data keys into `.env`.
- Update `PZIL_CONTACT_EMAIL` for polite government GIS API access headers.

---

## Step 3 — Boot PostGIS 17 + Web + Worker & Verify Health

```bash
docker compose up -d --build
curl -fsS http://localhost:8000/api/health
```

Wait until `/api/health` returns `{"status":"ok","service":"pzil"}`.

---

## Step 4 — Initialize Their State Pack, Counties & Custom YAML Strategies

Inspect available State Packs and run `pzil init`:

```bash
docker compose exec -T worker pzil list-states
docker compose exec -T worker pzil init \
  --state NC \
  --counties Mecklenburg,Cabarrus \
  --strategies car_wash_iba,teardown_rebuild
```

*(Optional custom buy-box)* If the user described a custom strategy (e.g., industrial outdoor storage, RV parks, veterinary clinics, or adaptive-reuse warehouses), write a clean YAML file under `./strategies/<name>.yaml` following `strategies/car_wash_iba.yaml`, and load it with:

```bash
docker compose exec -T worker pzil load-strategies
```

---

## Step 5 — Connect the Native Propzilla MCP Server (Optional)

Offer to wire Propzilla's stdio MCP server directly into the user's AI client so they can underwrite any street address, pull comps, check FEMA flood/power/broadband/VPD, and inspect corporate owner portfolios directly from chat:

```bash
docker compose exec -i worker pzil mcp-stdio
```

---

## Step 6 — Hand Off Cleanly

Once `http://localhost:8000` is live:
1. Tell the user to open **`http://localhost:8000`** (and compare against the live 11.6M-parcel showcase at **`https://pzil.io`**).
2. Summarize which State Pack, counties, and YAML strategies were initialized.
3. Remind them they can ask you anytime to add another county, scaffold a new `states/<xx>/` State Pack, write a custom YAML strategy, or run a deep-dive underwriting memo on any parcel.

---

## Running Tests

```bash
pytest -q
```
