/* =============================================================================
   Propzilla (pzil) — Map-First Spatial Deal Intelligence & Offer Workbench (app.js)
   ============================================================================= */

(() => {
  "use strict";

  const COUNTY_NAMES = {
    "119": "Mecklenburg", "183": "Wake", "063": "Durham", "081": "Guilford",
    "067": "Forsyth", "021": "Buncombe", "129": "New Hanover", "051": "Cumberland",
    "025": "Cabarrus", "179": "Union", "071": "Gaston", "097": "Iredell",
    "101": "Johnston", "037": "Chatham", "135": "Orange", "019": "Brunswick",
    "147": "Pitt", "001": "Alamance", "057": "Davidson", "159": "Rowan",
    "035": "Catawba", "133": "Onslow", "085": "Harnett", "089": "Henderson",
  };

  const DESK_ABBR = {
    comps_valuation: "COMP",
    location_traffic: "LOC",
    zoning_codes: "ZONE",
    ownership_motivation: "OWN",
    development_pipeline: "PIPE",
    financial_underwriting: "FIN",
    adversarial_bear: "BEAR",
  };

  const ACTION_LABELS = {
    acquire_turnaround: "Dark Wash Turnaround",
    acquire_pad: "Car Wash Pad",
    acquire_operating: "Operating Wash",
    off_market_outreach: "Off-Market Outreach",
    competitive_threat_alert: "Rival Threat Alert",
  };

  const WASH_FORMAT_META = {
    express_tunnel: { lbl: "EXPRESS TUNNEL", short: "Tunnel", color: "#38bdf8" },
    touch_free_iba: { lbl: "TOUCH-FREE IBA", short: "Touch-Free", color: "#a78bfa" },
    self_serve: { lbl: "SELF-SERVE", short: "Self-Serve", color: "#fbbf24" },
    gas_station_wash: { lbl: "GAS / C-STORE", short: "Gas Wash", color: "#fb923c" },
    full_service_hand: { lbl: "HAND / DETAIL", short: "Hand Wash", color: "#f472b6" },
    mobile_detail: { lbl: "MOBILE DETAIL", short: "Mobile", color: "#94a3b8" },
    unknown: { lbl: "CAR WASH", short: "Unclassified", color: "#64748b" },
  };
  const fmtWashBadge = (fmt, isTf) => {
    const m = WASH_FORMAT_META[fmt] || WASH_FORMAT_META.unknown;
    const tfTag = isTf && fmt !== "touch_free_iba" ? ` <span class="pill planned">TOUCH-FREE</span>` : "";
    return `<span class="pill" style="border-color:${m.color}55;color:${m.color};">${esc(m.lbl)}</span>${tfTag}`;
  };

  const fmtOpenedBadge = (yr, pre14, status) => {
    if (status === "future_planned") return `<span class="pill planned">PLANNED${yr ? " ~" + yr : ""}</span>`;
    if (pre14) return `<span class="pill">PRE-2014</span>`;
    if (!yr) return "";
    const cls = Number(yr) >= 2022 ? "accent" : Number(yr) >= 2017 ? "bull" : "";
    return `<span class="pill ${cls} num">EST. ${esc(yr)}</span>`;
  };
  const fmtOpenedText = (yr, pre14, status) => {
    if (status === "future_planned") return yr ? `Planned ~${yr}` : "Planned";
    if (pre14) return "Pre-2014";
    return yr ? `Est. ${yr}` : "";
  };

  const GOV_LEVEL_META = {
    federal: { lbl: "FEDERAL GOV", color: "#ef4444" },
    state: { lbl: "STATE GOV (NC)", color: "#3b82f6" },
    county: { lbl: "COUNTY GOV", color: "#f59e0b" },
    municipal: { lbl: "MUNICIPAL GOV", color: "#14b8a6" },
    school_district: { lbl: "PUBLIC SCHOOLS", color: "#a855f7" },
    special_district: { lbl: "SPECIAL DIST / AUTH", color: "#06b6d4" },
    tribal: { lbl: "TRIBAL GOV", color: "#10b981" },
  };
  const fmtGovBadge = (lvl, agency) => {
    if (!lvl) return "";
    const m = GOV_LEVEL_META[lvl] || { lbl: lvl.toUpperCase(), color: "#94a3b8" };
    const ag = agency ? " · " + String(agency).replace(/^(federal|state|county|tribal)_/, "").replace(/_/g, " ") : "";
    return `<span class="pill" style="border-color:${m.color}66;color:${m.color};">🏛 ${esc(m.lbl)}${esc(ag)}</span>`;
  };

  const USE_CAT_META = {
    residential: { lbl: "Residential", color: "#22c55e" },
    multifamily: { lbl: "Multifamily", color: "#f59e0b" },
    mixed_use: { lbl: "Mixed-Use", color: "#14b8a6" },
    commercial: { lbl: "Commercial", color: "#38bdf8" },
    industrial: { lbl: "Industrial", color: "#a855f7" },
    government: { lbl: "Government", color: "#ef4444" },
    school_civic: { lbl: "School / Civic", color: "#ec4899" },
    agricultural: { lbl: "Agricultural", color: "#84cc16" },
    vacant: { lbl: "Vacant Land", color: "#eab308" },
    other: { lbl: "Other", color: "#64748b" },
  };
  const USE_CAT_FILL_EXPR = [
    "match", ["get", "use_cat"],
    "residential", "#22c55e",
    "multifamily", "#f59e0b",
    "mixed_use", "#14b8a6",
    "commercial", "#38bdf8",
    "industrial", "#a855f7",
    "government", "#ef4444",
    "school_civic", "#ec4899",
    "agricultural", "#84cc16",
    "vacant", "#eab308",
    "#64748b",
  ];

  const state = {
    mode: "radar",
    inboxFilter: "pending",
    exploreScope: "parcels",
    intelSub: "copilot",
    cwStatusFilter: "all",
    cwFormatFilter: "all",
    cwVintageFilter: "all",
    corpCatFilter: "all",
    corpParentFilter: null,
    govLevelFilter: "all",
    labelTypeFilter: "all",
    oppSigFilter: "all",
    growthPillarFilter: "all",
    listingClassFilter: "all",
    listingTypeFilter: "all",
    listingQualityFilter: "all",
    rentalTypeFilter: "all",
    billboardModeFilter: "all",
    towerModeFilter: "all",
    listingsSummaryCache: null,
    pubSectorFilter: "all",
    publicIntelCache: null,
    macroRates: {},
    activeLens: "none",
    lensOpacity: 0.44,
    basemap: "dark",
    parcelColorMode: "landuse",
    railOpen: true,
    workbenchOpen: false,
    wbTab: "overview",
    aiOverview: null,
    selectedDealIdx: -1,
    activeParcel: null,       // { dossier, ownerNet, comps, improvements, expDetail, rivals }
    copilotScoped: true,
    stageToggles: { rings: true, comps: true, rivals: true, portfolio: false },
    layerCounts: {},
    overlayCache: { county: null, tract: null },
    calcInputs: { offer: 0, capex: 250000, noi: 180000 },
    leverageChecked: new Set(),
  };

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmtUsd = (n) => {
    if (n == null || isNaN(Number(n)) || Number(n) === 0) return "—";
    const v = Number(n);
    if (Math.abs(v) >= 1e6) return "$" + (v / 1e6).toFixed(2) + "M";
    if (Math.abs(v) >= 1e3) return "$" + Math.round(v / 1e3).toLocaleString() + "k";
    return "$" + Math.round(v).toLocaleString();
  };
  const fmtUsdFull = (n) => (n != null && !isNaN(Number(n)) ? "$" + Math.round(Number(n)).toLocaleString() : "—");
  const fmtNum = (n) => (n != null && !isNaN(Number(n)) ? Math.round(Number(n)).toLocaleString() : "—");
  const countyLabel = (fips) => COUNTY_NAMES[String(fips || "").padStart(3, "0")] || (fips ? `Co ${fips}` : "NC");
  const LISTING_SOURCE_LABELS = {
    redfin_public: "Redfin (MLS)",
    buildout_lee_nc: "Lee & Associates NC",
    buildout_trinity_nc: "Trinity Partners",
    buildout_svn: "SVN Commercial",
    buildout_svn_efird: "SVN Efird CRE",
    buildout_svn_rea: "SVN Real Estate Assoc.",
    buildout_nai_tri: "NAI Tri Properties",
    jsonld_ltp_commercial: "LTP Commercial",
    wp_bip_triad: "Brown Investment Prop.",
    wp_meridian_triad: "Meridian Realty Group",
  };
  const LISTING_CLASS_COLORS = {
    industrial: "#a855f7",
    commercial: "#f59e0b",
    retail: "#f59e0b",
    office: "#fb923c",
    mixed_use: "#14b8a6",
    multifamily: "#38bdf8",
    land: "#eab308",
    residential: "#2dd4bf",
  };
  const fmtListingSource = (src) => LISTING_SOURCE_LABELS[src] || (src ? String(src).replace(/_/g, " ") : "Direct Feed");
  const fmtHost = (url) => {
    try { return new URL(url).hostname.replace(/^www\./, ""); } catch (_) { return ""; }
  };
  const fmtDateShort = (v) => (v ? String(v).slice(0, 10) : "—");

  let toastTimer = null;
  function showToast(msg, tone = "accent") {
    const t = $("toast");
    t.textContent = msg;
    t.style.borderColor = tone === "bull" ? "var(--sem-bull-bd)" : tone === "bear" ? "var(--sem-bear-bd)" : "var(--accent-border)";
    t.style.color = tone === "bull" ? "var(--sem-bull-fg)" : tone === "bear" ? "var(--sem-bear-fg)" : "var(--accent)";
    t.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.remove("show"), 2600);
  }

  // Geodesic circle polygon generator (1/3/5mi trade-area rings, zero dependencies)
  function makeCircleRing(lon, lat, radiusMiles, steps = 72) {
    const km = radiusMiles * 1.609344;
    const coords = [];
    const latRad = (lat * Math.PI) / 180;
    const dLat = km / 110.574;
    const dLon = km / (111.32 * Math.cos(latRad));
    for (let i = 0; i <= steps; i++) {
      const theta = (i / steps) * 2 * Math.PI;
      coords.push([lon + dLon * Math.cos(theta), lat + dLat * Math.sin(theta)]);
    }
    return coords;
  }

  function makeArc(lon1, lat1, lon2, lat2, steps = 20) {
    const mx = (lon1 + lon2) / 2;
    const my = (lat1 + lat2) / 2;
    const dx = lon2 - lon1;
    const dy = lat2 - lat1;
    const cx = mx - dy * 0.18;
    const cy = my + dx * 0.18;
    const pts = [];
    for (let i = 0; i <= steps; i++) {
      const t = i / steps;
      const u = 1 - t;
      pts.push([u * u * lon1 + 2 * u * t * cx + t * t * lon2, u * u * lat1 + 2 * u * t * cy + t * t * lat2]);
    }
    return pts;
  }

  // === Initialize MapLibre GL JS (Carto Dark Matter Retina + Correct Label Sandwich) ===
  const protocol = new pmtiles.Protocol();
  maplibregl.addProtocol("pmtiles", protocol.tile);

  const emptyFC = () => ({ type: "FeatureCollection", features: [] });

  const map = new maplibregl.Map({
    container: "map",
    center: [-80.8431, 35.2271],
    zoom: 13.8,
    maxZoom: 20,
    style: {
      version: 8,
      glyphs: "https://protomaps.github.io/basemaps-assets/fonts/{fontstack}/{range}.pbf",
      sources: {
        carto_dark_base: {
          type: "raster",
          tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}"],
          tileSize: 256,
          maxzoom: 16,
        },
        carto_dark_labels: {
          type: "raster",
          tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}"],
          tileSize: 256,
          maxzoom: 16,
        },
        esri_streets_base: {
          type: "raster",
          tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}"],
          tileSize: 256,
          maxzoom: 19,
        },
        esri_sat_base: {
          type: "raster",
          tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"],
          tileSize: 256,
          maxzoom: 19,
        },
        esri_sat_labels: {
          type: "raster",
          tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}"],
          tileSize: 256,
          maxzoom: 19,
        },
        parcels_mvt: {
          type: "vector",
          tiles: [window.location.origin + "/api/tiles/parcels/{z}/{x}/{y}.mvt"],
          minzoom: 12,
          maxzoom: 15,
        },
        ov_county: { type: "geojson", data: emptyFC() },
        ov_tract: { type: "geojson", data: emptyFC() },
        ov_traffic: { type: "geojson", data: emptyFC() },
        // Intelligence Point Layers
        live_ai_deals: { type: "geojson", data: emptyFC() },
        live_carwashes: { type: "geojson", data: emptyFC() },
        live_listings: { type: "geojson", data: emptyFC() },
        live_rentals: { type: "geojson", data: emptyFC() },
        live_hdo: { type: "geojson", data: emptyFC() },
        live_tax_delq: { type: "geojson", data: emptyFC() },
        live_sales: { type: "geojson", data: emptyFC() },
        live_projects: { type: "geojson", data: emptyFC() },
        live_permits: { type: "geojson", data: emptyFC() },
        live_tenants: { type: "geojson", data: emptyFC() },
        live_fdic: { type: "geojson", data: emptyFC() },
        live_corp: { type: "geojson", data: emptyFC() },
        live_storage: { type: "geojson", data: emptyFC() },
        live_lihtc: { type: "geojson", data: emptyFC() },
        live_stip: { type: "geojson", data: emptyFC() },
        live_brownfields: { type: "geojson", data: emptyFC() },
        live_gov: { type: "geojson", data: emptyFC() },
        live_opp_sig: { type: "geojson", data: emptyFC() },
        live_growth_pipe: { type: "geojson", data: emptyFC() },
        live_billboards: { type: "geojson", data: emptyFC() },
        live_cell_towers: { type: "geojson", data: emptyFC() },
        live_brand_exp: { type: "geojson", data: emptyFC() },
        live_warn: { type: "geojson", data: emptyFC() },
        live_substations: { type: "geojson", data: emptyFC() },
        live_tx_lines: { type: "geojson", data: emptyFC() },
        live_ev_chargers: { type: "geojson", data: emptyFC() },
        live_power_gen: { type: "geojson", data: emptyFC() },
        live_hud_housing: { type: "geojson", data: emptyFC() },
        live_social_fac: { type: "geojson", data: emptyFC() },
        live_np_land: { type: "geojson", data: emptyFC() },
        live_transit: { type: "geojson", data: emptyFC() },
        live_epa_tri: { type: "geojson", data: emptyFC() },
        live_311_blight: { type: "geojson", data: emptyFC() },
        live_retail_qual: { type: "geojson", data: emptyFC() },
        live_parcel_labels: { type: "geojson", data: emptyFC() },
        search_results: { type: "geojson", data: emptyFC() },
        // Spatial Deal Stage Layers
        ctx_selected: { type: "geojson", data: emptyFC() },
        ctx_rings: { type: "geojson", data: emptyFC() },
        ctx_ring_labels: { type: "geojson", data: emptyFC() },
        ctx_comps: { type: "geojson", data: emptyFC() },
        ctx_comps_spider: { type: "geojson", data: emptyFC() },
        ctx_rivals: { type: "geojson", data: emptyFC() },
        ctx_portfolio_arcs: { type: "geojson", data: emptyFC() },
        ctx_portfolio_pins: { type: "geojson", data: emptyFC() },
      },
      layers: [
        // 1. Base Rasters (bottom)
        { id: "carto-dark-base", type: "raster", source: "carto_dark_base" },
        { id: "esri-streets-base", type: "raster", source: "esri_streets_base", layout: { visibility: "none" } },
        { id: "esri-sat-base", type: "raster", source: "esri_sat_base", layout: { visibility: "none" } },

        // 2. Choropleth Fills (below road labels!)
        { id: "ov-county-fill", type: "fill", source: "ov_county", layout: { visibility: "none" }, paint: { "fill-color": "#334155", "fill-opacity": 0.48 } },
        { id: "ov-county-line", type: "line", source: "ov_county", layout: { visibility: "none" }, paint: { "line-color": "rgba(255,255,255,0.34)", "line-width": 1.2 } },
        { id: "ov-tract-fill", type: "fill", source: "ov_tract", layout: { visibility: "none" }, paint: { "fill-color": "#334155", "fill-opacity": 0.48 } },
        { id: "ov-tract-line", type: "line", source: "ov_tract", layout: { visibility: "none" }, paint: { "line-color": "rgba(255,255,255,0.22)", "line-width": 0.8 } },

        // 3. Live PostGIS MVT Parcel Polygons (100% coverage z12-z22, zero 1,400-parcel cap!)
        {
          id: "live-fill", type: "fill", source: "parcels_mvt", "source-layer": "parcels", minzoom: 12,
          paint: {
            "fill-color": USE_CAT_FILL_EXPR,
            "fill-opacity": ["interpolate", ["linear"], ["zoom"], 12, 0.34, 14, 0.28, 16, 0.24],
          },
        },
        {
          id: "live-line", type: "line", source: "parcels_mvt", "source-layer": "parcels", minzoom: 12.5,
          paint: {
            "line-color": "rgba(226, 232, 240, 0.34)",
            "line-opacity": ["interpolate", ["linear"], ["zoom"], 12.5, 0.22, 14, 0.65, 16, 0.9],
            "line-width": ["interpolate", ["linear"], ["zoom"], 12.5, 0.25, 14.5, 0.65, 17, 1.3],
          },
        },

        // 4. Road & Place Labels Sandwich (ABOVE choropleths & parcels, BELOW pins!)
        { id: "carto-dark-labels", type: "raster", source: "carto_dark_labels", paint: { "raster-opacity": 0.92 } },
        { id: "esri-sat-labels", type: "raster", source: "esri_sat_labels", layout: { visibility: "none" } },

        // 5. Traffic AADT Stations (Colorblind-safe Viridis/Plasma ramp)
        {
          id: "ov-traffic-dots", type: "circle", source: "ov_traffic", layout: { visibility: "none" },
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["coalesce", ["get", "aadt"], 1000], 2000, 3.5, 15000, 5.5, 35000, 8, 70000, 11],
            "circle-color": ["interpolate", ["linear"], ["coalesce", ["get", "aadt"], 0], 0, "#334155", 8000, "#0284c7", 20000, "#06b6d4", 35000, "#f59e0b", 55000, "#f43f5e"],
            "circle-stroke-width": 1.2,
            "circle-stroke-color": "#06080c",
            "circle-opacity": 0.88,
          },
        },

        // 6. Spatial Deal Stage (Rings, Comp Spiders, Sister Portfolio Arcs, Selected Parcel Glow)
        {
          id: "ctx-rings-line", type: "line", source: "ctx_rings",
          paint: {
            "line-color": "#38bdf8",
            "line-width": 1.4,
            "line-dasharray": [4, 4],
            "line-opacity": ["match", ["get", "miles"], 1, 0.72, 3, 0.48, 0.28],
          },
        },
        {
          id: "ctx-comps-spider", type: "line", source: "ctx_comps_spider",
          paint: { "line-color": "#fb7185", "line-width": 1.2, "line-dasharray": [2, 3], "line-opacity": 0.42 },
        },
        {
          id: "ctx-portfolio-arcs", type: "line", source: "ctx_portfolio_arcs",
          paint: { "line-color": "#fbbf24", "line-width": 1.8, "line-dasharray": [3, 3], "line-opacity": 0.75 },
        },
        {
          id: "ctx-selected-glow", type: "line", source: "ctx_selected",
          paint: { "line-color": "#22d3ee", "line-width": 11, "line-blur": 9, "line-opacity": 0.45 },
        },
        {
          id: "ctx-selected-fill", type: "fill", source: "ctx_selected",
          paint: { "fill-color": "#22d3ee", "fill-opacity": 0.22 },
        },
        {
          id: "ctx-selected-line", type: "line", source: "ctx_selected",
          paint: { "line-color": "#a5f3fc", "line-width": 2.4 },
        },

        // 7. Intelligence Pin Layers (Non-colliding semantic colors)
        {
          id: "live-permits-pins", type: "circle", source: "live_permits", layout: { visibility: "none" },
          paint: { "circle-radius": 4.5, "circle-color": "#e2e8f0", "circle-stroke-width": 1.2, "circle-stroke-color": "#06080c", "circle-opacity": 0.85 },
        },
        {
          id: "live-tenants-pins", type: "circle", source: "live_tenants", layout: { visibility: "none" },
          paint: { "circle-radius": 5, "circle-color": "#f472b6", "circle-stroke-width": 1.2, "circle-stroke-color": "#06080c" },
        },
        {
          id: "live-fdic-pins", type: "circle", source: "live_fdic", layout: { visibility: "none" },
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["coalesce", ["get", "deposits"], 0], 0, 5, 100000000, 7.5, 1000000000, 11],
            "circle-color": "#eab308",
            "circle-stroke-width": 1.5,
            "circle-stroke-color": "#06080c",
            "circle-opacity": 0.9,
          },
        },
        {
          id: "live-storage-pins", type: "circle", source: "live_storage", layout: { visibility: "none" },
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["coalesce", ["get", "nrsf"], 30000], 15000, 5, 75000, 7.5, 140000, 10],
            "circle-color": ["match", ["get", "status"], "future_planned", "#f472b6", "non_operating", "#f59e0b", "#818cf8"],
            "circle-stroke-width": 1.4,
            "circle-stroke-color": "#06080c",
          },
        },
        {
          id: "live-lihtc-pins", type: "circle", source: "live_lihtc", layout: { visibility: "none" },
          paint: { "circle-radius": 6, "circle-color": "#34d399", "circle-stroke-width": 1.4, "circle-stroke-color": "#06080c" },
        },
        {
          id: "live-stip-pins", type: "circle", source: "live_stip", layout: { visibility: "none" },
          paint: { "circle-radius": 6.5, "circle-color": "#fb923c", "circle-stroke-width": 1.6, "circle-stroke-color": "#fff" },
        },
        {
          id: "live-brownfields-pins", type: "circle", source: "live_brownfields", layout: { visibility: "none" },
          paint: { "circle-radius": 6, "circle-color": "#a3e635", "circle-stroke-width": 1.4, "circle-stroke-color": "#06080c" },
        },
        {
          id: "live-gov-pins", type: "circle", source: "live_gov", layout: { visibility: "none" },
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["coalesce", ["get", "acres"], 1], 0.5, 5, 25, 7.5, 250, 10.5],
            "circle-color": ["match", ["get", "gov_level"],
              "federal", "#ef4444",
              "state", "#3b82f6",
              "county", "#f59e0b",
              "municipal", "#14b8a6",
              "school_district", "#a855f7",
              "special_district", "#06b6d4",
              "tribal", "#10b981",
              "#94a3b8"
            ],
            "circle-stroke-width": 1.4,
            "circle-stroke-color": "#06080c",
            "circle-opacity": 0.9,
          },
        },
        {
          id: "live-opp-sig-pins", type: "circle", source: "live_opp_sig", layout: { visibility: "none" },
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["coalesce", ["get", "score"], 20], 15, 5, 45, 7.5, 75, 10],
            "circle-color": "#f97316",
            "circle-stroke-width": 1.5,
            "circle-stroke-color": "#fff",
            "circle-opacity": 0.92,
          },
        },
        {
          id: "live-brand-exp-pins", type: "circle", source: "live_brand_exp",
          paint: {
            "circle-radius": ["match", ["get", "kind"], "whitespace_target", 11, "planned_announced", 8.5, "recent_opening", 7.5, 5],
            "circle-color": ["match", ["get", "kind"], "whitespace_target", "#10b981", "planned_announced", "#f43f5e", "recent_opening", "#fbbf24", "#38bdf8"],
            "circle-opacity": ["match", ["get", "kind"], "whitespace_target", 0.55, 0.92],
            "circle-stroke-width": ["match", ["get", "kind"], "whitespace_target", 2.4, 1.5],
            "circle-stroke-color": ["match", ["get", "kind"], "whitespace_target", "#34d399", "#ffffff"],
          },
        },
        {
          id: "live-billboards-pins", type: "circle", source: "live_billboards", layout: { visibility: "none" },
          paint: {
            "circle-radius": ["match", ["get", "kind"], "digital", 8, "eligible_new", 6.5, 5.5],
            "circle-color": ["match", ["get", "kind"], "digital", "#f43f5e", "eligible_new", "#10b981", "#fbbf24"],
            "circle-stroke-width": 1.6,
            "circle-stroke-color": "#ffffff",
            "circle-opacity": 0.92,
          },
        },
        {
          id: "live-cell-towers-pins", type: "circle", source: "live_cell_towers", layout: { visibility: "none" },
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["coalesce", ["get", "h_ft"], 120], 60, 5, 180, 7.5, 350, 10],
            "circle-color": ["case", ["==", ["get", "fee_owned"], true], "#64748b", "#06b6d4"],
            "circle-stroke-width": 1.6,
            "circle-stroke-color": "#ffffff",
            "circle-opacity": 0.92,
          },
        },
        {
          id: "live-growth-pipe-pins", type: "circle", source: "live_growth_pipe", layout: { visibility: "none" },
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["coalesce", ["get", "units"], ["get", "est_jobs"], 15], 10, 5.5, 100, 8, 300, 11.5],
            "circle-color": ["match", ["get", "pillar"],
              "residential_neighborhood", "#10b981",
              "industrial_jobs", "#6366f1",
              "commercial_jobs", "#3b82f6",
              "retail_gravity", "#f59e0b",
              "mixed_use", "#ec4899",
              "#38bdf8"
            ],
            "circle-stroke-width": 1.6,
            "circle-stroke-color": "#ffffff",
            "circle-opacity": 0.92,
          },
        },
        {
          id: "live-warn-pins", type: "circle", source: "live_warn", layout: { visibility: "none" },
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["coalesce", ["get", "workers_affected"], 50], 25, 6, 150, 9, 400, 13],
            "circle-color": "#dc2626",
            "circle-stroke-width": 2,
            "circle-stroke-color": "#fef2f2",
            "circle-opacity": 0.92,
          },
        },
        {
          id: "live-substations-pins", type: "circle", source: "live_substations", layout: { visibility: "none" },
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["coalesce", ["get", "max_kv"], 69], 69, 4.5, 161, 6.5, 230, 8.5, 500, 11],
            "circle-color": "#facc15",
            "circle-stroke-width": 1.4,
            "circle-stroke-color": "#06080c",
            "circle-opacity": 0.9,
          },
        },
        {
          id: "live-tx-lines-stroke", type: "line", source: "live_tx_lines", layout: { visibility: "none" },
          paint: {
            "line-color": [
              "case",
              [">=", ["coalesce", ["get", "voltage_kv"], 0], 230], "#ef4444",
              [">=", ["coalesce", ["get", "voltage_kv"], 0], 100], "#f97316",
              "#facc15",
            ],
            "line-width": [
              "interpolate", ["linear"], ["coalesce", ["get", "voltage_kv"], 69],
              69, 1.5, 161, 2.2, 230, 3.0, 500, 4.2,
            ],
            "line-opacity": 0.85,
          },
        },
        {
          id: "live-ev-chargers-pins", type: "circle", source: "live_ev_chargers", layout: { visibility: "none" },
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["coalesce", ["get", "dc_fast_count"], 0], 0, 3.5, 2, 5.5, 8, 7.5, 16, 10],
            "circle-color": ["case", [">", ["coalesce", ["get", "dc_fast_count"], 0], 0], "#22d3ee", "#34d399"],
            "circle-stroke-width": 1.3,
            "circle-stroke-color": "#06080c",
            "circle-opacity": 0.92,
          },
        },
        {
          id: "live-power-gen-pins", type: "circle", source: "live_power_gen", layout: { visibility: "none" },
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["coalesce", ["get", "total_mw"], 5], 1, 4.5, 25, 6.5, 100, 9.5, 500, 13],
            "circle-color": [
              "case",
              ["==", ["get", "lifecycle_stage"], "planned"], "#e879f9",
              "#a855f7",
            ],
            "circle-stroke-width": ["case", ["==", ["get", "lifecycle_stage"], "planned"], 2, 1.2],
            "circle-stroke-color": ["case", ["==", ["get", "lifecycle_stage"], "planned"], "#ffffff", "#06080c"],
            "circle-opacity": 0.9,
          },
        },
        {
          id: "live-hud-housing-pins", type: "circle", source: "live_hud_housing", layout: { visibility: "none" },
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["coalesce", ["get", "assisted_units"], 20], 10, 4.5, 80, 6.5, 250, 9.5],
            "circle-color": ["case", ["==", ["get", "program_type"], "public_housing_dev"], "#e11d48", "#fb7185"],
            "circle-stroke-width": 1.4, "circle-stroke-color": "#06080c", "circle-opacity": 0.9,
          },
        },
        {
          id: "live-social-fac-pins", type: "circle", source: "live_social_fac", layout: { visibility: "none" },
          paint: {
            "circle-radius": 5.5,
            "circle-color": ["match", ["get", "facility_category"],
              "homeless_shelter", "#f43f5e",
              "opioid_otp_clinic", "#e11d48",
              "food_bank_kitchen", "#34d399",
              "correctional_facility", "#991b1b",
              "outpatient_counseling", "#94a3b8",
              "#f59e0b",
            ],
            "circle-stroke-width": 1.3, "circle-stroke-color": "#06080c", "circle-opacity": 0.9,
          },
        },
        {
          id: "live-np-land-pins", type: "circle", source: "live_np_land", layout: { visibility: "none" },
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["coalesce", ["get", "assessed_total"], 500000], 500000, 5, 2000000, 7.5, 10000000, 10.5],
            "circle-color": "#eab308", "circle-stroke-width": 1.8, "circle-stroke-color": "#ffffff", "circle-opacity": 0.92,
          },
        },
        {
          id: "live-transit-pins", type: "circle", source: "live_transit", layout: { visibility: "none" },
          paint: {
            "circle-radius": ["case", ["==", ["get", "mode"], "light_rail"], 7, 5.5],
            "circle-color": ["case", ["==", ["get", "mode"], "light_rail"], "#38bdf8", "#facc15"],
            "circle-stroke-width": 2, "circle-stroke-color": "#ffffff", "circle-opacity": 0.95,
          },
        },
        {
          id: "live-epa-tri-pins", type: "circle", source: "live_epa_tri", layout: { visibility: "none" },
          paint: {
            "circle-radius": 5.5, "circle-color": "#ef4444", "circle-stroke-width": 1.5, "circle-stroke-color": "#fef2f2", "circle-opacity": 0.88,
          },
        },
        {
          id: "live-311-blight-pins", type: "circle", source: "live_311_blight", layout: { visibility: "none" },
          paint: {
            "circle-radius": 4,
            "circle-color": ["match", ["get", "signal_category"],
              "encampment_homeless", "#f43f5e",
              "new_build_movein", "#10b981",
              "substandard_housing", "#fb923c",
              "zoning_complaint", "#facc15",
              "#c084fc",
            ],
            "circle-stroke-width": 0.8, "circle-stroke-color": "#06080c", "circle-opacity": 0.82,
          },
        },
        {
          id: "live-retail-qual-pins", type: "circle", source: "live_retail_qual", layout: { visibility: "none" },
          paint: {
            "circle-radius": ["match", ["get", "tier"], "affluent_anchor", 6.5, "subprime_distress", 5.5, "emerging_gentrifying", 5.5, 4.2],
            "circle-color": ["match", ["get", "tier"],
              "affluent_anchor", "#10b981",
              "emerging_gentrifying", "#22d3ee",
              "service_strip", "#f59e0b",
              "#e11d48",
            ],
            "circle-stroke-width": 1.3, "circle-stroke-color": "#06080c", "circle-opacity": 0.9,
          },
        },
        {
          id: "live-corp-pins", type: "circle", source: "live_corp", layout: { visibility: "none" },
          paint: {
            "circle-radius": 5.5,
            "circle-color": ["match", ["get", "category"],
              "sfr_pe_landlord", "#f43f5e",
              "homebuilder_landbank", "#fb923c",
              "retail_qsr_expansion", "#34d399",
              "self_storage_reit", "#38bdf8",
              "carwash_rollup", "#22d3ee",
              "#c084fc"
            ],
            "circle-stroke-width": 1.3,
            "circle-stroke-color": "#06080c",
          },
        },
        {
          id: "live-projects-pins", type: "circle", source: "live_projects", layout: { visibility: "none" },
          paint: { "circle-radius": 6, "circle-color": "#fb923c", "circle-stroke-width": 1.4, "circle-stroke-color": "#06080c" },
        },
        {
          id: "live-sales-pins", type: "circle", source: "live_sales", layout: { visibility: "none" },
          paint: { "circle-radius": 5.5, "circle-color": "#60a5fa", "circle-stroke-width": 1.2, "circle-stroke-color": "#06080c" },
        },
        {
          id: "live-listings-pins", type: "circle", source: "live_listings",
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["zoom"], 9, 4.5, 14, 7.5],
            "circle-color": [
              "match", ["get", "asset_class"],
              "industrial", "#a855f7",
              "commercial", "#f59e0b",
              "retail", "#f59e0b",
              "office", "#fb923c",
              "mixed_use", "#14b8a6",
              "multifamily", "#38bdf8",
              "land", "#eab308",
              "residential", "#2dd4bf",
              "#2dd4bf",
            ],
            "circle-stroke-width": 1.5,
            "circle-stroke-color": "#06080c",
          },
        },
        {
          id: "live-hdo-fill", type: "fill", source: "live_hdo", layout: { visibility: "none" },
          paint: { "fill-color": "#c084fc", "fill-opacity": 0.16 },
        },
        {
          id: "live-hdo-line", type: "line", source: "live_hdo", layout: { visibility: "none" },
          paint: { "line-color": "#d8b4fe", "line-width": 2.2, "line-dasharray": [3, 2] },
        },
        {
          id: "live-rentals-pins", type: "circle", source: "live_rentals", layout: { visibility: "none" },
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["zoom"], 10, 4.5, 14, 7.0],
            "circle-color": [
              "match", ["get", "ptype"],
              "sfr", "#2dd4bf",
              "townhouse", "#38bdf8",
              "condo", "#38bdf8",
              "duplex_mf", "#a78bfa",
              "apartment", "#a78bfa",
              "#2dd4bf",
            ],
            "circle-stroke-width": ["case", [">", ["coalesce", ["get", "cuts"], 0], 0], 2.2, 1.4],
            "circle-stroke-color": ["case", [">", ["coalesce", ["get", "cuts"], 0], 0], "#fb7185", "#06080c"],
          },
        },
        {
          id: "live-tax-delq-pins", type: "circle", source: "live_tax_delq", layout: { visibility: "none" },
          paint: {
            "circle-radius": ["match", ["get", "status"], "tax_foreclosure", 7.5, 5.5],
            "circle-color": ["match", ["get", "status"], "tax_foreclosure", "#e11d48", "#fb7185"],
            "circle-stroke-width": 1.6,
            "circle-stroke-color": "#fff",
          },
        },
        {
          id: "live-carwashes-pins", type: "circle", source: "live_carwashes",
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["zoom"], 8, 4.5, 14, 7.5],
            "circle-color": ["match", ["get", "status"], "active", "#10b981", "non_operating", "#f59e0b", "future_planned", "#a78bfa", "#38bdf8"],
            "circle-stroke-width": 1.6,
            "circle-stroke-color": "#06080c",
          },
        },
        {
          id: "search-results-pins", type: "circle", source: "search_results",
          paint: { "circle-radius": 6.5, "circle-color": "#38bdf8", "circle-stroke-width": 1.8, "circle-stroke-color": "#fff" },
        },

        // 8. Deal Stage Foreground Markers (Comps, Rivals, Sister Portfolio)
        {
          id: "ctx-rivals-pins", type: "circle", source: "ctx_rivals",
          paint: {
            "circle-radius": 7.5,
            "circle-color": ["match", ["get", "status"], "active", "#10b981", "non_operating", "#f59e0b", "#a78bfa"],
            "circle-stroke-width": 2,
            "circle-stroke-color": "#fff",
          },
        },
        {
          id: "ctx-comps-pins", type: "circle", source: "ctx_comps",
          paint: { "circle-radius": 7, "circle-color": "#fb7185", "circle-stroke-width": 2, "circle-stroke-color": "#fff" },
        },
        {
          id: "ctx-portfolio-pins", type: "circle", source: "ctx_portfolio_pins",
          paint: { "circle-radius": 8, "circle-color": "#fbbf24", "circle-stroke-width": 2, "circle-stroke-color": "#06080c" },
        },

        // 9. Promoted AI Radar Deals (Top-most glowing halos!)
        {
          id: "live-ai-deals-halo", type: "circle", source: "live_ai_deals",
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["coalesce", ["get", "score"], 0.3], 0.1, 12, 0.7, 18],
            "circle-color": ["match", ["get", "decision"], "approved", "#10b981", "watching", "#818cf8", "#f59e0b"],
            "circle-opacity": 0.28,
          },
        },
        {
          id: "live-ai-deals-pins", type: "circle", source: "live_ai_deals",
          paint: {
            "circle-radius": 7.5,
            "circle-color": ["match", ["get", "decision"], "approved", "#10b981", "watching", "#6366f1", "#f59e0b"],
            "circle-stroke-width": 2.2,
            "circle-stroke-color": "#ffffff",
          },
        },
        // 10. Crisp On-Map Parcel Labels (QSRs, Schools, Gov Buildings, Retail/Gas, Car Washes, Storage, Medical, Banks)
        {
          id: "live-parcel-labels",
          type: "symbol",
          source: "live_parcel_labels",
          minzoom: 12.5,
          layout: {
            "text-field": ["get", "lbl"],
            "text-font": ["Noto Sans Medium"],
            "text-size": ["interpolate", ["linear"], ["zoom"], 12.5, 10, 15, 11.5, 17.5, 13],
            "text-max-width": 11,
            "text-padding": 3,
            "text-allow-overlap": false,
            "symbol-sort-key": ["match", ["get", "ltype"],
              "qsr_food", 1, "school_edu", 2, "gov_building", 3, "car_wash", 4,
              "self_storage", 5, "medical", 6, "retail_gas", 7, "bank", 8,
              "park_rec", 9, "multifamily", 10, "worship", 11, 15
            ],
          },
          paint: {
            "text-color": ["match", ["get", "ltype"],
              "qsr_food", "#fcd34d",
              "school_edu", "#f9a8d4",
              "gov_building", "#fca5a5",
              "retail_gas", "#7dd3fc",
              "car_wash", "#5eead4",
              "self_storage", "#c4b5fd",
              "bank", "#fde047",
              "medical", "#6ee7b7",
              "park_rec", "#bef264",
              "worship", "#f5d0fe",
              "multifamily", "#fdba74",
              "industrial_auto", "#d8b4fe",
              "#e2e8f0"
            ],
            "text-halo-color": "#06080c",
            "text-halo-width": 1.6,
            "text-halo-blur": 0.4,
          },
        },
      ],
    },
  });

  map.addControl(new maplibregl.NavigationControl({ showCompass: true }), "bottom-right");

  function syncMapPadding() {
    map.easeTo({
      padding: {
        left: state.railOpen ? 416 : 24,
        right: state.workbenchOpen ? 496 : 24,
        top: 24,
        bottom: 76,
      },
      duration: 240,
    });
  }

  function flySmart(lon, lat, zoom = 16.5) {
    if (lon == null || lat == null) return;
    map.flyTo({
      center: [Number(lon), Number(lat)],
      zoom,
      padding: {
        left: state.railOpen ? 416 : 24,
        right: state.workbenchOpen ? 496 : 24,
        top: 24,
        bottom: 76,
      },
      duration: 700,
    });
  }

  // === Basemap & Parcel Paint Modes ===
  function setBasemap(mode) {
    state.basemap = mode;
    $("base-dark").classList.toggle("active", mode === "dark");
    if ($("base-streets")) $("base-streets").classList.toggle("active", mode === "streets");
    $("base-sat").classList.toggle("active", mode === "sat");
    map.setLayoutProperty("carto-dark-base", "visibility", mode === "dark" ? "visible" : "none");
    map.setLayoutProperty("carto-dark-labels", "visibility", mode === "dark" ? "visible" : "none");
    map.setLayoutProperty("esri-streets-base", "visibility", mode === "streets" ? "visible" : "none");
    map.setLayoutProperty("esri-sat-base", "visibility", mode === "sat" ? "visible" : "none");
    map.setLayoutProperty("esri-sat-labels", "visibility", mode === "sat" ? "visible" : "none");
    map.setPaintProperty("live-line", "line-color", mode === "dark" ? "rgba(148,163,184,0.38)" : mode === "streets" ? "rgba(15,23,42,0.45)" : "rgba(255,255,255,0.55)");
  }

  function applyParcelColorMode(mode) {
    state.parcelColorMode = mode;
    const leg = $("landuse-legend");
    if (leg) leg.style.display = mode === "landuse" ? "flex" : "none";
    const sfhaExpr = ["in", ["get", "flood"], ["literal", ["A", "AE", "AH", "AO", "VE", "AR"]]];
    if (mode === "landuse") {
      map.setPaintProperty("live-fill", "fill-color", USE_CAT_FILL_EXPR);
      map.setPaintProperty("live-fill", "fill-opacity", ["interpolate", ["linear"], ["zoom"], 12, 0.34, 14, 0.28, 16, 0.24]);
    } else if (mode === "clean") {
      map.setPaintProperty("live-fill", "fill-color", "#38bdf8");
      map.setPaintProperty("live-fill", "fill-opacity", 0.06);
    } else if (mode === "owner") {
      map.setPaintProperty("live-fill", "fill-color", ["match", ["get", "otype"], "llc", "#10b981", "corp", "#a78bfa", "trust", "#38bdf8", "gov", "#ef4444", "hoa", "#eab308", "#475569"]);
      map.setPaintProperty("live-fill", "fill-opacity", ["interpolate", ["linear"], ["zoom"], 12, 0.34, 14, 0.28, 16, 0.24]);
    } else if (mode === "flood") {
      map.setPaintProperty("live-fill", "fill-color", ["case", sfhaExpr, "#f59e0b", "#1e293b"]);
      map.setPaintProperty("live-fill", "fill-opacity", ["case", sfhaExpr, 0.42, 0.04]);
    } else if (mode === "value") {
      map.setPaintProperty("live-fill", "fill-color", ["interpolate", ["linear"], ["coalesce", ["get", "val"], 0], 0, "#1e293b", 350000, "#0284c7", 1500000, "#10b981", 5000000, "#f59e0b"]);
      map.setPaintProperty("live-fill", "fill-opacity", ["interpolate", ["linear"], ["zoom"], 12, 0.36, 15, 0.28]);
    }
  }

  // === Choropleth Lens System (Zero Forced Camera Hijack!) ===
  const LENS_CONFIG = {
    none: { lbl: "None" },
    traffic: {
      lbl: "Traffic",
      title: "NCDOT Traffic Stations (AADT VPD)",
      grad: "linear-gradient(90deg, #334155, #0284c7, #06b6d4, #f59e0b, #f43f5e)",
      ticks: ["<5k", "15k", "30k", "55k+ VPD"],
    },
    income: {
      lbl: "Income",
      title: "ACS Median Household Income (Tract)",
      grad: "linear-gradient(90deg, #4c0519, #b45309, #10b981, #06b6d4)",
      ticks: ["$30k", "$65k", "$110k", "$160k+"],
    },
    growth: {
      lbl: "Growth",
      title: "4-Year County Population Growth",
      grad: "linear-gradient(90deg, #be123c, #334155, #0ea5e9, #10b981)",
      ticks: ["-4%", "0%", "+4%", "+12%+"],
      countyLevel: true,
    },
    crime: {
      lbl: "Crime",
      title: "County Violent Crime (per 100k)",
      grad: "linear-gradient(90deg, #1e293b, #92400e, #d97706, #dc2626)",
      ticks: ["Low", "250", "450", "650+"],
      countyLevel: true,
    },
    politics: {
      lbl: "Politics",
      title: "2024 Presidential Margin (D ↔ R)",
      grad: "linear-gradient(90deg, #1d4ed8, #334155, #b91c1c)",
      ticks: ["D+30%", "Even", "R+30%"],
      countyLevel: true,
    },
    fema: {
      lbl: "FEMA/OZ",
      title: "Opportunity Zones & FEMA Risk",
      grad: "linear-gradient(90deg, #1e293b, #10b981, #a78bfa, #f59e0b)",
      ticks: ["Base", "OZ", "QCT", "High Risk"],
    },
    broadband: {
      lbl: "Fiber/Net",
      title: "NC Fiber & Broadband Coverage (FCC BDC v8)",
      grad: "linear-gradient(90deg, #be123c, #d97706, #0ea5e9, #10b981)",
      ticks: ["Unserved", "Cable/5G", "50% Fiber", "90%+ Fiber"],
    },
    power_rates: {
      lbl: "Power/Rates",
      title: "NC Electric Utilities & Commercial Rates (EIA-861)",
      grad: "linear-gradient(90deg, #10b981, #0ea5e9, #f59e0b, #e11d48)",
      ticks: ["<9¢ Cheap", "10¢ Com", "12¢ Com", "14¢+ High"],
    },
    public_assistance: {
      lbl: "SNAP/Sec8",
      title: "Public Assistance, SNAP & Section 8 Intensity (HUD + ACS)",
      grad: "linear-gradient(90deg, #0f766e, #38bdf8, #f59e0b, #e11d48)",
      ticks: ["Low (<5% SNAP)", "Moderate", "Elevated", "High (25%+ SNAP)"],
    },
    retail_quality: {
      lbl: "Retail Tier",
      title: "NC Retail Tenant Quality (Pawn/Vape/Payday vs Prime Anchors)",
      grad: "linear-gradient(90deg, #be123c, #f59e0b, #38bdf8, #10b981)",
      ticks: ["D Subprime", "C Value Strip", "B Balanced", "A/A+ Prime NNN"],
    },
  };

  async function setLens(lens) {
    state.activeLens = lens;
    const cfg = LENS_CONFIG[lens] || LENS_CONFIG.none;
    $("lens-active-lbl").textContent = cfg.lbl;
    $("btn-lens-pop").classList.toggle("on", lens !== "none");
    document.querySelectorAll("#lens-buttons .lens-btn").forEach((b) => b.classList.toggle("active", b.dataset.lens === lens));

    map.setLayoutProperty("ov-county-fill", "visibility", "none");
    map.setLayoutProperty("ov-county-line", "visibility", "none");
    map.setLayoutProperty("ov-tract-fill", "visibility", "none");
    map.setLayoutProperty("ov-tract-line", "visibility", "none");
    map.setLayoutProperty("ov-traffic-dots", "visibility", "none");
    $("lens-readout").style.display = "none";

    const lbox = $("lens-legend-box");
    if (lens === "none") {
      lbox.style.display = "none";
      applyParcelColorMode(state.parcelColorMode || "landuse");
      return;
    }
    lbox.style.display = "block";
    $("lens-legend-title").textContent = cfg.title;
    $("lens-grad").style.background = cfg.grad;
    $("lens-ticks").innerHTML = cfg.ticks.map((t) => `<span>${t}</span>`).join("");
    $("lens-zoom-tip").style.display = cfg.countyLevel && map.getZoom() > 10.5 ? "block" : "none";

    if (lens === "traffic") {
      applyParcelColorMode(state.parcelColorMode || "landuse");
      map.setLayoutProperty("ov-traffic-dots", "visibility", "visible");
      await refreshTrafficOverlay();
      return;
    }

    // Subtly dim parcel fills while a polygon choropleth lens is active so the lens color stands out clearly
    map.setPaintProperty("live-fill", "fill-opacity", 0.06);

    const st = $("global-state").value || "37";
    if (lens === "politics" || lens === "crime" || lens === "growth") {
      state.overlayCache.countyByState = state.overlayCache.countyByState || {};
      if (!state.overlayCache.countyByState[st]) {
        const res = await fetch(`/api/map/counties?state_fips=${encodeURIComponent(st)}`);
        if (res.ok) state.overlayCache.countyByState[st] = await res.json();
      }
      if (state.overlayCache.countyByState[st]) map.getSource("ov_county").setData(state.overlayCache.countyByState[st]);
      map.setLayoutProperty("ov-county-fill", "visibility", "visible");
      map.setLayoutProperty("ov-county-line", "visibility", "visible");
      map.setPaintProperty("ov-county-fill", "fill-opacity", state.lensOpacity);

      if (lens === "politics") {
        // pres_margin_r_minus_d: negative = Democrat (blue), positive = Republican (red)
        map.setPaintProperty("ov-county-fill", "fill-color", [
          "case", ["==", ["get", "pres_margin_r_minus_d"], null], "#1e293b",
          ["interpolate", ["linear"], ["get", "pres_margin_r_minus_d"], -35, "#1d4ed8", -10, "#2563eb", 0, "#334155", 10, "#dc2626", 35, "#b91c1c"],
        ]);
      } else if (lens === "crime") {
        map.setPaintProperty("ov-county-fill", "fill-color", [
          "case", ["==", ["get", "violent_crime_rate"], null], "#1e293b",
          ["interpolate", ["linear"], ["get", "violent_crime_rate"], 100, "#1e293b", 280, "#92400e", 450, "#d97706", 680, "#dc2626"],
        ]);
      } else {
        map.setPaintProperty("ov-county-fill", "fill-color", [
          "case", ["==", ["get", "pop_growth_4y_pct"], null], "#1e293b",
          ["interpolate", ["linear"], ["get", "pop_growth_4y_pct"], -4, "#be123c", 0, "#334155", 4, "#0ea5e9", 12, "#10b981"],
        ]);
      }
      if (map.getZoom() > 10.5) {
        showToast(`${cfg.title} is county-level — zoom out to compare counties`, "accent");
      }
    } else if (lens === "income" || lens === "fema" || lens === "broadband" || lens === "power_rates" || lens === "public_assistance" || lens === "retail_quality") {
      map.setLayoutProperty("ov-tract-fill", "visibility", "visible");
      map.setLayoutProperty("ov-tract-line", "visibility", "visible");
      map.setPaintProperty("ov-tract-fill", "fill-opacity", state.lensOpacity);
      if (lens === "income") {
        map.setPaintProperty("ov-tract-fill", "fill-color", [
          "case", ["==", ["get", "median_household_income"], null], "#1e293b",
          ["interpolate", ["linear"], ["get", "median_household_income"], 30000, "#881337", 60000, "#b45309", 95000, "#10b981", 155000, "#06b6d4"],
        ]);
      } else if (lens === "broadband") {
        map.setPaintProperty("ov-tract-fill", "fill-color", [
          "case",
          [">=", ["coalesce", ["get", "pct_fiber"], 0], 75], "#10b981",
          [">=", ["coalesce", ["get", "pct_fiber"], 0], 35], "#06b6d4",
          [">=", ["coalesce", ["get", "pct_cable"], 0], 50], "#0ea5e9",
          [">=", ["coalesce", ["get", "pct_served"], 0], 60], "#d97706",
          "#be123c",
        ]);
      } else if (lens === "power_rates") {
        map.setPaintProperty("ov-tract-fill", "fill-color", [
          "case", ["==", ["get", "com_rate_cents_kwh"], null], "#334155",
          ["interpolate", ["linear"], ["get", "com_rate_cents_kwh"], 8.5, "#10b981", 10.5, "#0ea5e9", 12.2, "#f59e0b", 14.5, "#e11d48"],
        ]);
      } else if (lens === "public_assistance") {
        map.setPaintProperty("ov-tract-fill", "fill-color", [
          "case", ["==", ["get", "assistance_index"], null], "#1e293b",
          ["interpolate", ["linear"], ["get", "assistance_index"], 10, "#0f766e", 30, "#0284c7", 55, "#f59e0b", 80, "#e11d48"],
        ]);
      } else if (lens === "retail_quality") {
        map.setPaintProperty("ov-tract-fill", "fill-color", [
          "case", ["==", ["coalesce", ["get", "total_classified_pois"], 0], 0], "#1e293b",
          ["interpolate", ["linear"], ["coalesce", ["get", "retail_quality_score"], 50], 22, "#be123c", 40, "#f59e0b", 55, "#0ea5e9", 75, "#10b981"],
        ]);
      } else {
        map.setPaintProperty("ov-tract-fill", "fill-color", [
          "case", ["==", ["get", "is_opportunity_zone"], true], "#10b981", ["==", ["get", "is_lihtc_qct"], true], "#a78bfa",
          ["interpolate", ["linear"], ["coalesce", ["get", "nri_risk_score"], 20], 10, "#1e293b", 55, "#d97706", 85, "#e11d48"],
        ]);
      }
      await refreshTractOverlay();
    }
  }

  function currentBboxParam() {
    const b = map.getBounds();
    return `${b.getWest().toFixed(5)},${b.getSouth().toFixed(5)},${b.getEast().toFixed(5)},${b.getNorth().toFixed(5)}`;
  }

  async function refreshTrafficOverlay() {
    if (state.activeLens !== "traffic" || map.getZoom() < 8.5) return;
    const st = $("global-state").value || "37";
    const res = await fetch(`/api/map/traffic?bbox=${currentBboxParam()}&state_fips=${encodeURIComponent(st)}&limit=900`);
    if (res.ok) map.getSource("ov_traffic").setData(await res.json());
  }

  async function refreshTractOverlay() {
    if (state.activeLens === "power_rates") {
      if (!state.overlayCache.powerUtilities) {
        const res = await fetch("/api/map/power-utilities");
        if (res.ok) state.overlayCache.powerUtilities = await res.json();
      }
      if (state.overlayCache.powerUtilities) map.getSource("ov_tract").setData(state.overlayCache.powerUtilities);
      return;
    }
    if (state.activeLens === "public_assistance") {
      if (map.getZoom() < 7.0) return;
      const res = await fetch(`/api/map/public-assistance-tracts?bbox=${currentBboxParam()}&limit=800`);
      if (res.ok) map.getSource("ov_tract").setData(await res.json());
      return;
    }
    if (state.activeLens === "retail_quality") {
      if (map.getZoom() < 7.0) return;
      const res = await fetch(`/api/map/retail-quality-tracts?bbox=${currentBboxParam()}&limit=800`);
      if (res.ok) map.getSource("ov_tract").setData(await res.json());
      return;
    }
    if (state.activeLens === "broadband") {
      if (map.getZoom() < 6.5) return;
      const res = await fetch(`/api/map/broadband-hex?bbox=${currentBboxParam()}&limit=1500`);
      if (res.ok) map.getSource("ov_tract").setData(await res.json());
      return;
    }
    if ((state.activeLens !== "income" && state.activeLens !== "fema") || map.getZoom() < 7.5) return;
    const st = $("global-state").value || "37";
    const res = await fetch(`/api/map/tracts?bbox=${currentBboxParam()}&state_fips=${encodeURIComponent(st)}&limit=500`);
    if (res.ok) map.getSource("ov_tract").setData(await res.json());
  }

  // === Live Viewport Layers & Telemetry Strip ===
  const LAYER_META = {
    "lyr-parcel-labels": { label: "Labels", color: "#38bdf8" },
    "lyr-listings": { label: "Listings", color: "#f59e0b" },
    "lyr-ai-deals": { label: "AI Deals", color: "#f59e0b" },
    "lyr-carwashes": { label: "Car Washes", color: "#10b981" },
    "lyr-rentals": { label: "Rentals", color: "#2dd4bf" },
    "lyr-hdo": { label: "Historic HDO", color: "#c084fc" },
    "lyr-sales": { label: "Sales", color: "#60a5fa" },
    "lyr-tax-delq": { label: "Tax Delq", color: "#f43f5e" },
    "lyr-projects": { label: "Projects", color: "#fb923c" },
    "lyr-permits": { label: "Permits", color: "#e2e8f0" },
    "lyr-tenants": { label: "Tenants", color: "#f472b6" },
    "lyr-storage": { label: "Storage", color: "#818cf8" },
    "lyr-corp": { label: "PE/Corp", color: "#c084fc" },
    "lyr-gov": { label: "Gov Owned", color: "#3b82f6" },
    "lyr-billboards": { label: "Billboards", color: "#f43f5e" },
    "lyr-cell-towers": { label: "Cell Towers", color: "#06b6d4" },
    "lyr-substations": { label: "Substations", color: "#facc15" },
    "lyr-tx-lines": { label: "HV Lines", color: "#f97316" },
    "lyr-ev-chargers": { label: "EV Chargers", color: "#22d3ee" },
    "lyr-power-gen": { label: "Solar/BESS", color: "#c084fc" },
    "lyr-hud-housing": { label: "HUD/Sec8", color: "#fb7185" },
    "lyr-social-fac": { label: "Shelters/Soc", color: "#f59e0b" },
    "lyr-np-land": { label: "Church/NP Land", color: "#eab308" },
    "lyr-transit": { label: "LYNX Rail", color: "#38bdf8" },
    "lyr-epa-tri": { label: "EPA TRI", color: "#ef4444" },
    "lyr-311-blight": { label: "311 Signals", color: "#c084fc" },
    "lyr-retail-qual": { label: "Retail Tier", color: "#10b981" },
    "lyr-stip": { label: "NCDOT STIP", color: "#fb923c" },
    "lyr-fdic": { label: "FDIC Banks", color: "#eab308" },
    "lyr-growth-pipe": { label: "2-3yr Growth", color: "#10b981" },
    "lyr-opp-sig": { label: "Opp Signals", color: "#f97316" },
    "lyr-warn": { label: "WARN Layoffs", color: "#dc2626" },
    "lyr-lihtc": { label: "LIHTC", color: "#34d399" },
    "lyr-brownfields": { label: "Brownfields", color: "#a3e635" },
  };
  const ALL_LAYER_IDS = Object.keys(LAYER_META);

  function updateActiveLayerBadge() {
    const activeIds = ALL_LAYER_IDS.filter((i) => $(i) && $(i).checked);
    const totalActive = activeIds.length + (state.brandOverlayName ? 1 : 0);
    $("layers-active-cnt").textContent = String(totalActive);
    $("btn-quick-deals").classList.toggle("deals-on", $("lyr-ai-deals").checked);

    // Show sub-filter chips only when their parent layer is checked
    document.querySelectorAll("#layers-popover [data-subfor]").forEach((sub) => {
      const cb = $(sub.dataset.subfor);
      sub.style.display = cb && cb.checked ? "" : "none";
    });

    // Update per-group active counts inside collapsible sections
    document.querySelectorAll("#layers-popover details.layer-group").forEach((grp) => {
      const checkedCount = grp.querySelectorAll('input[type="checkbox"]:checked').length;
      const badge = grp.querySelector("[data-grp-cnt]");
      if (badge) {
        badge.textContent = String(checkedCount);
        badge.classList.toggle("zero", checkedCount === 0);
      }
    });

    // Render 1-click removable pills in the sticky Active Layers strip
    const strip = $("active-layers-strip");
    const clearBtn = $("btn-clear-all-layers");
    if (strip) {
      const pills = activeIds.map((id) => {
        const m = LAYER_META[id];
        return `<button type="button" class="active-pill" data-off-lyr="${id}" title="Hide ${esc(m.label)}"><span class="dot" style="background:${m.color};width:7px;height:7px;"></span><span>${esc(m.label)}</span><span class="x">×</span></button>`;
      });
      if (state.brandOverlayName) {
        pills.push(`<button type="button" class="active-pill" data-off-brand="1" title="Clear brand overlay"><span class="dot" style="background:#38bdf8;width:7px;height:7px;"></span><span>🚀 ${esc(state.brandOverlayName)}</span><span class="x">×</span></button>`);
      }
      strip.innerHTML = pills.length
        ? pills.join("")
        : `<span style="font-size:10.5px;color:var(--text-muted);">No dot overlays active (clean parcel map)</span>`;
      strip.querySelectorAll("[data-off-lyr]").forEach((btn) => {
        btn.onclick = (e) => {
          e.stopPropagation();
          const id = btn.dataset.offLyr;
          if ($(id)) $(id).checked = false;
          if (id === "lyr-corp") state.corpParentFilter = null;
          updateActiveLayerBadge();
          if (id === "lyr-ai-deals") refreshAiDealsLayer();
          else refreshViewportLayers();
        };
      });
      strip.querySelectorAll("[data-off-brand]").forEach((btn) => {
        btn.onclick = (e) => {
          e.stopPropagation();
          state.brandOverlayName = null;
          if (map.getSource("live_brand_exp")) map.getSource("live_brand_exp").setData(emptyFC());
          updateActiveLayerBadge();
        };
      });
    }
    if (clearBtn) clearBtn.style.display = totalActive > 0 ? "" : "none";
  }

  function updateTelemetryStrip() {
    const z = map.getZoom().toFixed(1);
    const parts = [`z${z}`];
    if (map.getZoom() >= 12.0) parts.push(`<b style="color:#34d399;">All parcels</b>`);
    else parts.push(`<span style="color:var(--accent);cursor:pointer;" onclick="window._pzilZoomParcels()">Zoom to parcels ↗</span>`);
    if ($("lyr-ai-deals").checked && state.layerCounts.aiDeals != null) parts.push(`<b>${state.layerCounts.aiDeals}</b> AI deals`);
    if ($("lyr-carwashes").checked && state.layerCounts.carwashes != null) parts.push(`<b>${state.layerCounts.carwashes}</b> washes`);
    if ($("lyr-listings").checked && state.layerCounts.listings != null) parts.push(`<b>${state.layerCounts.listings}</b> listings`);
    if ($("lyr-tax-delq").checked && state.layerCounts.taxDelq != null) parts.push(`<b style="color:var(--sem-bear-fg);">${state.layerCounts.taxDelq}</b> tax delq`);
    $("viewport-telemetry").innerHTML = parts.join(" · ");
  }
  window._pzilZoomParcels = () => map.easeTo({ zoom: 13.5, duration: 450 });

  async function refreshAiDealsLayer() {
    const on = $("lyr-ai-deals").checked;
    map.setLayoutProperty("live-ai-deals-halo", "visibility", on ? "visible" : "none");
    map.setLayoutProperty("live-ai-deals-pins", "visibility", on ? "visible" : "none");
    if (!on) {
      $("cnt-ai-deals").textContent = "0";
      return;
    }
    const res = await fetch("/api/map/ai-deals?decisions=pending,approved,watching&limit=200");
    if (res.ok) {
      const fc = await res.json();
      map.getSource("live_ai_deals").setData(fc);
      state.layerCounts.aiDeals = (fc.features || []).length;
      $("cnt-ai-deals").textContent = String(state.layerCounts.aiDeals);
    }
  }

  let fetchTimer = null;
  async function refreshViewportLayers() {
    const z = map.getZoom();
    const bbox = currentBboxParam();
    const st = $("global-state").value || "37";
    const jobs = [];

    // 1. Live PostGIS Parcels are streamed natively by parcels_mvt vector tiles (z12-z22, 100% coverage)

    // 2. Car Washes (z >= 7)
    const showCW = $("lyr-carwashes").checked && z >= 7;
    map.setLayoutProperty("live-carwashes-pins", "visibility", showCW ? "visible" : "none");
    if (showCW) {
      const cwSt = state.cwStatusFilter !== "all" ? `&lifecycle_status=${encodeURIComponent(state.cwStatusFilter)}` : "";
      const cwFmt = state.cwFormatFilter !== "all" ? `&wash_format=${encodeURIComponent(state.cwFormatFilter)}` : "";
      const cwVin = state.cwVintageFilter !== "all" ? `&vintage_cohort=${encodeURIComponent(state.cwVintageFilter)}` : "";
      jobs.push(
        fetch(`/api/map/car-washes?bbox=${bbox}&state_fips=${st}${cwSt}${cwFmt}${cwVin}&limit=500`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_carwashes").setData(fc);
            state.layerCounts.carwashes = (fc.features || []).length;
            $("cnt-carwashes").textContent = String(state.layerCounts.carwashes);
          })
          .catch(() => {})
      );
    } else {
      state.layerCounts.carwashes = 0;
      $("cnt-carwashes").textContent = "0";
    }

    // 3. Active Listings (z >= 9 for CRE/Industrial, z >= 10 for All)
    const minListZ = (state.listingClassFilter === "commercial" || state.listingClassFilter === "industrial" || state.listingClassFilter === "multifamily" || state.listingClassFilter === "cre") ? 8.0 : 10.0;
    const showList = $("lyr-listings").checked && z >= minListZ;
    map.setLayoutProperty("live-listings-pins", "visibility", showList ? "visible" : "none");
    if (showList) {
      const lp = new URLSearchParams({ bbox, state_fips: st, limit: "800" });
      if (state.listingClassFilter && state.listingClassFilter !== "all") lp.set("asset_class", state.listingClassFilter);
      if (state.listingTypeFilter && state.listingTypeFilter !== "all") lp.set("listing_type", state.listingTypeFilter);
      if (state.listingQualityFilter && state.listingQualityFilter !== "all") lp.set("quality_tier", state.listingQualityFilter);
      jobs.push(
        fetch(`/api/listings/geojson?${lp}`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_listings").setData(fc);
            state.layerCounts.listings = (fc.features || []).length;
            $("cnt-listings").textContent = String(state.layerCounts.listings);
          })
          .catch(() => {})
      );
    }

    // 3b. Live Rental Listings (z >= 9.5)
    const showRentals = $("lyr-rentals") && $("lyr-rentals").checked && z >= 9.5;
    if (map.getLayer("live-rentals-pins")) {
      map.setLayoutProperty("live-rentals-pins", "visibility", showRentals ? "visible" : "none");
    }
    if (showRentals) {
      const rp = new URLSearchParams({ bbox, state_fips: st, limit: "800" });
      if (state.rentalTypeFilter === "price_cut") rp.set("status", "price_cut");
      else if (state.rentalTypeFilter === "leased") rp.set("status", "leased");
      else if (state.rentalTypeFilter && state.rentalTypeFilter !== "all") rp.set("property_type", state.rentalTypeFilter);
      jobs.push(
        fetch(`/api/map/rentals?${rp}`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_rentals").setData(fc);
            state.layerCounts.rentals = (fc.features || []).length;
            if ($("cnt-rentals")) $("cnt-rentals").textContent = String(state.layerCounts.rentals);
          })
          .catch(() => {})
      );
    } else if ($("cnt-rentals")) {
      state.layerCounts.rentals = 0;
      $("cnt-rentals").textContent = "0";
    }

    // 3c. Local Historic Districts (HDO) overlay polygons
    const showHdo = $("lyr-hdo") && $("lyr-hdo").checked;
    if (map.getLayer("live-hdo-fill")) {
      map.setLayoutProperty("live-hdo-fill", "visibility", showHdo ? "visible" : "none");
      map.setLayoutProperty("live-hdo-line", "visibility", showHdo ? "visible" : "none");
    }
    if (showHdo) {
      if (!state.overlayCache.hdo) {
        jobs.push(
          fetch(`/api/map/historic-districts?state_fips=37`)
            .then((r) => (r.ok ? r.json() : emptyFC()))
            .then((fc) => {
              state.overlayCache.hdo = fc;
              map.getSource("live_hdo").setData(fc);
              if ($("cnt-hdo")) $("cnt-hdo").textContent = String((fc.features || []).length);
            })
            .catch(() => {})
        );
      } else {
        map.getSource("live_hdo").setData(state.overlayCache.hdo);
        if ($("cnt-hdo")) $("cnt-hdo").textContent = String((state.overlayCache.hdo.features || []).length);
      }
    } else if ($("cnt-hdo")) {
      $("cnt-hdo").textContent = "0";
    }

    // 4. Tax Delinquent / Foreclosures (z >= 9.5)
    const showTax = $("lyr-tax-delq").checked && z >= 9.5;
    map.setLayoutProperty("live-tax-delq-pins", "visibility", showTax ? "visible" : "none");
    if (showTax) {
      jobs.push(
        fetch(`/api/map/tax-delinquent?bbox=${bbox}&state_fips=37&limit=400`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_tax_delq").setData(fc);
            state.layerCounts.taxDelq = (fc.features || []).length;
            $("cnt-tax-delq").textContent = String(state.layerCounts.taxDelq);
          })
          .catch(() => {})
      );
    }

    // 5. Recent Sales (z >= 11.5)
    const showSales = $("lyr-sales").checked && z >= 11.5;
    map.setLayoutProperty("live-sales-pins", "visibility", showSales ? "visible" : "none");
    if (showSales) {
      jobs.push(
        fetch(`/api/map/sales?bbox=${bbox}&state_fips=${st}&days=730&limit=400`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_sales").setData(fc);
            $("cnt-sales").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    // 6. Planned Projects (z >= 10)
    const showProj = $("lyr-projects").checked && z >= 10;
    map.setLayoutProperty("live-projects-pins", "visibility", showProj ? "visible" : "none");
    if (showProj) {
      jobs.push(
        fetch(`/api/map/projects?bbox=${bbox}&state_fips=${st}&limit=400`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_projects").setData(fc);
            $("cnt-projects").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    // 7. Building Permits (z >= 12)
    const showPerm = $("lyr-permits").checked && z >= 12;
    map.setLayoutProperty("live-permits-pins", "visibility", showPerm ? "visible" : "none");
    if (showPerm) {
      jobs.push(
        fetch(`/api/map/permits?bbox=${bbox}&state_fips=${st}&days=730&limit=400`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_permits").setData(fc);
            $("cnt-permits").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    // 8. Parcel Tenants (z >= 11.5)
    const showTen = $("lyr-tenants").checked && z >= 11.5;
    map.setLayoutProperty("live-tenants-pins", "visibility", showTen ? "visible" : "none");
    if (showTen) {
      const q = ($("map-tenant-q").value || "").trim();
      const qP = q ? `&q=${encodeURIComponent(q)}` : "";
      jobs.push(
        fetch(`/api/map/tenants?bbox=${bbox}&state_fips=${st}${qP}&limit=400`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_tenants").setData(fc);
            $("cnt-tenants").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    // 9. FDIC Bank Branches (z >= 9)
    const showFdic = $("lyr-fdic") && $("lyr-fdic").checked && z >= 9;
    map.setLayoutProperty("live-fdic-pins", "visibility", showFdic ? "visible" : "none");
    if (showFdic) {
      jobs.push(
        fetch(`/api/map/fdic-branches?bbox=${bbox}&state_fips=${st}&limit=500`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_fdic").setData(fc);
            $("cnt-fdic").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    // 10. PE / Corporate Buyers (z >= 10)
    const showCorp = $("lyr-corp") && $("lyr-corp").checked && z >= 10;
    map.setLayoutProperty("live-corp-pins", "visibility", showCorp ? "visible" : "none");
    if (showCorp) {
      const cCat = state.corpCatFilter !== "all" ? `&category=${encodeURIComponent(state.corpCatFilter)}` : "";
      const cPar = state.corpParentFilter ? `&parent_code=${encodeURIComponent(state.corpParentFilter)}` : "";
      jobs.push(
        fetch(`/api/map/corporate-buyers?bbox=${bbox}&state_fips=${st}${cCat}${cPar}&limit=500`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_corp").setData(fc);
            $("cnt-corp").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    // 11. Self-Storage Facilities (z >= 8.5)
    const showStor = $("lyr-storage") && $("lyr-storage").checked && z >= 8.5;
    map.setLayoutProperty("live-storage-pins", "visibility", showStor ? "visible" : "none");
    if (showStor) {
      jobs.push(
        fetch(`/api/map/self-storage?bbox=${bbox}&state_fips=${st}&limit=500`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_storage").setData(fc);
            $("cnt-storage").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    // 12. HUD LIHTC Tax-Credit Multifamily (z >= 9)
    const showLihtc = $("lyr-lihtc") && $("lyr-lihtc").checked && z >= 9;
    map.setLayoutProperty("live-lihtc-pins", "visibility", showLihtc ? "visible" : "none");
    if (showLihtc) {
      jobs.push(
        fetch(`/api/map/hud-lihtc?bbox=${bbox}&limit=400`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_lihtc").setData(fc);
            $("cnt-lihtc").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    // 13. NCDOT 2026-2035 STIP Highway Projects (z >= 8.5)
    const showStip = $("lyr-stip") && $("lyr-stip").checked && z >= 8.5;
    map.setLayoutProperty("live-stip-pins", "visibility", showStip ? "visible" : "none");
    if (showStip) {
      jobs.push(
        fetch(`/api/map/ncdot-stip?bbox=${bbox}&limit=400`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_stip").setData(fc);
            $("cnt-stip").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    // 14. NC DEQ Brownfields (z >= 9)
    const showBf = $("lyr-brownfields") && $("lyr-brownfields").checked && z >= 9;
    map.setLayoutProperty("live-brownfields-pins", "visibility", showBf ? "visible" : "none");
    if (showBf) {
      jobs.push(
        fetch(`/api/map/brownfields?bbox=${bbox}&limit=400`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_brownfields").setData(fc);
            $("cnt-brownfields").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    // 15. Government-Owned Parcels (Federal / State / County / Municipal / Schools / Special / Tribal, z >= 9)
    const showGov = $("lyr-gov") && $("lyr-gov").checked && z >= 9;
    map.setLayoutProperty("live-gov-pins", "visibility", showGov ? "visible" : "none");
    if (showGov) {
      const gLev = state.govLevelFilter !== "all" ? `&gov_level=${encodeURIComponent(state.govLevelFilter)}` : "";
      jobs.push(
        fetch(`/api/map/gov-parcels?bbox=${bbox}&state_fips=${st}${gLev}&limit=600`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_gov").setData(fc);
            $("cnt-gov").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    // 16. On-Map Parcel Labels (QSRs, Schools, Gov Buildings, Retail/Gas, Car Washes, Storage, Medical, Banks, z >= 12.5)
    const showLbls = $("lyr-parcel-labels") && $("lyr-parcel-labels").checked && z >= 12.5;
    map.setLayoutProperty("live-parcel-labels", "visibility", showLbls ? "visible" : "none");
    if (showLbls) {
      const lType = state.labelTypeFilter !== "all" ? `&label_type=${encodeURIComponent(state.labelTypeFilter)}` : "";
      jobs.push(
        fetch(`/api/map/parcel-labels?bbox=${bbox}&state_fips=${st}${lType}&limit=500`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_parcel_labels").setData(fc);
            $("cnt-parcel-labels").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    } else if ($("cnt-parcel-labels")) {
      $("cnt-parcel-labels").textContent = "0";
    }

    // 17. Wave 4 Opportunity Signals (Heir/Estate, Excess-Land IOS, Covered-Land Teardown, DEQ UST/DSCA, z >= 10)
    const showOpp = $("lyr-opp-sig") && $("lyr-opp-sig").checked && z >= 10;
    map.setLayoutProperty("live-opp-sig-pins", "visibility", showOpp ? "visible" : "none");
    if (showOpp) {
      const oTag = state.oppSigFilter !== "all" ? `&tag=${encodeURIComponent(state.oppSigFilter)}` : "";
      jobs.push(
        fetch(`/api/map/opportunity-signals?bbox=${bbox}${oTag}&limit=500`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_opp_sig").setData(fc);
            $("cnt-opp-sig").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    // 18. NC Commerce WARN Act Closings & Layoffs (z >= 7)
    const showWarn = $("lyr-warn") && $("lyr-warn").checked && z >= 7;
    map.setLayoutProperty("live-warn-pins", "visibility", showWarn ? "visible" : "none");
    if (showWarn) {
      jobs.push(
        fetch(`/api/map/warn-notices?bbox=${bbox}&limit=200`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_warn").setData(fc);
            $("cnt-warn").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    // 19. HIFLD HV Electric Power Substations >=69kV (z >= 8.5)
    const showSub = $("lyr-substations") && $("lyr-substations").checked && z >= 8.5;
    map.setLayoutProperty("live-substations-pins", "visibility", showSub ? "visible" : "none");
    if (showSub) {
      jobs.push(
        fetch(`/api/map/substations?bbox=${bbox}&min_kv=69&limit=400`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_substations").setData(fc);
            $("cnt-substations").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    // 19b. HIFLD High-Voltage Transmission Lines 69-500kV (z >= 8.5)
    const showTx = $("lyr-tx-lines") && $("lyr-tx-lines").checked && z >= 8.5;
    map.setLayoutProperty("live-tx-lines-stroke", "visibility", showTx ? "visible" : "none");
    if (showTx) {
      jobs.push(
        fetch(`/api/map/transmission-lines?bbox=${bbox}&limit=1500`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_tx_lines").setData(fc);
            $("cnt-tx-lines").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    // 19c. USDOT BTS / NREL AFDC EV Charging Stations (z >= 8.5)
    const showEv = $("lyr-ev-chargers") && $("lyr-ev-chargers").checked && z >= 8.5;
    map.setLayoutProperty("live-ev-chargers-pins", "visibility", showEv ? "visible" : "none");
    if (showEv) {
      jobs.push(
        fetch(`/api/map/ev-chargers?bbox=${bbox}&limit=900`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_ev_chargers").setData(fc);
            $("cnt-ev-chargers").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    // 19d. EIA-860M Solar / BESS / Power Plants Operating & Planned (z >= 7.5)
    const showGen = $("lyr-power-gen") && $("lyr-power-gen").checked && z >= 7.5;
    map.setLayoutProperty("live-power-gen-pins", "visibility", showGen ? "visible" : "none");
    if (showGen) {
      jobs.push(
        fetch(`/api/map/power-generators?bbox=${bbox}&limit=700`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_power_gen").setData(fc);
            $("cnt-power-gen").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    // 19e. Schema 37 & 38 overlays (HUD Housing, Social Facilities, Land-Rich Non-Profits, LYNX Transit, EPA TRI, 311 Signals)
    const altOverlays = [
      ["lyr-hud-housing", "live-hud-housing-pins", "live_hud_housing", "cnt-hud-housing", `/api/map/hud-housing?bbox=${bbox}&limit=600`, 8.5],
      ["lyr-social-fac", "live-social-fac-pins", "live_social_fac", "cnt-social-fac", `/api/map/social-facilities?bbox=${bbox}&limit=700`, 8.5],
      ["lyr-np-land", "live-np-land-pins", "live_np_land", "cnt-np-land", `/api/map/nonprofit-land?bbox=${bbox}&limit=500`, 9.5],
      ["lyr-transit", "live-transit-pins", "live_transit", "cnt-transit", `/api/map/alt-microlocation?bbox=${bbox}&layer=transit&limit=400`, 8.5],
      ["lyr-epa-tri", "live-epa-tri-pins", "live_epa_tri", "cnt-epa-tri", `/api/map/alt-microlocation?bbox=${bbox}&layer=tri&limit=600`, 8.5],
      ["lyr-311-blight", "live-311-blight-pins", "live_311_blight", "cnt-311-blight", `/api/map/alt-microlocation?bbox=${bbox}&layer=blight311&limit=800`, 11.5],
      ["lyr-retail-qual", "live-retail-qual-pins", "live_retail_qual", "cnt-retail-qual", `/api/map/retail-quality-pois?bbox=${bbox}&limit=900`, 9.5],
    ];
    for (const [chkId, lyrId, srcId, cntId, epUrl, minZ] of altOverlays) {
      const on = $(chkId) && $(chkId).checked && z >= minZ;
      map.setLayoutProperty(lyrId, "visibility", on ? "visible" : "none");
      if (on) {
        jobs.push(
          fetch(epUrl)
            .then((r) => (r.ok ? r.json() : emptyFC()))
            .then((fc) => {
              map.getSource(srcId).setData(fc);
              $(cntId).textContent = String((fc.features || []).length);
            })
            .catch(() => {})
        );
      }
    }

    // 20. 2-3 Yr Growth Pipeline (New Neighborhoods, Commercial/Ind Job Creators, Retail Gravity, z >= 8.5)
    const showGp = $("lyr-growth-pipe") && $("lyr-growth-pipe").checked && z >= 8.5;
    map.setLayoutProperty("live-growth-pipe-pins", "visibility", showGp ? "visible" : "none");
    if (showGp) {
      const gp = state.growthPillarFilter !== "all" ? `&pillar=${encodeURIComponent(state.growthPillarFilter)}` : "";
      jobs.push(
        fetch(`/api/map/growth-pipeline?bbox=${bbox}${gp}&limit=500`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_growth_pipe").setData(fc);
            $("cnt-growth-pipe").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    // 21. NCDOT Billboards & New-Permit Eligible Sites (z >= 8.5)
    const showBb = $("lyr-billboards") && $("lyr-billboards").checked && z >= 8.5;
    map.setLayoutProperty("live-billboards-pins", "visibility", showBb ? "visible" : "none");
    if (showBb) {
      jobs.push(
        fetch(`/api/map/billboards?bbox=${bbox}&mode=${encodeURIComponent(state.billboardModeFilter)}&limit=600`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_billboards").setData(fc);
            $("cnt-billboards").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    // 22. FCC ASR Cellular Towers (z >= 8.5)
    const showCt = $("lyr-cell-towers") && $("lyr-cell-towers").checked && z >= 8.5;
    map.setLayoutProperty("live-cell-towers-pins", "visibility", showCt ? "visible" : "none");
    if (showCt) {
      jobs.push(
        fetch(`/api/map/cell-towers?bbox=${bbox}&filter_mode=${encodeURIComponent(state.towerModeFilter)}&limit=600`)
          .then((r) => (r.ok ? r.json() : emptyFC()))
          .then((fc) => {
            map.getSource("live_cell_towers").setData(fc);
            $("cnt-cell-towers").textContent = String((fc.features || []).length);
          })
          .catch(() => {})
      );
    }

    if (state.activeLens === "traffic") jobs.push(refreshTrafficOverlay());
    if (state.activeLens === "income" || state.activeLens === "fema" || state.activeLens === "broadband" || state.activeLens === "power_rates" || state.activeLens === "public_assistance" || state.activeLens === "retail_quality") jobs.push(refreshTractOverlay());

    await Promise.all(jobs);
    updateTelemetryStrip();
    if (state.activeLens !== "none" && LENS_CONFIG[state.activeLens]?.countyLevel) {
      $("lens-zoom-tip").style.display = z > 11 ? "block" : "none";
    }
  }

  // === Spatial Deal Stage ("Plot Parcel + 1/3/5mi Rings + Comps + Rivals + Sister Portfolio") ===
  function clearDealStage() {
    for (const s of ["ctx_selected", "ctx_rings", "ctx_comps", "ctx_comps_spider", "ctx_rivals", "ctx_portfolio_arcs", "ctx_portfolio_pins"]) {
      map.getSource(s).setData(emptyFC());
    }
    $("deal-stage-bar").classList.remove("open");
  }

  async function openBrandDeepDive(brandCode) {
    const out = $("explore-results");
    out.innerHTML = `<div style="color:var(--accent);font-size:12px;padding:12px;">Loading ${esc(brandCode)} expansion scorecard &amp; plotting NC map…</div>`;
    try {
      const [dRes, mRes] = await Promise.all([
        fetch(`/api/brands/${encodeURIComponent(brandCode)}`),
        fetch(`/api/map/brand-expansion?brand_code=${encodeURIComponent(brandCode)}`),
      ]);
      const data = await dRes.json();
      const fc = mRes.ok ? await mRes.json() : emptyFC();
      map.getSource("live_brand_exp").setData(fc);
      const p = data.profile;
      state.brandOverlayName = p.brand_name || brandCode;
      updateActiveLayerBadge();
      const planned = data.planned_and_recent || [];
      const ws = data.whitespace_predictions || [];

      // Fit NC view nicely to show full footprint + planned + white-space targets
      map.flyTo({ center: [-79.4, 35.55], zoom: 6.7, duration: 750 });
      showToast(`Plotted ${p.brand_name}: ${p.existing_nc_locations} existing (blue) · ${planned.length} planned/recent (red/gold) · ${ws.length} white-space targets (green)`, "bull");

      out.innerHTML = `
        <div style="padding:8px;">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
            <button type="button" id="btn-back-brands" class="btn-sm" style="background:rgba(148,163,184,0.14);border:1px solid var(--border-subtle);color:var(--text-primary);padding:4px 9px;border-radius:6px;cursor:pointer;font-size:11px;">← All 65 Brands</button>
            <button type="button" id="btn-clear-brand-map" class="btn-sm" style="background:rgba(244,63,94,0.12);border:1px solid rgba(244,63,94,0.35);color:#fda4af;padding:4px 8px;border-radius:6px;cursor:pointer;font-size:10.5px;">Clear Brand Pins</button>
          </div>
          <div class="wb-sec" style="margin-bottom:8px;border-color:var(--accent-border);">
            <h4>
              <span>🚀 ${esc(p.brand_name)}${p.ticker ? " (" + esc(p.ticker) + ")" : ""}</span>
              <span class="pill ${p.pace_vs_plan_status === "SURGING_AHEAD" ? "bull" : p.pace_vs_plan_status === "RAMPING_WHITE_SPACE" ? "planned" : "accent"}">${esc((p.saturation_tier || "").replace(/_/g, " "))}</span>
            </h4>
            <div class="chip-row" style="margin-bottom:6px;">
              <span class="pill accent num">${fmtNum(p.existing_nc_locations)} Existing NC (${p.counties_present} Co)</span>
              <span class="pill bull num">+${p.planned_announced_count} Planned · +${p.recent_additions_24m} Recent</span>
              <span class="pill planned num">Pace: ${p.pace_vs_plan_pct}% vs ${p.stated_annual_nc_target}/yr Plan</span>
            </div>
            <div style="font-size:11px;color:var(--text-primary);line-height:1.4;margin-bottom:5px;"><b>Growth Strategy:</b> ${esc(p.stated_growth_strategy)}</div>
            <div style="font-size:10.5px;color:var(--text-secondary);"><b>Prototype DNA:</b> ${esc(p.target_prototype_summary)} · <b>RE:</b> ${esc((p.re_structure || "").replace(/_/g, " "))} · <b>Target:</b> ${p.stated_annual_us_openings}/yr US (~${p.stated_annual_nc_target}/yr NC)</div>
          </div>

          <div class="wb-sec" style="margin-bottom:8px;border-color:var(--sem-bull-bd);">
            <h4><span>🎯 Top Predicted Likely Next NC Locations (${ws.length})</span></h4>
            ${ws.map((w) => `
              <div class="wb-row" style="padding:6px 0;">
                <div style="display:flex;justify-content:space-between;gap:6px;align-items:center;">
                  <a href="#" class="brand-ws-fly" data-lon="${w.lon ?? ""}" data-lat="${w.lat ?? ""}" style="color:var(--text-primary);font-weight:700;text-decoration:none;">${esc(w.city || w.zip5)} (${esc(w.zip5)}) ↗</a>
                  <span class="pill ${w.likelihood_score >= 78 ? "bull" : "accent"} num">${w.likelihood_score}/100</span>
                </div>
                <div class="num" style="font-size:10.5px;color:var(--text-secondary);margin-top:2px;">
                  ${esc((w.zip_forecast_tier || "").replace(/_/g, " "))} · +${fmtNum(w.est_new_residents_2_3yr)} est. res · Med Inc ${fmtUsd(w.baseline_med_income)} · ${fmtNum(w.max_corridor_vpd)} VPD${w.nearest_brand_store_mi != null ? " · " + w.nearest_brand_store_mi + "mi gap" : ""}
                </div>
                ${(w.peer_brands_present || []).length ? `<div style="font-size:10px;color:#7dd3fc;margin-top:2px;">Peers proven here: ${w.peer_brands_present.slice(0, 5).map(esc).join(", ")}</div>` : ""}
                ${(w.top_candidate_parcels_json || []).length ? `
                  <div style="margin-top:4px;padding-left:6px;border-left:2px solid #10b98166;">
                    ${w.top_candidate_parcels_json.slice(0, 2).map((cp) => `
                      <div style="font-size:10px;color:var(--text-muted);margin-top:2px;display:flex;justify-content:space-between;gap:4px;">
                        <a href="#" onclick="event.preventDefault();openParcelWorkbench('${esc(cp.canonical_id)}');" style="color:#6ee7b7;text-decoration:none;">📍 ${esc(cp.address || "Candidate Pad")} (${cp.acres || "?"}ac${cp.vpd ? " · " + fmtNum(cp.vpd) + " VPD" : ""}${cp.asking_price ? " · " + fmtUsd(cp.asking_price) : ""})</a>
                        ${cp.listing_url ? `<a href="${esc(cp.listing_url)}" target="_blank" rel="noopener noreferrer" style="color:var(--accent);white-space:nowrap;">Listing ↗</a>` : ""}
                      </div>
                    `).join("")}
                  </div>` : ""}
              </div>
            `).join("") || `<div style="font-size:11px;color:var(--text-muted);">Highly saturated across NC growth ZIPs.</div>`}
          </div>

          <div class="wb-sec" style="border-color:rgba(244,63,94,0.4);">
            <h4><span>🚧 Planned, Announced &amp; Recent NC Sites (${planned.length})</span></h4>
            ${planned.slice(0, 25).map((s) => `
              <div class="wb-row" style="padding:5px 0;">
                <div style="display:flex;justify-content:space-between;gap:6px;">
                  ${s.canonical_id
                    ? `<a href="#" onclick="event.preventDefault();openParcelWorkbench('${esc(s.canonical_id)}');" style="color:var(--text-primary);font-weight:600;text-decoration:none;">${esc(s.location_name || s.address || p.brand_name)} ↗</a>`
                    : `<b>${esc(s.location_name || s.address || p.brand_name)}</b>`}
                  <span class="pill ${s.status === "recent_opening" ? "planned" : "bear"}">${s.status === "recent_opening" ? "RECENT" : "PLANNED"}</span>
                </div>
                <div class="num" style="font-size:10.5px;color:var(--text-secondary);">
                  ${esc(s.address || "")}${s.city ? ", " + esc(s.city) : ""}${s.zip5 ? " " + esc(s.zip5) : ""}${s.event_date ? " · " + esc(s.event_date) : ""}${s.valuation ? " · " + fmtUsd(s.valuation) : ""}${s.vpd ? " · " + fmtNum(s.vpd) + " VPD" : ""}
                </div>
              </div>
            `).join("") || `<div style="font-size:11px;color:var(--text-muted);">No new permits/site plans filed yet in NC — watch top white-space targets above!</div>`}
          </div>
        </div>
      `;
      $("btn-back-brands").onclick = () => runExploreSearch();
      $("btn-clear-brand-map").onclick = () => { state.brandOverlayName = null; map.getSource("live_brand_exp").setData(emptyFC()); updateActiveLayerBadge(); showToast("Cleared brand map overlay", "accent"); };
      out.querySelectorAll(".brand-ws-fly").forEach((a) => {
        a.onclick = (e) => {
          e.preventDefault();
          if (a.dataset.lon && a.dataset.lat) map.flyTo({ center: [Number(a.dataset.lon), Number(a.dataset.lat)], zoom: 12.5, duration: 750 });
        };
      });
    } catch (err) {
      out.innerHTML = `<div style="color:var(--sem-bear-fg);font-size:12px;padding:12px;">Failed to load brand detail: ${esc(err.message)}</div>`;
    }
  }

  function renderDealStage() {
    const ap = state.activeParcel;
    if (!ap || !ap.dossier?.parcel) {
      clearDealStage();
      return;
    }
    const p = ap.dossier.parcel;
    const lon = Number(p.longitude);
    const lat = Number(p.latitude);
    if (isNaN(lon) || isNaN(lat)) return;

    // 1. Selected Parcel Glow Polygon (amber if dark car wash / tax delinquent / SBA distress, cyan otherwise)
    const isDistressed = Boolean(p.tax_delinquent_flag) || (ap.dossier.enrichment?.current_use_and_tenants?.carwash_status === "non_operating") || Boolean(ap.ownerNet?.cluster?.sba_chargeoff_flag);
    const glowColor = isDistressed ? "#f59e0b" : "#22d3ee";
    const lineColor = isDistressed ? "#fde68a" : "#a5f3fc";
    map.setPaintProperty("ctx-selected-glow", "line-color", glowColor);
    map.setPaintProperty("ctx-selected-fill", "fill-color", glowColor);
    map.setPaintProperty("ctx-selected-line", "line-color", lineColor);

    if (p.geom_geojson) {
      try {
        map.getSource("ctx_selected").setData({
          type: "FeatureCollection",
          features: [{ type: "Feature", geometry: JSON.parse(p.geom_geojson), properties: { cid: p.canonical_id } }],
        });
      } catch (_) {}
    }

    // 2. 1mi / 3mi / 5mi Geodesic Rings
    if (state.stageToggles.rings) {
      map.getSource("ctx_rings").setData({
        type: "FeatureCollection",
        features: [1, 3, 5].map((m) => ({
          type: "Feature",
          geometry: { type: "LineString", coordinates: makeCircleRing(lon, lat, m) },
          properties: { miles: m },
        })),
      });
    } else {
      map.getSource("ctx_rings").setData(emptyFC());
    }

    // 3. 2.5mi Arms-Length Sales Comps + Spider Lines
    const comps = (ap.comps || []).filter((c) => c.longitude != null && c.latitude != null);
    $("stg-comps-n").textContent = String(comps.length);
    if (state.stageToggles.comps && comps.length) {
      map.getSource("ctx_comps").setData({
        type: "FeatureCollection",
        features: comps.map((c, idx) => ({
          type: "Feature",
          geometry: { type: "Point", coordinates: [Number(c.longitude), Number(c.latitude)] },
          properties: {
            cid: c.canonical_id,
            idx: idx + 1,
            addr: c.situs_address || c.parcel_id,
            price: c.last_sale_price,
            dt: c.last_sale_date,
            dist: c.distance_miles,
          },
        })),
      });
      map.getSource("ctx_comps_spider").setData({
        type: "FeatureCollection",
        features: comps.map((c) => ({
          type: "Feature",
          geometry: { type: "LineString", coordinates: [[lon, lat], [Number(c.longitude), Number(c.latitude)]] },
          properties: {},
        })),
      });
    } else {
      map.getSource("ctx_comps").setData(emptyFC());
      map.getSource("ctx_comps_spider").setData(emptyFC());
    }

    // 4. Rival Car Washes in 5-Mile Trade Area (only for car wash / commercial / industrial / mixed-use / vacant parcels)
    const showCwStage = isCarwashRelevantParcel(p, ap.dossier?.enrichment, ap.dossier);
    if ($("stg-rivals")) $("stg-rivals").style.display = showCwStage ? "" : "none";
    const rivals = showCwStage ? (ap.rivals || []).filter((f) => f.properties?.cid !== p.canonical_id) : [];
    $("stg-rivals-n").textContent = String(rivals.length);
    map.getSource("ctx_rivals").setData(showCwStage && state.stageToggles.rivals ? { type: "FeatureCollection", features: rivals } : emptyFC());

    // 5. Sister-LLC Owner Portfolio Arcs & Pins
    const sisters = (ap.ownerNet?.sister_parcels || []).filter((sp) => sp.longitude != null && sp.latitude != null);
    $("stg-port-n").textContent = String(sisters.length);
    if (state.stageToggles.portfolio && sisters.length) {
      map.getSource("ctx_portfolio_pins").setData({
        type: "FeatureCollection",
        features: sisters.map((sp) => ({
          type: "Feature",
          geometry: { type: "Point", coordinates: [Number(sp.longitude), Number(sp.latitude)] },
          properties: {
            cid: sp.canonical_id,
            addr: sp.situs_address || sp.owner_name,
            city: sp.situs_city,
            owner: sp.owner_name,
            assessed: sp.assessed_total,
            cw: sp.carwash_status,
            asking: sp.active_asking_price,
          },
        })),
      });
      map.getSource("ctx_portfolio_arcs").setData({
        type: "FeatureCollection",
        features: sisters.map((sp) => ({
          type: "Feature",
          geometry: { type: "LineString", coordinates: makeArc(lon, lat, Number(sp.longitude), Number(sp.latitude)) },
          properties: {},
        })),
      });
    } else {
      map.getSource("ctx_portfolio_pins").setData(emptyFC());
      map.getSource("ctx_portfolio_arcs").setData(emptyFC());
    }

    $("stg-rings").classList.toggle("active-filter", state.stageToggles.rings);
    $("stg-comps").classList.toggle("active-filter", state.stageToggles.comps);
    $("stg-rivals").classList.toggle("active-filter", state.stageToggles.rivals);
    $("stg-portfolio").classList.toggle("active-filter", state.stageToggles.portfolio);
    $("deal-stage-bar").classList.add("open");
  }

  function fitTradeArea(miles = 3.2) {
    const p = state.activeParcel?.dossier?.parcel;
    if (!p || p.longitude == null || p.latitude == null) return;
    const ring = makeCircleRing(Number(p.longitude), Number(p.latitude), miles, 24);
    const bounds = ring.reduce((b, pt) => b.extend(pt), new maplibregl.LngLatBounds(ring[0], ring[0]));
    map.fitBounds(bounds, {
      padding: { top: 64, bottom: 112, left: state.railOpen ? 420 : 32, right: state.workbenchOpen ? 500 : 32 },
      duration: 650,
    });
  }

  function fitOwnerPortfolio() {
    const ap = state.activeParcel;
    if (!ap?.dossier?.parcel) return;
    state.stageToggles.portfolio = true;
    renderDealStage();
    const pts = [[Number(ap.dossier.parcel.longitude), Number(ap.dossier.parcel.latitude)]];
    for (const sp of ap.ownerNet?.sister_parcels || []) {
      if (sp.longitude != null && sp.latitude != null) pts.push([Number(sp.longitude), Number(sp.latitude)]);
    }
    if (pts.length < 2) {
      showToast("No geocoded sister parcels in this cluster", "accent");
      return;
    }
    const bounds = pts.reduce((b, pt) => b.extend(pt), new maplibregl.LngLatBounds(pts[0], pts[0]));
    map.fitBounds(bounds, {
      padding: { top: 80, bottom: 110, left: state.railOpen ? 420 : 40, right: state.workbenchOpen ? 500 : 40 },
      maxZoom: 15,
      duration: 750,
    });
    showToast(`Plotted ${pts.length - 1} sister-LLC parcels on map`, "bull");
  }

  // === Map Hover Popups & Click Handlers ===
  const activePopup = new maplibregl.Popup({ closeButton: false, closeOnClick: false, offset: 12 });

  function bindPin(layerId, htmlFn, clickable = true) {
    map.on("mouseenter", layerId, (e) => {
      map.getCanvas().style.cursor = "pointer";
      const f = e.features?.[0];
      if (!f) return;
      activePopup.setLngLat(e.lngLat).setHTML(htmlFn(f.properties || {})).addTo(map);
    });
    map.on("mouseleave", layerId, () => {
      map.getCanvas().style.cursor = "";
      activePopup.remove();
    });
    if (clickable) {
      map.on("click", layerId, (e) => {
        const f = e.features?.[0];
        const cid = f?.properties?.cid || f?.properties?.id;
        if (cid) openParcelWorkbench(cid);
      });
    }
  }

  let _mapBooted = false;
  function bootMapLayers() {
    if (_mapBooted) return;
    _mapBooted = true;
    try { syncMapPadding(); } catch (_) {}
    try { updateActiveLayerBadge(); } catch (_) {}
    refreshAiDealsLayer().catch(() => {});
    refreshViewportLayers().catch(() => {});

    // Deep link ?parcel=...
    const dp = new URLSearchParams(window.location.search).get("parcel");
    if (dp) openParcelWorkbench(dp);
  }

  // Boot Radar & Stats IMMEDIATELY (never block Deal Inbox on MapLibre tile/pmtiles load!)
  updateActiveLayerBadge();
  loadStats();
  loadAiOverview();

  map.on("style.load", bootMapLayers);
  map.on("load", bootMapLayers);
  setTimeout(() => {
    if (!_mapBooted && map.isStyleLoaded()) bootMapLayers();
  }, 1200);

  map.on("moveend", () => {
    clearTimeout(fetchTimer);
    fetchTimer = setTimeout(refreshViewportLayers, 210);
  });

  bindPin("live-ai-deals-pins", (p) => `
    <div style="display:flex;justify-content:space-between;gap:8px;align-items:center;">
      <b style="color:#fcd34d;">⚡ ${esc(ACTION_LABELS[p.action_type] || p.action_type)}</b>
      <span class="pill bull num">${Number(p.score || 0).toFixed(2)}</span>
    </div>
    <div style="font-weight:600;margin-top:3px;">${esc(p.headline || p.addr)}</div>
    <div class="num" style="font-size:11px;color:#94a3b8;margin-top:2px;">${esc(p.addr || "")}${p.city ? ", " + esc(p.city) : ""}${p.vpd ? " · " + fmtNum(p.vpd) + " VPD" : ""}${p.motivation ? " · Motiv " + Math.round(p.motivation) : ""}</div>
    <div style="font-size:10px;color:#64748b;margin-top:3px;">Click to open Deal Workbench →</div>
  `);

  bindPin("live-carwashes-pins", (p) => {
    const col = p.status === "non_operating" ? "#fcd34d" : p.status === "future_planned" ? "#ddd6fe" : "#6ee7b7";
    return `<b style="color:${col};">${esc((p.status || "").replace("_", " ").toUpperCase())}</b> ${fmtWashBadge(p.wash_format, p.is_touch_free)} ${fmtOpenedBadge(p.opened_year, p.opened_is_pre_2014, p.status)}<br/><b>${esc(p.brand || p.name || "Car Wash")}</b><br/>${esc(p.addr || "")}${p.city ? ", " + esc(p.city) : ""}${p.vpd ? `<br/><span class="num">${fmtNum(p.vpd)} VPD</span>` : ""}`;
  });

  const fmtQualityPill = (grade, score) => {
    if (!grade) return "";
    const cls = (grade === "A+" || grade === "A") ? "bull" : grade === "B" ? "accent" : "bear";
    return `<span class="pill ${cls} num" style="font-weight:700;">${esc(grade)}${score != null ? " " + score : ""}</span>`;
  };
  const pinnedListingPopup = new maplibregl.Popup({ closeButton: true, closeOnClick: true, offset: 14, maxWidth: "330px" });
  const fmtListingPopupHtml = (p, interactive = false) => {
    const col = LISTING_CLASS_COLORS[p.asset_class] || "#2dd4bf";
    const priceStr = p.price
      ? fmtUsdFull(p.price)
      : (p.lease_psf ? `$${Number(p.lease_psf).toFixed(2)}/sf${p.lease_type ? " " + esc(p.lease_type) : ""}` : "Call for Price");
    const ltypeLbl = (p.listing_type || "for_sale").replace(/_/g, " ").toUpperCase();
    const specs = [
      p.property_type || p.asset_class,
      p.sqft ? `${fmtNum(p.sqft)} sf` : "",
      p.cap_rate ? `${p.cap_rate}% Cap` : "",
      p.dom != null ? `${p.dom} DOM` : "",
    ].filter(Boolean).join(" · ");
    const infraBadges = [
      p.has_tower ? "📡 Cell Tower" : "",
      p.has_bb ? "🪧 Billboard" : (p.bb_elig ? "🪧 Billboard Eligible" : ""),
      p.passive_mo ? `~$${fmtNum(p.passive_mo)}/mo passive` : "",
    ].filter(Boolean).join(" · ");
    const actions = interactive
      ? `<div style="display:flex;gap:6px;margin-top:7px;padding-top:6px;border-top:1px solid rgba(148,163,184,0.2);">
          ${p.url ? `<a href="${esc(p.url)}" target="_blank" rel="noopener noreferrer" class="btn-sm" style="flex:1;text-align:center;text-decoration:none;background:rgba(56,189,248,0.18);border:1px solid rgba(56,189,248,0.5);color:#7dd3fc;padding:4px 8px;border-radius:6px;font-weight:600;font-size:11px;">Open Actual Listing (${esc(fmtHost(p.url) || "source")}) ↗</a>` : ""}
          ${p.cid ? `<button type="button" onclick="openParcelWorkbench('${esc(p.cid)}')" style="background:rgba(148,163,184,0.14);border:1px solid rgba(148,163,184,0.35);color:#e2e8f0;padding:4px 8px;border-radius:6px;cursor:pointer;font-size:11px;">Workbench →</button>` : ""}
        </div>`
      : `<div style="font-size:10px;color:#38bdf8;margin-top:3px;">Click pin to open actual ${esc(fmtHost(p.url) || "listing")} link or Parcel Workbench →</div>`;
    return `
      <div style="display:flex;justify-content:space-between;gap:6px;align-items:center;">
        <b class="num" style="color:${col};">${priceStr}</b>
        <span>${fmtQualityPill(p.q_grade, p.q_score)} <span class="pill" style="border-color:${col}66;color:${col};">${esc((p.asset_class || "listing").replace(/_/g, " ").toUpperCase())}</span></span>
      </div>
      <div style="font-weight:600;margin-top:3px;">${esc(p.addr || p.headline || "Active Listing")}${p.city ? ", " + esc(p.city) : ""}</div>
      <div style="font-size:11px;color:#94a3b8;margin-top:1px;">${esc(ltypeLbl)} · ${esc(specs)}</div>
      ${infraBadges ? `<div style="font-size:10.5px;color:#5eead4;margin-top:2px;"><b>${esc(infraBadges)}</b></div>` : ""}
      ${p.verdict ? `<div style="font-size:10.5px;color:#e2e8f0;margin-top:2px;">${esc(p.verdict)}</div>` : ""}
      <div style="font-size:10.5px;color:#cbd5e1;margin-top:2px;">
        <b>${esc(fmtListingSource(p.source_name))}</b>${p.agent ? " · " + esc(p.agent) : ""}${p.brokerage && !fmtListingSource(p.source_name).includes(p.brokerage) ? " · " + esc(p.brokerage) : ""}
      </div>
      ${actions}
    `;
  };
  bindPin("live-listings-pins", (p) => fmtListingPopupHtml(p, false), false);
  map.on("click", "live-listings-pins", (e) => {
    const f = e.features?.[0];
    if (!f) return;
    activePopup.remove();
    pinnedListingPopup.setLngLat(e.lngLat).setHTML(fmtListingPopupHtml(f.properties || {}, true)).addTo(map);
  });

  const fmtRentalPopupHtml = (p, pinned = false) => {
    const rStr = p.rmin && p.rmax && p.rmax > p.rmin * 1.02
      ? `${fmtUsdFull(p.rmin)} – ${fmtUsdFull(p.rmax)}/mo`
      : `${fmtUsdFull(p.rmid)}/mo`;
    const specs = [
      p.beds != null ? `${p.beds}bd` : "",
      p.baths != null ? `${p.baths}ba` : "",
      p.sqft ? `${fmtNum(p.sqft)} sf` : "",
      p.psf ? `$${Number(p.psf).toFixed(2)}/sf` : "",
      p.dom != null ? `${p.dom}d tracked` : "",
    ].filter(Boolean).join(" · ");
    const pLbl = (p.ptype || "sfr").replace(/_/g, " ").toUpperCase();
    const cutTag = p.cuts > 0 ? ` <span class="pill bear">-${Math.abs(p.chg_pct || 0).toFixed(0)}% CUT</span>` : "";
    const stTag = p.status === "leased_or_delisted" ? ` <span class="pill bull">LEASED</span>` : "";
    const actions = pinned
      ? `<div style="display:flex;gap:6px;margin-top:7px;flex-wrap:wrap;">
          ${p.url ? `<a href="${esc(p.url)}" target="_blank" rel="noopener noreferrer" style="background:rgba(45,212,191,0.18);border:1px solid rgba(45,212,191,0.5);color:#5eead4;padding:4px 9px;border-radius:6px;font-size:11px;font-weight:700;text-decoration:none;">↗ Open Rental Listing</a>` : ""}
          ${p.cid ? `<button type="button" onclick="openParcelWorkbench('${esc(p.cid)}')" style="background:rgba(148,163,184,0.16);border:1px solid rgba(148,163,184,0.4);color:#e2e8f0;padding:4px 9px;border-radius:6px;font-size:11px;font-weight:600;cursor:pointer;">Parcel Workbench →</button>` : ""}
        </div>`
      : `<div style="font-size:10px;color:#5eead4;margin-top:3px;">Click pin to open rental listing or Parcel Workbench →</div>`;
    return `
      <div style="display:flex;justify-content:space-between;gap:6px;align-items:center;">
        <b class="num" style="color:#5eead4;">${rStr}</b>
        <span><span class="pill accent">${esc(pLbl)}</span>${cutTag}${stTag}</span>
      </div>
      <div style="font-weight:600;margin-top:3px;">${esc(p.addr || p.pname || "Rental Listing")}</div>
      <div style="font-size:11px;color:#94a3b8;margin-top:1px;">${esc(specs)} · ${esc(p.src || "Redfin")}</div>
      ${actions}
    `;
  };
  bindPin("live-rentals-pins", (p) => fmtRentalPopupHtml(p, false), false);
  map.on("click", "live-rentals-pins", (e) => {
    const f = e.features?.[0];
    if (!f) return;
    activePopup.remove();
    pinnedListingPopup.setLngLat(e.lngLat).setHTML(fmtRentalPopupHtml(f.properties || {}, true)).addTo(map);
  });

  bindPin("live-tax-delq-pins", (p) => `
    <b style="color:#fda4af;">${p.status === "tax_foreclosure" ? "TAX FORECLOSURE" : "TAX DELINQUENT"}</b> · <b class="num">${fmtUsdFull(p.amount_due)}</b><br/>
    ${esc(p.addr || "")}${p.city ? ", " + esc(p.city) : ""}<br/><span style="font-size:11px;color:#94a3b8;">${esc(p.owner || "")}</span>
  `);

  bindPin("live-sales-pins", (p) => `<b class="num" style="color:#60a5fa;">Sold ${fmtUsdFull(p.price)}</b> · ${esc(p.dt || "")}<br/>${esc(p.addr || "")}<br/><span style="font-size:11px;color:#94a3b8;">${esc(p.grantor || "")} → ${esc(p.grantee || "")}</span>`);
  bindPin("live-projects-pins", (p) => `<b style="color:#fb923c;">${esc(p.cat || "Project")}</b> · ${esc(p.name || "")}<br/>${esc(p.addr || "")}${p.val ? ` · <span class="num">${fmtUsd(p.val)}</span>` : ""}`);
  bindPin("live-permits-pins", (p) => `<b>Permit ${esc(p.num || "")}</b> · ${esc(p.ptype || "")}<br/>${esc(p.addr || "")}${p.val ? ` · <span class="num">${fmtUsd(p.val)}</span>` : ""}`);
  bindPin("live-tenants-pins", (p) => `<b style="color:#f472b6;">${esc(p.brand || p.name || "Tenant")}</b> · ${esc(p.cat || "")}<br/>${esc(p.addr || "")}`);
  bindPin("live-fdic-pins", (p) => `
    <b style="color:#facc15;">🏦 ${esc(p.bank || "FDIC Bank")}</b> ${p.rank ? `<span class="pill accent num">#${p.rank} in Co</span>` : ""}<br/>
    <span class="num" style="font-weight:700;">${fmtUsd(p.deposits)} deposits</span> · Bank Co Share: <b class="num">${p.bank_share_pct ?? "—"}%</b>${p.cagr_3y != null ? ` · 3y CAGR: <span class="num">${p.cagr_3y >= 0 ? "+" : ""}${p.cagr_3y}%</span>` : ""}<br/>
    <span style="font-size:11px;color:#94a3b8;">${esc(p.addr || "")}${p.city ? ", " + esc(p.city) : ""} (${esc(p.sod_year || "2026")} FDIC SOD)</span>
  `);
  bindPin("live-corp-pins", (p) => `
    <b style="color:#c084fc;">🏢 ${esc(p.parent || "")}</b> ${p.ticker ? `<span class="pill accent">${esc(p.ticker)}</span>` : ""}<br/>
    <span style="font-size:11px;color:#94a3b8;">Shell: ${esc(p.shell_llc || "")}</span><br/>
    ${esc(p.addr || "")}${p.city ? ", " + esc(p.city) : ""} · <span class="num">${fmtUsd(p.assessed)}${p.acres ? " · " + Number(p.acres).toFixed(2) + "ac" : ""}</span>
  `);
  bindPin("live-storage-pins", (p) => `
    <b style="color:#a5b4fc;">📦 ${esc(p.brand || p.name || "Self-Storage")}</b> <span class="pill">${esc((p.fmt || "").replace(/_/g, " "))}</span><br/>
    <b>${esc(p.name || "")}</b> · <span class="num">Est. ${fmtNum(p.nrsf)} NRSF</span>${p.opened_year ? ` · Est. ${p.opened_year}` : ""}<br/>
    <span style="font-size:11px;color:#94a3b8;">${esc(p.addr || "")}${p.city ? ", " + esc(p.city) : ""} (${esc(p.status)})</span>
  `);
  bindPin("live-lihtc-pins", (p) => `
    <b style="color:#34d399;">🏘 HUD LIHTC (${esc(p.credit || "Tax Credit")})</b> ${p.yr_pis ? `<span class="pill num">PIS ${p.yr_pis}</span>` : ""}<br/>
    <b>${esc(p.name || "")}</b> · <span class="num">${fmtNum(p.units)} units (${fmtNum(p.li_units)} LI)</span>${p.alloc ? ` · Credit ${fmtUsd(p.alloc)}` : ""}<br/>
    <span style="font-size:11px;color:#94a3b8;">${esc(p.addr || "")}${p.city ? ", " + esc(p.city) : ""}${p.dev ? " · " + esc(p.dev) : ""}</span>
  `);
  bindPin("live-stip-pins", (p) => `
    <b style="color:#fb923c;">🛣 NCDOT STIP ${esc(p.tip || "")}</b> ${p.cy ? `<span class="pill accent">Const ${esc(p.cy)}</span>` : ""}<br/>
    <b>${esc(p.route || p.mode || "Highway")}</b>${p.cost ? ` · <span class="num">${fmtUsd(p.cost)}</span>` : ""}<br/>
    <span style="font-size:11px;color:#94a3b8;">${esc(p.desc || "")}</span>
  `, false);
  bindPin("live-brownfields-pins", (p) => `
    <b style="color:#a3e635;">♻ NC DEQ Brownfields (${esc(p.uid || "")})</b> <span class="pill bull">5y Tax Excl.</span><br/>
    <b>${esc(p.name || "")}</b><br/>
    <span style="font-size:11px;color:#94a3b8;">${esc(p.addr || "")}${p.city ? ", " + esc(p.city) : ""} · 90%/75%/50%/30%/10% NC prop tax exclusion</span>
  `);
  bindPin("live-gov-pins", (p) => `
    ${fmtGovBadge(p.gov_level, p.gov_agency_type)}<br/>
    <b>${esc(p.owner || "Government Parcel")}</b><br/>
    ${esc(p.addr || "")}${p.city ? ", " + esc(p.city) : ""} · <span class="num">${p.acres ? Number(p.acres).toFixed(2) + " ac" : "—"}${p.assessed ? " · " + fmtUsd(p.assessed) : ""}</span>
  `);
  bindPin("live-parcel-labels", (p) => {
    const um = USE_CAT_META[p.use_cat] || USE_CAT_META.other;
    return `
      <div style="display:flex;justify-content:space-between;gap:8px;align-items:center;">
        <b>${esc(p.lbl || p.addr)}</b>
        <span class="pill" style="border-color:${um.color}66;color:${um.color};">${esc(um.lbl)}</span>
      </div>
      <div style="font-size:11px;color:#cbd5e1;margin-top:2px;">${esc(p.addr || "")}${p.city ? ", " + esc(p.city) : ""}</div>
      <div style="font-size:10.5px;color:#94a3b8;">${esc(p.owner || "")}${p.assessed ? " · " + fmtUsd(p.assessed) : ""}</div>
    `;
  });
  bindPin("live-opp-sig-pins", (p) => `
    <b style="color:#fb923c;">★ Opportunity Signal (Score ${p.score || 0})</b><br/>
    <b>${esc(p.addr || "")}${p.city ? ", " + esc(p.city) : ""}</b><br/>
    <span style="font-size:11px;color:#cbd5e1;">${esc(p.owner || "")} · <span class="num">${fmtUsd(p.assessed)}${p.acres ? " · " + Number(p.acres).toFixed(2) + " ac" : ""}</span></span><br/>
    <span style="font-size:10.5px;color:#fcd34d;">${esc(String(p.tags || "").replace(/,/g, " · ").replace(/_/g, " "))}</span>
  `);
  bindPin("live-warn-pins", (p) => `
    <b style="color:#f87171;">📉 NC WARN ${esc((p.notice_type || "Notice").toUpperCase())} (${esc(p.layoff_permanence || "")})</b><br/>
    <b>${esc(p.company_name || "")}</b> · <b class="num">${fmtNum(p.workers_affected)} workers</b><br/>
    <span style="font-size:11px;color:#cbd5e1;">${esc(p.addr || "")}${p.city ? ", " + esc(p.city) : ""}</span><br/>
    <span style="font-size:10.5px;color:#94a3b8;">Notice ${esc(p.notice_date || "—")} · Effective ${esc(p.effective_date || "—")}</span>
  `);
  bindPin("live-substations-pins", (p) => `
    <b style="color:#facc15;">⚡ ${esc(p.name || "Power Substation")}</b>${p.max_kv ? ` <span class="pill accent num">${p.max_kv} kV</span>` : ""}<br/>
    <span style="font-size:11px;color:#cbd5e1;">${esc(p.city || "")}${p.county_name ? ", " + esc(p.county_name) : ""} · ${esc(p.status || "")}${p.lines_count ? " · " + p.lines_count + " lines" : ""}</span>
  `, false);
  bindPin("live-tx-lines-stroke", (p) => `
    <b style="color:#fb923c;">⚡ HV Transmission Line</b>${p.voltage_kv ? ` <span class="pill accent num">${p.voltage_kv} kV</span>` : (p.volt_class ? ` <span class="pill">${esc(p.volt_class)}</span>` : "")}<br/>
    <span style="font-size:11px;color:#cbd5e1;">${esc(p.owner || "Electric Utility")} · ${esc(p.line_type || "")} · ${esc(p.status || "")}</span>
    ${p.sub_1 || p.sub_2 ? `<br/><span style="font-size:10.5px;color:#94a3b8;">${esc(p.sub_1 || "?")} → ${esc(p.sub_2 || "?")}</span>` : ""}
  `, false);
  bindPin("live-ev-chargers-pins", (p) => `
    <b style="color:${Number(p.dc_fast_count || 0) > 0 ? "#22d3ee" : "#34d399"};">🔌 ${esc(p.station_name || "EV Charging Station")}</b><br/>
    <span class="num" style="font-size:11.5px;font-weight:600;">${Number(p.dc_fast_count || 0) > 0 ? `${p.dc_fast_count} DC Fast` : ""}${Number(p.dc_fast_count || 0) > 0 && Number(p.level2_count || 0) > 0 ? " · " : ""}${Number(p.level2_count || 0) > 0 ? `${p.level2_count} Level 2` : ""}</span>
    ${p.ev_network ? ` <span class="pill">${esc(p.ev_network)}</span>` : ""}<br/>
    <span style="font-size:10.5px;color:#cbd5e1;">${esc(p.street_address || "")}${p.city ? ", " + esc(p.city) : ""}${p.open_date ? " · Opened " + esc(p.open_date) : ""}</span>
    ${p.funding_sources ? `<br/><span style="font-size:10px;color:#6ee7b7;">Funding: ${esc(p.funding_sources)}</span>` : ""}
  `, false);
  bindPin("live-power-gen-pins", (p) => `
    <b style="color:${p.lifecycle_stage === "planned" ? "#e879f9" : "#c084fc"};">${p.lifecycle_stage === "planned" ? "🚧 PLANNED" : "⚡ OPERATING"}: ${esc(p.plant_name || "Power Plant")}</b>
    ${p.total_mw ? ` <span class="pill accent num">${p.total_mw} MW</span>` : ""}<br/>
    <span style="font-size:11px;color:#cbd5e1;">${esc(p.technology || "")}${Number(p.total_mwh || 0) > 0 ? ` · ${p.total_mwh} MWh` : ""}</span><br/>
    <span style="font-size:10.5px;color:#94a3b8;">${esc(p.entity_name || "")}${p.county_name ? " · " + esc(p.county_name) + " Co." : ""}${p.planned_op_year ? " · Target " + p.planned_op_year : (p.operating_year ? " · Since " + p.operating_year : "")}</span>
  `, false);
  bindPin("live-hud-housing-pins", (p) => `
    <b style="color:#fb7185;">🏛 ${p.program_type === "public_housing_dev" ? "HUD PUBLIC HOUSING" : "HUD PROJECT-BASED SEC 8"}</b><br/>
    <b>${esc(p.property_name || "")}</b><br/>
    <span class="num" style="font-size:11px;color:#cbd5e1;">${p.assisted_units || p.total_units || "?"} assisted units${p.reac_score ? " · REAC " + p.reac_score : ""}${p.pct_occupied ? " · " + Math.round(p.pct_occupied) + "% occ" : ""}</span><br/>
    <span style="font-size:10.5px;color:#94a3b8;">${esc(p.pha_or_owner_name || p.client_group || "")}${p.city ? " · " + esc(p.city) : ""}</span>
  `, false);
  bindPin("live-social-fac-pins", (p) => `
    <b style="color:${p.facility_category === "homeless_shelter" ? "#fb7185" : p.facility_category === "food_bank_kitchen" ? "#34d399" : p.facility_category === "correctional_facility" ? "#f87171" : "#fbbf24"};">${esc((p.facility_category || "social").replace(/_/g, " ").toUpperCase())}</b><br/>
    <b>${esc(p.facility_name || "")}</b><br/>
    <span style="font-size:11px;color:#cbd5e1;">${esc(p.subtype || "")}${p.capacity_or_pop ? " · Cap " + fmtNum(p.capacity_or_pop) : ""}</span><br/>
    <span style="font-size:10.5px;color:#94a3b8;">${esc(p.street_address || "")}${p.city ? ", " + esc(p.city) : ""}</span>
  `, false);
  bindPin("live-np-land-pins", (p) => `
    <b style="color:#facc15;">⛪ LAND-RICH / REV-LIGHT INFILL TARGET</b><br/>
    <b>${esc(p.org_name || "")}</b><br/>
    <span class="num" style="font-size:11px;color:#cbd5e1;">Assessed ${fmtUsd(p.assessed_total)} · ${p.acres || "?"} ac · IRS Rev ${fmtUsd(p.revenue_amt || 0)}</span><br/>
    <span style="font-size:10.5px;color:#94a3b8;">${esc(p.street_address || "")}${p.city ? ", " + esc(p.city) : ""}</span>
  `, true);
  bindPin("live-transit-pins", (p) => `
    <b style="color:#38bdf8;">🚈 ${esc(p.line_or_routes || "CATS Transit")}</b><br/>
    <b>${esc(p.stop_name || "")}</b>
  `, false);
  bindPin("live-epa-tri-pins", (p) => `
    <b style="color:#f87171;">☣ EPA TRI TOXIC RELEASE FACILITY</b><br/>
    <b>${esc(p.facility_name || "")}</b><br/>
    <span style="font-size:10.5px;color:#cbd5e1;">${esc(p.parent_company || "")}${p.city ? " · " + esc(p.city) : ""}</span>
  `, false);
  bindPin("live-311-blight-pins", (p) => `
    <b style="color:${p.signal_category === "new_build_movein" ? "#34d399" : p.signal_category === "encampment_homeless" ? "#fb7185" : "#c084fc"};">📣 311: ${esc(p.request_type || p.signal_category || "")}</b><br/>
    <span style="font-size:11px;color:#cbd5e1;">${esc(p.full_address || "")}${p.received_date ? " · " + esc(p.received_date) : ""}</span>
  `, false);
  bindPin("live-retail-qual-pins", (p) => {
    const tCol = p.tier === "affluent_anchor" ? "#34d399" : p.tier === "emerging_gentrifying" ? "#22d3ee" : p.tier === "service_strip" ? "#fbbf24" : "#fb7185";
    return `
      <b style="color:${tCol};">${esc((p.tier || "").replace(/_/g, " ").toUpperCase())}</b> <span class="pill num">${Number(p.quality_weight) > 0 ? "+" : ""}${p.quality_weight}</span><br/>
      <b>${esc(p.tenant_name || "")}</b><br/>
      <span style="font-size:10.5px;color:#94a3b8;">Category: ${esc((p.category || "").replace(/_/g, " "))}</span>
    `;
  }, true);
  bindPin("live-brand-exp-pins", (p) => {
    if (p.kind === "whitespace_target") {
      return `
        <div style="display:flex;justify-content:space-between;gap:8px;align-items:center;">
          <b style="color:#34d399;">🎯 PREDICTED WHITE-SPACE TARGET</b>
          <span class="pill bull num">${p.score}/100</span>
        </div>
        <div style="font-weight:600;margin-top:2px;">${esc(p.title || "")}</div>
        <div class="num" style="font-size:11px;color:#cbd5e1;margin-top:2px;">+${fmtNum(p.est_res)} est. residents · Med Inc ${fmtUsd(p.med_inc)} · ${fmtNum(p.vpd)} max VPD · ${p.cands} candidate pads</div>
        <div style="font-size:10.5px;color:#94a3b8;margin-top:2px;">${esc(p.rationale || "")}</div>
      `;
    }
    const kCol = p.kind === "planned_announced" ? "#fb7185" : p.kind === "recent_opening" ? "#fbbf24" : "#38bdf8";
    const kLbl = p.kind === "planned_announced" ? "PLANNED / ANNOUNCED" : p.kind === "recent_opening" ? "RECENT OPENING (24M)" : "EXISTING NC LOCATION";
    return `
      <b style="color:${kCol};">${kLbl}</b><br/>
      <b>${esc(p.title || p.brand || "")}</b><br/>
      <span style="font-size:11px;color:#cbd5e1;">${esc(p.addr || "")}${p.city ? ", " + esc(p.city) : ""}${p.vpd ? " · " + fmtNum(p.vpd) + " VPD" : ""}</span><br/>
      <span style="font-size:10px;color:#94a3b8;">${esc(p.src || "")}${p.dt ? " · " + esc(p.dt) : ""}${p.val ? " · " + fmtUsd(p.val) : ""}</span>
    `;
  });
  bindPin("live-billboards-pins", (p) => {
    if (p.kind === "eligible_new") {
      return `
        <b style="color:#34d399;">🪧 NEW BILLBOARD ELIGIBLE SITE</b><br/>
        <b>${esc(p.addr || "Highway Parcel")}${p.city ? ", " + esc(p.city) : ""}</b><br/>
        <span class="num" style="font-size:11px;color:#cbd5e1;">${p.vpd ? fmtNum(p.vpd) + " VPD · " : ""}${p.zone ? "Zone " + esc(p.zone) + " · " : ""}${p.acres ? Number(p.acres).toFixed(2) + " ac" : ""}</span><br/>
        <span style="font-size:10.5px;color:#6ee7b7;">Allowed NC jurisdiction · &gt;500 ft from existing signs</span>
      `;
    }
    const col = p.dig ? "#fb7185" : "#fbbf24";
    return `
      <div style="display:flex;justify-content:space-between;gap:8px;align-items:center;">
        <b style="color:${col};">🪧 ${p.dig ? "DIGITAL LED BILLBOARD" : "NCDOT BILLBOARD"}</b>
        ${p.scarce === "TROPHY_SCARCE" ? `<span class="pill bull">SCARCE MOAT</span>` : ""}
      </div>
      <div style="font-weight:600;margin-top:2px;">${esc(p.op || p.op_raw || "Operator")} · Tag ${esc(p.tag || "—")}</div>
      <div class="num" style="font-size:11px;color:#cbd5e1;">${esc(p.route || "")}${p.vpd ? " · " + fmtNum(p.vpd) + " VPD" : ""}${p.stype ? " · " + esc(p.stype) : ""}${p.area ? " · " + fmtNum(p.area) + " sf" : ""}</div>
      <div class="num" style="font-size:11px;color:#6ee7b7;margin-top:2px;">Est. Landowner Rent: <b>$${fmtNum(p.r_lo)}–$${fmtNum(p.r_hi)}/mo</b></div>
      <div style="font-size:10px;color:#94a3b8;">${esc((p.jstat || "").replace(/_/g, " "))}${p.city ? " · " + esc(p.city) : ""}</div>
    `;
  });
  bindPin("live-cell-towers-pins", (p) => `
    <div style="display:flex;justify-content:space-between;gap:8px;align-items:center;">
      <b style="color:#22d3ee;">📡 FCC CELL TOWER</b>
      ${p.fee_owned ? `<span class="pill">TOWERCO OWNED</span>` : `<span class="pill bull">LANDOWNER LEASE $</span>`}
    </div>
    <div style="font-weight:600;margin-top:2px;">${esc(p.towerco || p.owner_raw || "Tower")} · FCC #${esc(p.reg || "—")}</div>
    <div class="num" style="font-size:11px;color:#cbd5e1;">${esc(p.stype || "Tower")}${p.h_ft ? " · " + Math.round(Number(p.h_ft)) + " ft AGL" : ""}${p.built ? " · Built " + esc(p.built) : ""}</div>
    ${p.r_hi ? `<div class="num" style="font-size:11px;color:#6ee7b7;margin-top:2px;">Est. Passive Ground Lease: <b>$${fmtNum(p.r_lo)}–$${fmtNum(p.r_hi)}/mo</b></div>` : ""}
    <div style="font-size:10px;color:#94a3b8;">${esc(p.addr || "")}${p.city ? ", " + esc(p.city) : ""}</div>
  `);
  bindPin("live-growth-pipe-pins", (p) => {
    const pCol = p.pillar === "residential_neighborhood" ? "#34d399" : p.pillar === "retail_gravity" ? "#fbbf24" : p.pillar === "mixed_use" ? "#f472b6" : "#60a5fa";
    const pLbl = (p.pillar || "").replace(/_/g, " ").toUpperCase();
    return `
      <div style="display:flex;justify-content:space-between;gap:8px;align-items:center;">
        <b style="color:${pCol};">${esc(pLbl)}</b>
        ${p.win ? `<span class="pill accent num">${esc(p.win)}</span>` : ""}
      </div>
      <div style="font-weight:600;margin-top:2px;">${esc(p.name || "Development")}</div>
      <div class="num" style="font-size:11px;color:#cbd5e1;margin-top:2px;">
        ${p.units ? fmtNum(p.units) + " units/lots · " : ""}${p.est_res ? "~" + fmtNum(p.est_res) + " new residents · " : ""}${p.est_jobs ? "~" + fmtNum(p.est_jobs) + " est. jobs · " : ""}${p.val ? fmtUsd(p.val) : ""}
      </div>
      ${p.wealth_tier && p.wealth_tier !== "unknown" ? `<div style="font-size:10.5px;color:#fcd34d;">Wealth Tier: ${esc(p.wealth_tier.replace(/_/g, " "))}</div>` : ""}
      <div style="font-size:10.5px;color:#94a3b8;">${esc(p.dev || "")}${p.city ? " · " + esc(p.city) : ""}${p.status ? " · " + esc(p.status) : ""}</div>
    `;
  });
  bindPin("search-results-pins", (p) => `<b>${esc(p.title || "")}</b><br/><span style="color:#94a3b8;">${esc(p.sub || "")}</span>`);
  bindPin("ctx-comps-pins", (p) => `<b style="color:#fb7185;">Comp #${p.idx} · <span class="num">${fmtUsdFull(p.price)}</span></b><br/>${esc(p.addr || "")} · <span class="num">${p.dist} mi · ${esc(p.dt || "")}</span>`);
  bindPin("ctx-rivals-pins", (p) => `<b>Rival: ${esc(p.brand || p.name || "Car Wash")}</b> ${fmtWashBadge(p.wash_format, p.is_touch_free)} ${fmtOpenedBadge(p.opened_year, p.opened_is_pre_2014, p.status)}<br/><span style="color:#94a3b8;">${esc((p.status || "").replace("_", " "))}</span> · ${esc(p.addr || "")}${p.vpd ? ` · <span class="num">${fmtNum(p.vpd)} VPD</span>` : ""}`);
  bindPin("ctx-portfolio-pins", (p) => `<b style="color:#fbbf24;">✦ Sister LLC Holding</b><br/>${esc(p.addr || "")}${p.city ? ", " + esc(p.city) : ""}<br/><span class="num">Assessed ${fmtUsd(p.assessed)}${p.asking ? " · LISTED " + fmtUsd(p.asking) : ""}</span>`);
  bindPin("ov-traffic-dots", (p) => `<b class="num" style="color:#38bdf8;">${fmtNum(p.aadt)} VPD</b> (${esc(p.yr || "")})<br/>${esc(p.road || "NCDOT Station")}${p.g5y != null ? ` · 5y: <span class="num">${p.g5y}%</span>` : ""}`, false);

  // Parcel polygon click + lightweight hover (works z12-z22 via MVT id or point-in-polygon fallback)
  map.on("click", "live-fill", async (e) => {
    const f = e.features?.[0];
    if (f?.properties?.id) {
      openParcelWorkbench(f.properties.id);
      return;
    }
    try {
      const res = await fetch(`/api/parcels/at?lon=${e.lngLat.lng.toFixed(6)}&lat=${e.lngLat.lat.toFixed(6)}`);
      if (res.ok) {
        const d = await res.json();
        if (d.canonical_id) openParcelWorkbench(d.canonical_id);
      }
    } catch (_) {}
  });
  map.on("mouseenter", "live-fill", () => { map.getCanvas().style.cursor = "pointer"; });
  map.on("mouseleave", "live-fill", () => { map.getCanvas().style.cursor = ""; activePopup.remove(); });
  map.on("mousemove", "live-fill", (e) => {
    if (map.getZoom() < 15.0) return;
    const f = e.features?.[0];
    if (!f) return;
    const p = f.properties || {};
    if (!p.addr && !p.owner && !p.lbl) return;
    const um = USE_CAT_META[p.use_cat] || null;
    const uPill = um ? ` <span class="pill" style="border-color:${um.color}66;color:${um.color};">${esc(um.lbl)}</span>` : "";
    const head = p.lbl ? `<b style="color:#fcd34d;">${esc(p.lbl)}</b>${uPill}<br/><span style="font-size:11px;">${esc(p.addr || p.pid || "")}</span>` : `<b>${esc(p.addr || p.pid || "Parcel")}</b>${uPill}`;
    const mixLine = p.mix ? `<div style="font-size:10.5px;color:#2dd4bf;margin-top:2px;">🏗 ${esc(p.mix)}</div>` : "";
    const pmixLine = p.pmix ? `<div style="font-size:10.5px;color:#fbbf24;margin-top:2px;">⏩ Planned: ${esc(p.pmix)}</div>` : "";
    activePopup.setLngLat(e.lngLat).setHTML(`${head}${mixLine}${pmixLine}<br/><span style="font-size:11px;color:#94a3b8;">${esc(p.owner || "")} · <span class="num">${fmtUsd(p.val)}</span></span>`).addTo(map);
  });

  // Top-Right Lens Readout Chip (Lens-Aware — Leads with active metric!)
  function showLensReadout(html) {
    const el = $("lens-readout");
    el.innerHTML = html;
    el.style.display = "block";
  }
  map.on("mousemove", "ov-county-fill", (e) => {
    if (state.activeLens === "none") return;
    const p = e.features?.[0]?.properties;
    if (!p) return;
    let hero = "";
    if (state.activeLens === "politics") {
      const m = Number(p.pres_margin_r_minus_d || 0);
      const isRep = m >= 0;
      const rd = p.reg_dem_pct != null ? Number(p.reg_dem_pct).toFixed(0) : "—";
      const rr = p.reg_rep_pct != null ? Number(p.reg_rep_pct).toFixed(0) : "—";
      const ru = p.reg_unaffiliated_pct != null ? Number(p.reg_unaffiliated_pct).toFixed(0) : "—";
      hero = `<div class="num" style="font-size:16px;font-weight:700;color:${isRep ? "#f87171" : "#60a5fa"};">${isRep ? "R+" : "D+"}${Math.abs(m).toFixed(1)}%</div><div style="font-size:11px;color:#94a3b8;">2024 Pres · Reg D ${rd}% / R ${rr}% / U ${ru}%</div>`;
    } else if (state.activeLens === "crime") {
      hero = `<div class="num" style="font-size:16px;font-weight:700;color:#fbbf24;">${p.violent_crime_rate != null ? Number(p.violent_crime_rate).toFixed(0) : "—"} <span style="font-size:11px;font-weight:500;">/100k</span></div><div style="font-size:11px;color:#94a3b8;">Violent Crime · Tier: ${esc(p.crime_tier || "—")}</div>`;
    } else {
      const g = p.pop_growth_4y_pct;
      const gColor = g == null ? "#94a3b8" : g >= 4 ? "#34d399" : g >= 0 ? "#38bdf8" : "#fb7185";
      hero = `<div class="num" style="font-size:16px;font-weight:700;color:${gColor};">${g != null ? (g >= 0 ? "+" : "") + Number(g).toFixed(1) + "%" : "—"}</div><div style="font-size:11px;color:#94a3b8;">4y Pop Growth · Pop ${fmtNum(p.pep_population_2024)}</div>`;
    }
    const cname = String(p.county_name || p.county_fips || "").replace(/\s+County$/i, "");
    showLensReadout(`<div style="font-size:11px;font-weight:700;color:var(--text-secondary);">${esc(cname)} County</div>${hero}`);
  });
  map.on("mouseleave", "ov-county-fill", () => { $("lens-readout").style.display = "none"; });

  map.on("mousemove", "ov-tract-fill", (e) => {
    if (state.activeLens === "none") return;
    const p = e.features?.[0]?.properties;
    if (!p) return;
    if (state.activeLens === "retail_quality") {
      const sc = p.retail_quality_score != null ? Number(p.retail_quality_score).toFixed(0) : "—";
      const nnn = p.est_retail_nnn_psf != null ? `$${Number(p.est_retail_nnn_psf).toFixed(2)}/sf NNN` : "—";
      showLensReadout(`<div style="font-size:11px;font-weight:700;color:var(--text-secondary);">${esc(p.tract_name || p.tract_geoid)}</div><div class="num" style="font-size:15px;font-weight:700;color:${Number(p.retail_quality_score || 50) >= 60 ? "#34d399" : Number(p.retail_quality_score || 50) <= 38 ? "#fb7185" : "#38bdf8"};">Grade ${esc(p.retail_grade || "B")} (${sc}/100) · Est ${nnn}</div><div style="font-size:11px;color:#94a3b8;">Prime ${Number(p.affluent_cnt || 0) + Number(p.emerging_cnt || 0)} · Service ${p.service_strip_cnt || 0} · Subprime ${p.subprime_distress_cnt || 0} (Pawn ${p.pawn_cnt || 0}, Vape ${p.vape_smoke_cnt || 0}, Payday ${p.payday_cnt || 0})</div>`);
      return;
    }
    if (state.activeLens === "public_assistance") {
      const snap = p.snap_pct != null ? `${Number(p.snap_pct).toFixed(1)}%` : "—";
      const med = p.medicaid_pct != null ? `${Number(p.medicaid_pct).toFixed(1)}%` : "—";
      const srb = p.severe_rent_burden_pct != null ? `${Number(p.severe_rent_burden_pct).toFixed(1)}%` : "—";
      const hcv = p.hcv_voucher_count != null ? `${fmtNum(p.hcv_voucher_count)} (${Number(p.hcv_voucher_pct || 0).toFixed(1)}%)` : "—";
      showLensReadout(`<div style="font-size:11px;font-weight:700;color:var(--text-secondary);">${esc(p.tract_name || p.tract_geoid)}</div><div class="num" style="font-size:15px;font-weight:700;color:#fb7185;">SNAP ${snap} · Sec 8 HCV ${hcv}</div><div style="font-size:11px;color:#94a3b8;">Medicaid ${med} · TANF ${p.cash_assist_pct ?? "—"}% · SSI ${p.ssi_pct ?? "—"}% · Rent &gt;50% Inc: ${srb}</div>`);
      return;
    }
    if (state.activeLens === "power_rates") {
      const com = p.com_rate_cents_kwh != null ? `${Number(p.com_rate_cents_kwh).toFixed(2)}¢` : "—";
      const res = p.res_rate_cents_kwh != null ? `${Number(p.res_rate_cents_kwh).toFixed(2)}¢` : "—";
      const ind = p.ind_rate_cents_kwh != null ? `${Number(p.ind_rate_cents_kwh).toFixed(2)}¢` : "—";
      const saidi = p.saidi_no_med_min != null ? `${Math.round(Number(p.saidi_no_med_min))}m/yr` : (p.saidi_all_min != null ? `${Math.round(Number(p.saidi_all_min))}m/yr` : "—");
      showLensReadout(`<div style="font-size:11px;font-weight:700;color:var(--text-secondary);">${esc(p.utility_name || "NC Electric Utility")} (${esc(p.ownership_type || "Utility")})</div><div class="num" style="font-size:15px;font-weight:700;color:#fbbf24;">Com ${com} · Ind ${ind} · Res ${res}/kWh</div><div style="font-size:11px;color:#94a3b8;">EIA-${p.rate_year || "861"} · Outages (SAIDI): ${saidi}${p.highest_dist_kv ? " · Dist " + p.highest_dist_kv + "kV" : ""}</div>`);
      return;
    }
    if (state.activeLens === "broadband") {
      const f = Number(p.pct_fiber || 0).toFixed(0);
      const c = Number(p.pct_cable || 0).toFixed(0);
      const w = Number(p.pct_lfw || 0).toFixed(0);
      const u = Number(p.pct_unserved || 0).toFixed(1);
      showLensReadout(`<div style="font-size:11px;font-weight:700;color:var(--text-secondary);">${esc(p.county || "NC")} · Hex ${esc((p.hex_id || "").slice(0, 9))}</div><div class="num" style="font-size:15px;font-weight:700;color:#34d399;">Fiber ${f}% · Cable ${c}%</div><div style="font-size:11px;color:#94a3b8;">5G FWA ${w}% · Unserved ${u}% (${fmtNum(p.total_bsl)} loc)</div>`);
      return;
    }
    const hero = state.activeLens === "income"
      ? `<div class="num" style="font-size:16px;font-weight:700;color:#2dd4bf;">${fmtUsdFull(p.median_household_income)}</div><div style="font-size:11px;color:#94a3b8;">Median HH Income · Home ${fmtUsd(p.median_home_value)}${p.median_gross_rent ? " · Rent " + fmtUsd(p.median_gross_rent) : ""}</div>`
      : `<div style="font-size:14px;font-weight:700;color:#fcd34d;">${p.is_opportunity_zone ? "Opportunity Zone" : p.is_lihtc_qct ? "LIHTC QCT" : "FEMA NRI " + (p.nri_risk_score != null ? Number(p.nri_risk_score).toFixed(0) : "—")}</div><div style="font-size:11px;color:#94a3b8;">Rating: ${esc(p.nri_risk_rating || "—")}${p.svi_overall != null ? " · SVI " + Number(p.svi_overall).toFixed(2) : ""}</div>`;
    showLensReadout(`<div style="font-size:11px;font-weight:700;color:var(--text-secondary);">${esc(p.tract_name || p.tract_geoid)}</div>${hero}`);
  });
  map.on("mouseleave", "ov-tract-fill", () => { $("lens-readout").style.display = "none"; });

  // === Stats & Region Popover ===
  async function loadStats() {
    try {
      const res = await fetch("/api/stats");
      if (!res.ok) return;
      const d = await res.json();
      $("stats-mini").innerHTML = `
        <div>Parcels: <b class="num">${fmtNum(d.parcels)}</b></div>
        <div>Listings: <b class="num">${fmtNum(d.active_listings)}</b></div>
        <div>Deeds: <b class="num">${fmtNum(d.transfers)}</b></div>
        <div>Permits: <b class="num">${fmtNum(d.permits)}</b></div>
        <div>Entities: <b class="num">${fmtNum(d.entities)}</b></div>
        <div>Code Secs: <b class="num">${fmtNum(d.code_sections)}</b></div>
      `;
    } catch (_) {}
  }

  // === MODE 1: RADAR (AI Deal Inbox + Tier-1 Signals + Mandates) ===
  async function loadAiOverview() {
    try {
      const res = await fetch("/api/ai/overview");
      if (!res.ok) {
        $("radar-feed").innerHTML = `<div style="color:var(--sem-bear-fg);font-size:12px;padding:12px;">Radar API returned ${res.status}. Try refreshing or signing in again.</div>`;
        return;
      }
      const d = await res.json();
      state.aiOverview = d;

      const pendingCnt = (d.deals || []).filter((x) => x.decision === "pending").length;
      const badge = $("radar-badge");
      badge.textContent = String(pendingCnt);
      badge.style.display = pendingCnt > 0 ? "inline-block" : "none";
      $("radar-status-txt").textContent = `${pendingCnt} Pending · ${(d.events || []).length} Signals`;

      // Briefing collapsible 1-line bar
      if (d.briefing) {
        $("briefing-bar").style.display = "block";
        $("briefing-headline").textContent = `Morning Briefing (${d.briefing.briefing_date}): ${d.briefing.headline}`;
        $("briefing-body").textContent = d.briefing.summary_md || "";
      }

      // Mandate chips
      const mEl = $("mandate-chips");
      mEl.innerHTML = (d.mandates || []).map((m) => `
        <button class="chip ${m.enabled ? "on" : ""}" data-mcode="${esc(m.code)}" data-men="${m.enabled ? "1" : "0"}">
          ${m.enabled ? "● " : "○ "}${esc(m.name.replace("NC ", ""))}
        </button>
      `).join("");
      mEl.querySelectorAll("button").forEach((b) => {
        b.onclick = async () => {
          await fetch(`/api/ai/mandates/${encodeURIComponent(b.dataset.mcode)}/toggle`, {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ enabled: b.dataset.men !== "1" }),
          });
          showToast("Updated buy-box mandate", "bull");
          loadAiOverview();
        };
      });

      // Populate Buy-Box editor dropdown
      const sel = $("me-code");
      if (sel && d.mandates?.length) {
        const cur = sel.value || d.mandates[0].code;
        sel.innerHTML = d.mandates.map((m) => `<option value="${esc(m.code)}">${esc(m.name)}</option>`).join("");
        sel.value = cur;
        fillMandateEditor();
      }

      renderRadarFeed();
    } catch (err) {
      $("radar-feed").innerHTML = `<div style="color:var(--sem-bear-fg);font-size:12px;padding:12px;">Failed to load Radar: ${esc(err?.message || "network error")}</div>`;
    }
  }

  function fillMandateEditor() {
    const m = (state.aiOverview?.mandates || []).find((x) => x.code === $("me-code").value);
    if (!m) return;
    const c = m.criteria || {};
    $("me-vpd").value = c.min_vpd ?? "";
    $("me-maxprice").value = c.max_price ?? "";
    $("me-minacres").value = c.min_lot_acres ?? "";
    $("me-maxacres").value = c.max_lot_acres ?? "";
    $("me-counties").value = Array.isArray(c.county_fips) ? c.county_fips.join(", ") : "";
  }

  function stanceClass(st) {
    if (st >= 2) return "s2";
    if (st === 1) return "s1";
    if (st === -1) return "sm1";
    if (st <= -2) return "sm2";
    return "s0";
  }

  function visibleDeals() {
    const all = state.aiOverview?.deals || [];
    if (state.inboxFilter === "signals") return [];
    return all.filter((d) => d.decision === state.inboxFilter);
  }

  function renderRadarFeed() {
    const feed = $("radar-feed");
    const d = state.aiOverview;
    if (!d) return;

    // Update filter chip counts
    const deals = d.deals || [];
    const cnts = {
      pending: deals.filter((x) => x.decision === "pending").length,
      approved: deals.filter((x) => x.decision === "approved").length,
      watching: deals.filter((x) => x.decision === "watching").length,
      signals: (d.events || []).length,
    };
    document.querySelectorAll("#inbox-filter-row .chip").forEach((ch) => {
      const k = ch.dataset.inbox;
      ch.classList.toggle("active-filter", k === state.inboxFilter);
      const base = { pending: "Pending", approved: "Approved", watching: "Watching", signals: "Signals" }[k];
      ch.textContent = `${base} (${cnts[k]})`;
    });

    if (state.inboxFilter === "signals") {
      const evs = d.events || [];
      if (!evs.length) {
        feed.innerHTML = `<div style="color:var(--text-muted);font-size:12px;padding:12px;">No Tier-1 signals queued. Open Engine ▾ → Run Radar ($0).</div>`;
        return;
      }
      feed.innerHTML = evs.slice(0, 30).map((ev) => {
        const etype = ev.event_type || ev.event_kind || "signal";
        const isHigh = ev.severity === "high" || Number(ev.severity || 0) >= 85;
        return `
        <div class="entity-card" data-cid="${esc(ev.canonical_id || "")}">
          <div class="ec-row1">
            <span class="ec-title">${esc(ev.title || ev.headline || ev.situs_address || etype)}</span>
            <span class="pill ${isHigh ? "distress" : "accent"}">${esc(etype.replace(/_/g, " "))}</span>
          </div>
          <div class="ec-sub">${esc(ev.summary || ((ev.situs_address || "") + (ev.situs_city ? ", " + ev.situs_city : "")))}${ev.direct_vpd ? " · " + fmtNum(ev.direct_vpd) + " VPD" : ""}</div>
        </div>
      `;
      }).join("");
      feed.querySelectorAll(".entity-card").forEach((el) => {
        el.onclick = () => { if (el.dataset.cid) openParcelWorkbench(el.dataset.cid); };
      });
      return;
    }

    const list = visibleDeals();
    if (!list.length) {
      feed.innerHTML = `<div style="color:var(--text-muted);font-size:12px;padding:14px;text-align:center;">No <b>${esc(state.inboxFilter)}</b> deals yet.<br/><span style="font-size:11px;">Switch tabs or run a 7-Desk AI Cycle from ⚙ Engine.</span></div>`;
      return;
    }

    feed.innerHTML = list.map((deal, idx) => {
      const isThreat = deal.action_type === "competitive_threat_alert";
      const spark = (deal.verdicts || []).map((v) =>
        `<span class="spark-seg ${stanceClass(v.stance)} ${v.fatal_veto ? "veto" : ""}" title="${esc(v.desk_code)}: ${v.stance > 0 ? "+" : ""}${v.stance}"></span>`
      ).join("");
      const sel = idx === state.selectedDealIdx || state.activeParcel?.dossier?.parcel?.canonical_id === deal.canonical_id;
      return `
        <div class="deal-card ${sel ? "selected" : ""}" data-idx="${idx}" data-cid="${esc(deal.canonical_id)}" data-aid="${deal.id}">
          <div class="deal-top">
            <span class="pill ${isThreat ? "planned" : "accent"}">${esc(ACTION_LABELS[deal.action_type] || deal.action_type)}</span>
            <div style="display:flex;align-items:center;gap:6px;">
              <span class="sparkbar">${spark}</span>
              <span class="num" style="font-size:11px;font-weight:700;color:${deal.consensus_score >= 0.4 ? "var(--sem-bull-fg)" : "var(--sem-distress-fg)"};">${Number(deal.consensus_score).toFixed(2)}</span>
            </div>
          </div>
          <div class="deal-title">${esc(deal.headline)}</div>
          <div class="deal-meta">
            <span>${esc(deal.situs_address || "")}${deal.situs_city ? ", " + esc(deal.situs_city) : ""}</span>
            ${deal.direct_vpd ? `<span class="num" style="color:var(--text-primary);font-weight:600;">${fmtNum(deal.direct_vpd)} VPD</span>` : ""}
            ${deal.bear_summary ? `<span class="pill bear" title="${esc(deal.bear_summary)}">Bear Flag</span>` : ""}
          </div>
          ${deal.offer_guidance ? `<div class="deal-offer-line"><b>Offer:</b> ${esc(deal.offer_guidance)}</div>` : ""}
          <div class="deal-acts">
            <button class="act-btn approve" data-act="approved" title="Approve (A)">✓ Approve</button>
            <button class="act-btn watch" data-act="watching" title="Watch (W)">★ Watch</button>
            <button class="act-btn pass" data-act="pass-open" title="Pass (P)">✕ Pass</button>
          </div>
          <div class="pass-drawer" id="pass-drawer-${deal.id}">
            <span style="font-size:10px;color:var(--text-muted);width:100%;">Pass reason (saved to Hypothesis Ledger):</span>
            ${["Price/Basis", "Saturated Trade Area", "Low VPD/Ingress", "Zoning/Flood", "Owner Unlikely Seller"].map((r) =>
              `<button class="chip" data-pass-reason="${esc(r)}">${esc(r)}</button>`
            ).join("")}
          </div>
        </div>
      `;
    }).join("");

    feed.querySelectorAll(".deal-card").forEach((card) => {
      const idx = Number(card.dataset.idx);
      const deal = list[idx];
      card.addEventListener("click", (e) => {
        if (e.target.closest("button")) return;
        state.selectedDealIdx = idx;
        openParcelWorkbench(deal.canonical_id);
        renderRadarFeed();
      });
      card.querySelectorAll("[data-act]").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          const act = btn.dataset.act;
          if (act === "pass-open") {
            $(`pass-drawer-${deal.id}`).classList.toggle("open");
          } else {
            decideDeal(deal.id, act, null);
          }
        });
      });
      card.querySelectorAll("[data-pass-reason]").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          decideDeal(deal.id, "passed", btn.dataset.passReason);
        });
      });
    });
  }

  async function decideDeal(id, decision, reason) {
    const res = await fetch(`/api/ai/deals/${id}/decide`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision, reason }),
    });
    if (res.ok) {
      showToast(`Deal marked ${decision.toUpperCase()}`, decision === "approved" ? "bull" : decision === "passed" ? "bear" : "accent");
      await Promise.all([loadAiOverview(), refreshAiDealsLayer()]);
    }
  }

  // === MODE 2: EXPLORE (Unified 7-Scope Spatial Search + Map Pin Plotting) ===
  const SCOPE_SUBFILTERS = {
    parcels: [
      ["", "Any Zoning / Ownership"],
      ["sig:heir_estate", "★ Signal: Heirs / Estate Owned"],
      ["sig:excess_land_ios", "★ Signal: Excess-Land / IOS (<12% cov)"],
      ["sig:covered_land_teardown", "★ Signal: Covered-Land Teardown"],
      ["sig:out_of_state_long_hold", "★ Signal: Out-of-State Long Hold (10y+)"],
      ["sig:deq_dsca_hazmat", "★ Signal: NC DEQ Dry-Cleaner / Hazmat"],
      ["sig:deq_ust_site", "★ Signal: NC DEQ Active UST Tanks"],
      ["sig:warn_closure_corridor", "★ Signal: Near 2026 WARN Closure"],
      ["gov:any", "Gov: All Government Owned"],
      ["gov:federal", "Gov: Federal (USFS/DoD/VA/USPS)"],
      ["gov:state", "Gov: State (NC / NCDOT / UNC)"],
      ["gov:county", "Gov: County Government"],
      ["gov:municipal", "Gov: Municipal (City / Town)"],
      ["gov:school_district", "Gov: Public Schools / BOE"],
      ["gov:special_district", "Gov: Special Dist / Auth"],
      ["gov:tribal", "Gov: Tribal Government"],
      ["gov:non_gov", "Private Only (Exclude Gov)"],
      ["CG", "Zone: CG"],
      ["C-2", "Zone: C-2"],
      ["I-1", "Zone: I-1"],
      ["MU", "Zone: MU"],
    ],
    listings: [
      ["all", "All Listings (Comm + Ind + Res)"],
      ["cre", "All CRE (Comm + Ind + MF + Land)"],
      ["commercial", "Commercial (Retail / Office / Mixed)"],
      ["industrial", "Industrial / Warehouse / Flex"],
      ["residential", "Residential (SFR / Townhome / Condo)"],
      ["multifamily", "Multifamily"],
      ["land", "Land / Development Pads"],
    ],
    carwashes: [
      ["all", "All Statuses & Formats"],
      ["fmt:express_tunnel", "Format: Express Tunnels"],
      ["fmt:touch_free", "Format: Touch-Free"],
      ["fmt:self_serve", "Format: Self-Serve Bays"],
      ["fmt:gas_station_wash", "Format: Gas / C-Store"],
      ["fmt:hand_mobile", "Format: Hand / Mobile"],
      ["vin:new_wave_2022_plus", "Era: New Wave (2022+)"],
      ["vin:boom_2017_2021", "Era: Boom (2017–2021)"],
      ["vin:legacy", "Era: Legacy (Pre-2014)"],
      ["non_operating", "Status: Dark / Closed"],
      ["future_planned", "Status: Future / Planned"],
      ["active", "Status: Active Operating"],
    ],
    sales: [["365", "Last 12 Months"], ["730", "Last 2 Years"], ["1095", "Last 3 Years"], ["180", "Last 6 Months"]],
    tenants: [["", "All Categories"], ["car_wash", "Car Wash"], ["fast_food_restaurant", "QSR / Fast Food"], ["coffee_shop", "Coffee Shop"], ["gas_station", "Gas / C-Store"]],
    projects: [["all", "All Categories"], ["car_wash", "Car Wash"], ["qsr_retail", "QSR / Retail"], ["multifamily", "Multifamily"], ["subdivision", "Subdivision"], ["rezoning", "Rezoning"]],
    portfolios: [["all", "All Portfolio Tiers"], ["institutional", "Institutional"], ["large", "Large"], ["medium", "Medium"]],
    corporate: [
      ["all", "All Corporate / PE Types"],
      ["sfr_pe_landlord", "PE SFR Landlords"],
      ["homebuilder_landbank", "Homebuilders & Land"],
      ["retail_qsr_expansion", "Retail / QSR Expanders"],
      ["carwash_rollup", "Car Wash Roll-Ups"],
      ["self_storage_reit", "Self-Storage REITs"],
      ["industrial_hyperscale", "Tech & Industrial"],
      ["multifamily_reit", "Multifamily REITs"],
    ],
    strategies: [
      ["fix_and_flip", "Strategy: Residential Fix & Flip (70% MAO)"],
      ["large_building_cre_rental", "Strategy: Large Building CRE Rental (>=6k sf)"],
      ["multifamily_value_add", "Strategy: Multifamily Value-Add (2–50u)"],
      ["distressed_off_market", "Strategy: Distressed Off-Market (Tax/Viol/SBA)"],
      ["section8_cashflow", "Strategy: Section 8 Cash Flow (SAFMR)"],
      ["tax_credit_dev", "Strategy: Tax-Credit & OZ Redevelopment"],
      ["carwash_express", "Strategy: Express Car Wash Tunnels"],
      ["carwash_self_serve_tf", "Strategy: Self-Serve & Touch-Free Wash"],
      ["self_storage", "Strategy: Self-Storage (Independent)"],
      ["path_of_growth_land", "Strategy: Path-of-Growth Land (STIP + Builders)"],
    ],
    forecast: [
      ["all", "All 2–3 Yr Growth Tiers"],
      ["BOOM_AFFLUENT", "Tier: Boom + Affluent Wealth Shift"],
      ["BOOM_VOLUME", "Tier: Boom Roof-Count Surge"],
      ["JOB_CATALYST", "Tier: Major Job Catalyst"],
      ["RETAIL_SURGE", "Tier: Retail & QSR Surge"],
      ["STEADY_GROWTH", "Tier: Steady Growth"],
      ["HEADWIND_WARN", "Tier: WARN Layoff Headwind"],
    ],
    billboard_rules: [
      ["all", "All NC Cities & Counties (140)"],
      ["PROHIBITED_MORATORIUM", "⛔ Banned / Moratorium (Scarce Moat)"],
      ["CAP_AND_REPLACE_DIGITAL", "🔄 Cap-and-Replace Digital Credits"],
      ["ALLOWED_RESTRICTED", "✅ Still Allowed (New Permits Open)"],
    ],
    brands: [
      ["all", "All 65 Market-Driving Brands"],
      ["qsr", "🍔 Top 31 QSR / Coffee / Fast-Casual"],
      ["grocery_fuel", "🛒 Grocery & Fuel Anchors (14)"],
      ["big_box_anchor", "🏬 Big-Box & Home Improvement (10)"],
      ["hotel", "🏨 Major Hotel Chains (10)"],
    ],
    rentals: [
      ["all", "All Active NC Rentals"],
      ["sfr", "🏠 Single-Family Houses (SFR)"],
      ["th_condo", "🏘 Townhomes & Condos"],
      ["apt_mf", "🏢 Apartments & Multifamily"],
      ["price_cut", "📉 Rent Price Cuts"],
      ["leased", "✅ Recently Leased / Cleared"],
    ],
  };

  function setExploreScope(scope) {
    state.exploreScope = scope;
    document.querySelectorAll("#explore-scopes .scope-pill").forEach((b) => b.classList.toggle("active", b.dataset.scope === scope));
    const opts = SCOPE_SUBFILTERS[scope] || [["", "All"]];
    $("exp-subfilter").innerHTML = opts.map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join("");
    $("exp-absentee-wrap").style.display = scope === "parcels" ? "flex" : "none";
    runExploreSearch();
  }

  async function runExploreSearch() {
    const scope = state.exploreScope;
    const q = ($("exp-q").value || "").trim();
    const county = $("exp-county").value || "";
    const sub = $("exp-subfilter").value || "";
    const st = $("global-state").value || "37";
    const useBbox = $("exp-bbox").checked;
    const out = $("explore-results");
    out.innerHTML = `<div style="color:var(--accent);font-size:12px;padding:10px;">Searching ${esc(scope)}…</div>`;

    let url = "";
    const p = new URLSearchParams({ state_fips: st === "ALL" ? "37" : st, limit: "40" });
    if (county) p.set("county_fips", county);

    if (scope === "parcels") {
      if (sub && sub.startsWith("sig:")) {
        p.set("tag", sub.slice(4));
        url = `/api/opportunity-signals/search?${p}`;
      } else {
        if (q) {
          if (/^\d/.test(q)) p.set("address", q);
          else p.set("owner", q);
        }
        if (sub && sub.startsWith("gov:")) p.set("gov_level", sub.slice(4));
        else if (sub) p.set("zoning_code", sub);
        if ($("exp-absentee").checked) p.set("absentee_only", "true");
        if (useBbox) p.set("bbox", currentBboxParam());
        url = `/api/parcels/search?${p}`;
      }
    } else if (scope === "listings") {
      if (sub && sub !== "all") p.set("asset_class", sub);
      if (state.listingQualityFilter && state.listingQualityFilter !== "all") p.set("quality_tier", state.listingQualityFilter);
      p.set("sort_by", "quality");
      if (q) p.set("q", q);
      if (useBbox) p.set("bbox", currentBboxParam());
      p.set("limit", "60");
      url = `/api/listings/search?${p}`;
      if (!state.listingsSummaryCache) {
        fetch(`/api/listings/summary?state_fips=${st === "ALL" ? "37" : st}`)
          .then((r) => (r.ok ? r.json() : null))
          .then((s) => { if (s) { state.listingsSummaryCache = s; renderListingSummaryBanner(); } })
          .catch(() => {});
      }
    } else if (scope === "billboard_rules") {
      if (sub && sub !== "all") p.set("status", sub);
      if (q) p.set("q", q);
      p.set("limit", "150");
      url = `/api/billboards/ordinances?${p}`;
    } else if (scope === "brands") {
      if (sub && sub !== "all") p.set("sector", sub);
      if (q) p.set("q", q);
      p.set("limit", "80");
      url = `/api/brands/expansion?${p}`;
    } else if (scope === "carwashes") {
      if (sub && sub.startsWith("fmt:")) p.set("wash_format", sub.slice(4));
      else if (sub && sub.startsWith("vin:")) p.set("vintage_cohort", sub.slice(4));
      else if (sub && sub !== "all") p.set("lifecycle_status", sub);
      if (q) p.set("q", q);
      url = `/api/car-washes/search?${p}`;
    } else if (scope === "sales") {
      p.set("days", sub || "365");
      if (q) p.set("party", q);
      url = `/api/sales/search?${p}`;
    } else if (scope === "tenants") {
      if (q) p.set("q", q);
      if (sub) p.set("category", sub);
      url = `/api/tenants/search?${p}`;
    } else if (scope === "projects") {
      if (sub && sub !== "all") p.set("category", sub);
      if (q) p.set("q", q);
      url = `/api/projects/search?${p}`;
    } else if (scope === "portfolios") {
      if (q) p.set("q", q);
      if (sub && sub !== "all") p.set("tier", sub);
      url = `/api/portfolios/search?${p}`;
    } else if (scope === "corporate") {
      if (q) p.set("q", q);
      if (sub && sub !== "all") p.set("category", sub);
      url = `/api/corporate-buyers?${p}`;
    } else if (scope === "strategies") {
      const scode = sub || "section8_cashflow";
      url = `/api/strategies/${encodeURIComponent(scode)}/screen?${p}`;
    } else if (scope === "forecast") {
      if (sub && sub !== "all") p.set("tier", sub);
      url = `/api/growth-forecast/zips?${p}`;
    } else if (scope === "rentals") {
      if (q) p.set("q", q);
      if (sub === "price_cut") p.set("status", "price_cut");
      else if (sub === "leased") p.set("status", "leased");
      else if (sub && sub !== "all") p.set("property_type", sub);
      url = `/api/rentals/search?${p}`;
    }

    try {
      const res = await fetch(url);
      const d = await res.json();
      const items = d.items || d.results || [];
      if (!items.length) {
        out.innerHTML = `<div style="color:var(--text-muted);font-size:12px;padding:12px;">No matching ${esc(scope)} found.</div>`;
        map.getSource("search_results").setData(emptyFC());
        return;
      }

      // Plot geocoded results on map!
      const mapFeats = [];
      let summaryBarHtml = scope === "listings" ? `<div id="listings-summary-bar"></div>` : "";
      if (scope === "rentals") {
        const s = d.summary || {};
        const cal = d.calibration || null;
        summaryBarHtml = `
          <div style="margin-bottom:8px;padding:7px 9px;background:rgba(15,23,42,0.58);border:1px solid rgba(45,212,191,0.32);border-radius:8px;font-size:11px;">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;">
              <b style="color:#5eead4;">🏠 NC Rental Engine (Live Daily Tracking)</b>
              ${cal?.calibrated_mape_pct != null ? `<span class="pill bull num">MAPE ${cal.calibrated_mape_pct}%</span>` : ""}
            </div>
            <div class="chip-row" style="margin-bottom:4px;">
              <span class="pill accent num">${fmtNum(s.active_total || 0)} Active</span>
              <span class="pill num">SFR: ${fmtNum(s.active_sfr || 0)} (${s.median_sfr_rent ? fmtUsdFull(s.median_sfr_rent) : "—"})</span>
              <span class="pill num">TH/Condo: ${fmtNum(s.active_th_condo || 0)}</span>
              <span class="pill num">Apt/MF: ${fmtNum(s.active_apt_mf || 0)}</span>
              ${(s.leased_total || 0) > 0 ? `<span class="pill bull num">${fmtNum(s.leased_total)} Leased</span>` : ""}
            </div>
            ${cal ? `<div class="num" style="font-size:10px;color:var(--text-muted);">Backtest: n=${fmtNum(cal.sample_size)} · Med Err ${fmtUsdFull(cal.median_abs_error_usd)} · ${cal.within_15pct_rate}% within 15% · ${fmtNum(cal.snapshot_rows_count)} snapshots</div>` : ""}
          </div>
        `;
      }
      out.innerHTML = summaryBarHtml + items.map((it) => {
        const cid = it.canonical_id || "";
        const lat = it.latitude ?? it.lat;
        const lon = it.longitude ?? it.lon;
        let title = "", kpi = "", subline = "", meta = "";

        if (scope === "parcels") {
          title = it.situs_address || it.parcel_id;
          kpi = it.gov_level ? `🏛 ${it.gov_level.replace("_", " ").toUpperCase()}` : fmtUsd(it.assessed_total);
          subline = `${it.owner_name || "Unknown"} (${it.gov_agency_type ? it.gov_agency_type.replace(/_/g, " ") : (it.owner_type || "?")})`;
          meta = `${countyLabel(it.county_fips)} · ${it.lot_acres ? Number(it.lot_acres).toFixed(2) + " ac · " : ""}${it.zoning_code || "No zone"}${it.is_absentee ? " · Absentee" : ""}`;
        } else if (scope === "listings") {
          title = `${it.quality_grade ? "[" + it.quality_grade + " " + it.quality_score + "] " : ""}${it.address_raw || it.headline || "Listing"}`;
          kpi = it.asking_price
            ? fmtUsd(it.asking_price)
            : (it.lease_rate_psf ? `$${Number(it.lease_rate_psf).toFixed(2)}/sf${it.lease_type ? " " + it.lease_type : ""}` : "Call for Price");
          const ltypeStr = (it.listing_type || "for_sale").replace(/_/g, " ");
          const acLbl = (it.property_type || it.asset_class || "").toUpperCase();
          const infraTag = [
            it.has_cell_tower ? "📡 Cell Tower" : "",
            it.has_billboard ? "🪧 Billboard" : (it.billboard_eligible_new ? "🪧 BB Eligible" : ""),
            it.est_passive_rent_mo ? `+$${fmtNum(it.est_passive_rent_mo)}/mo` : "",
          ].filter(Boolean).join(" · ");
          subline = `${acLbl} · ${ltypeStr} · ${fmtListingSource(it.source_name)}${infraTag ? " · " + infraTag : ""}`;
          const mParts = [];
          if (it.verdict_summary) mParts.push(it.verdict_summary);
          if (it.city) mParts.push(it.city);
          if (it.building_sqft) mParts.push(`${fmtNum(it.building_sqft)} sf`);
          if (it.cap_rate) mParts.push(`${it.cap_rate}% Cap`);
          if (it.days_on_market != null) mParts.push(`${it.days_on_market} DOM`);
          meta = mParts.join(" · ");
        } else if (scope === "rentals") {
          title = it.address || it.property_name || "NC Rental";
          kpi = it.rent_min && it.rent_max && it.rent_max > it.rent_min * 1.02
            ? `${fmtUsdFull(it.rent_min)}–${fmtUsdFull(it.rent_max)}/mo`
            : `${fmtUsdFull(it.rent_mid)}/mo`;
          const pLbl = (it.property_type || "sfr").replace(/_/g, " ").toUpperCase();
          subline = `${pLbl} · ${it.beds_min != null ? it.beds_min + "bd" : "?"} / ${it.baths_min != null ? it.baths_min + "ba" : "?"}${it.sqft_min ? " · " + fmtNum(it.sqft_min) + " sf" : ""}${it.rent_psf_monthly ? " ($" + Number(it.rent_psf_monthly).toFixed(2) + "/sf)" : ""}`;
          meta = `${it.city || ""}${it.zip5 ? " " + it.zip5 : ""} · ${it.status === "leased_or_delisted" ? "✅ Leased" : it.days_on_market + "d tracked"}${it.price_cut_count > 0 ? " · 📉 " + it.price_change_pct + "%" : ""} · ${it.feed_source || "Redfin"}`;
        } else if (scope === "billboard_rules") {
          const stBadge = it.ordinance_status === "PROHIBITED_MORATORIUM"
            ? "⛔ BANNED"
            : it.ordinance_status === "CAP_AND_REPLACE_DIGITAL"
            ? "🔄 CAP & REPLACE"
            : "✅ ALLOWED";
          title = `${it.jurisdiction_name}`;
          kpi = `${stBadge} (${fmtNum(it.existing_ncdot_billboards)} signs)`;
          subline = `Spacing: ${it.min_spacing_interstate_ft || 500}ft Interstate / ${it.min_spacing_primary_ft || 300}ft Primary · Max ${it.max_height_ft || 50}ft / ${it.max_area_sqft || 672}sf · Digital: ${it.digital_allowed ? "Yes" : "No"}`;
          meta = `${it.eligible_zoning_summary} · ${it.ordinance_citation} · ${it.scarcity_investment_thesis}`;
        } else if (scope === "brands") {
          const paceTag = it.pace_vs_plan_status === "SURGING_AHEAD"
            ? "🔥 SURGING"
            : it.pace_vs_plan_status === "ON_PACE"
            ? "✅ ON PACE"
            : it.pace_vs_plan_status === "RAMPING_WHITE_SPACE"
            ? "🎯 WHITE SPACE"
            : "⚖ SELECTIVE";
          title = `${it.brand_name}${it.ticker ? " (" + it.ticker + ")" : ""}`;
          kpi = `${fmtNum(it.existing_nc_locations)} NC · +${it.planned_announced_count + it.recent_additions_24m} Pipe`;
          subline = `${(it.saturation_tier || "").replace(/_/g, " ")} (${it.nc_stores_per_1m_pop}/1M) · ${paceTag} (${it.pace_vs_plan_pct}% of ${it.stated_annual_nc_target}/yr plan)`;
          const wsTop = (it.top_whitespace_zips_json || []).slice(0, 3).map((w) => `${w.city || w.zip5} ${w.zip5}`).join(", ");
          meta = `${it.target_prototype_summary}${wsTop ? " · 🎯 Next: " + wsTop : ""}`;
        } else if (scope === "carwashes") {
          title = it.brand_name || it.name || "Car Wash";
          const fm = WASH_FORMAT_META[it.wash_format] || WASH_FORMAT_META.unknown;
          const ot = fmtOpenedText(it.opened_year, it.opened_is_pre_2014, it.lifecycle_status);
          kpi = `${fm.short}${ot ? " · " + ot : ""}`;
          subline = `${(it.lifecycle_status || "").replace("_", " ").toUpperCase()} · ${it.address || ""}${it.city ? ", " + it.city : ""}`;
          meta = `${countyLabel(it.county_fips)}${it.direct_vpd ? " · " + fmtNum(it.direct_vpd) + " VPD" : ""}${it.owner_name ? " · " + it.owner_name : ""}`;
        } else if (scope === "sales") {
          title = it.situs_address || it.grantee_name || "Deed Sale";
          kpi = fmtUsd(it.allocated_price || it.total_consideration);
          subline = `${it.grantor_name || "?"} → ${it.grantee_name || "?"}`;
          meta = `${it.sale_date || it.recording_date || ""} · ${countyLabel(it.county_fips)}`;
        } else if (scope === "tenants") {
          title = it.brand_name || it.name;
          kpi = it.primary_category || "POI";
          subline = `${it.address || ""}${it.city ? ", " + it.city : ""}`;
          meta = `${it.owner_name || ""}${it.assessed_total ? " · " + fmtUsd(it.assessed_total) : ""}`;
        } else if (scope === "projects") {
          title = it.project_name || it.project_category || "Project";
          kpi = it.valuation ? fmtUsd(it.valuation) : (it.project_status || "");
          subline = `${it.address || ""}${it.city ? ", " + it.city : ""}`;
          meta = `${it.project_category || ""} · ${it.submitted_date || it.status_date || ""}`;
        } else if (scope === "portfolios") {
          title = it.display_name || it.owner_name_norm;
          kpi = `${fmtNum(it.parcel_count)} lots`;
          subline = `Total Assessed: ${fmtUsd(it.total_assessed_value)} · ${it.counties_count} counties`;
          meta = `Tier: ${it.portfolio_tier || ""} · Absentee: ${it.absentee_count || 0}`;
        } else if (scope === "corporate") {
          title = `${it.parent_name}${it.ticker ? " (" + it.ticker + ")" : ""}`;
          kpi = `${fmtNum(it.parcel_count)} lots`;
          subline = `${fmtUsd(it.total_assessed_usd)} · ${fmtNum(it.total_acres)} ac · ${it.entity_variant_count} shell LLCs`;
          meta = `${(it.category || "").replace(/_/g, " ")} · 12m buys: ${fmtNum(it.acquisitions_12m)} (${fmtUsd(it.acquisitions_12m_usd)})`;
        } else if (scope === "strategies") {
          title = it.name || it.address || "Opportunity";
          kpi = it.est_net_profit_usd != null
            ? `+${fmtUsd(it.est_net_profit_usd)} Flip`
            : (it.price_psf != null && it.est_cap_rate_pct != null)
            ? `${it.est_cap_rate_pct}% Cap · $${it.price_psf}/sf`
            : it.price_per_unit != null
            ? `${fmtUsd(it.price_per_unit)}/unit`
            : it.distress_score != null
            ? `Distress ${it.distress_score}`
            : it.safmr_110_yield_pct != null
            ? `${it.safmr_110_yield_pct}% S8 Yield`
            : it.incentive_stack_score != null
            ? `Stack ${it.incentive_stack_score}★`
            : it.est_nrsf != null
            ? `${fmtNum(it.est_nrsf)} NRSF`
            : it.asking_price != null
            ? fmtUsd(it.asking_price)
            : (it.direct_vpd ? `${fmtNum(it.direct_vpd)} VPD` : "Target");
          subline = `${it.address || ""}${it.city ? ", " + it.city : ""}${it.asking_price ? " · Ask " + fmtUsd(it.asking_price) : (it.assessed_total ? " · Assd " + fmtUsd(it.assessed_total) : "")}`;
          const tags = [];
          if (it.mao_70_usd != null) tags.push(`MAO ${fmtUsd(it.mao_70_usd)}`);
          if (it.est_arv != null) tags.push(`ARV ${fmtUsd(it.est_arv)}`);
          if (it.avm_discount_pct != null) tags.push(`-${it.avm_discount_pct}% AVM`);
          if (it.building_sqft != null && it.price_psf != null) tags.push(`${fmtNum(it.building_sqft)} sf`);
          if (it.asset_class && it.price_psf != null) tags.push(it.asset_class.toUpperCase());
          if (it.pop_growth_4y != null) tags.push(`Pop ${it.pop_growth_4y >= 0 ? "+" : ""}${it.pop_growth_4y}%`);
          if (it.hud_fmr_2br && it.price_per_unit != null) tags.push(`2BR SAFMR $${it.hud_fmr_2br}`);
          if (it.tax_status === "tax_foreclosure") tags.push("TAX FORECLOSURE");
          else if (it.tax_status) tags.push("Tax Delq");
          if (it.has_sba_chargeoff) tags.push("SBA CHARGE-OFF");
          if (it.open_violation_count > 0) tags.push(`${it.open_violation_count} Violations`);
          if (it.motivation_score != null && it.distress_score != null) tags.push(`Motiv ${Math.round(it.motivation_score)}`);
          if (it.is_opportunity_zone) tags.push("OZ");
          if (it.is_lihtc_qct) tags.push("QCT");
          if (it.is_hud_dda) tags.push("DDA 30%");
          if (it.is_historic) tags.push("Historic 40%");
          if (it.nearest_stip_project) tags.push("STIP " + it.nearest_stip_project);
          if (it.county_builder_retail_buys_12m) tags.push(`${it.county_builder_retail_buys_12m} builder buys/12m`);
          if (it.hud_fmr_3br) tags.push(`3BR SAFMR $${it.hud_fmr_3br}`);
          meta = tags.join(" · ") || `${countyLabel(it.county_fips)}${it.direct_vpd ? " · " + fmtNum(it.direct_vpd) + " VPD" : ""}`;
        } else if (scope === "forecast") {
          title = `${it.zip5} · ${it.city || countyLabel(it.county_fips)}`;
          kpi = `Score ${it.growth_forecast_score} · ${(it.forecast_tier || "").replace(/_/g, " ")}`;
          subline = `+${fmtNum(it.est_new_residents_2_3yr)} est. res · ${it.net_jobs_2_3yr >= 0 ? "+" : ""}${fmtNum(it.net_jobs_2_3yr)} net jobs · ${it.incoming_retail_projects} retail`;
          const cats = (it.top_catalysts_json || []).slice(0, 2).map((c) => c.name).filter(Boolean).join(", ");
          meta = `${it.wealth_shift_label || ""}${cats ? " · Next: " + cats : ""}`;
        }

        if (lat != null && lon != null) {
          mapFeats.push({
            type: "Feature",
            geometry: { type: "Point", coordinates: [Number(lon), Number(lat)] },
            properties: { cid, title, sub: subline },
          });
        }
        const provLink = it.listing_url ? `
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-top:5px;padding-top:4px;border-top:1px solid var(--border-subtle);font-size:10.5px;">
            <span style="color:var(--text-muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
              ${esc(fmtListingSource(it.source_name))}${it.mls_number ? " · MLS #" + esc(it.mls_number) : ""}${it.last_seen_date || it.last_seen_at ? " · " + esc(fmtDateShort(it.last_seen_date || it.last_seen_at)) : ""}
            </span>
            <a href="${esc(it.listing_url)}" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation()" style="color:var(--accent);font-weight:600;text-decoration:none;white-space:nowrap;">
              Original Listing (${esc(fmtHost(it.listing_url) || "source")}) ↗
            </a>
          </div>` : "";
        return `
          <div class="entity-card" data-cid="${esc(cid)}" data-lon="${lon ?? ""}" data-lat="${lat ?? ""}" data-pcode="${scope === "corporate" ? esc(it.parent_code) : ""}" data-bcode="${scope === "brands" ? esc(it.brand_code) : ""}" data-owner="${scope === "portfolios" ? esc(it.display_name || it.owner_name_norm) : ""}">
            <div class="ec-row1">
              <span class="ec-title">${esc(title)}</span>
              <span class="ec-kpi">${esc(kpi)}</span>
            </div>
            <div class="ec-sub">${esc(subline)}</div>
            <div class="ec-meta">${esc(meta)}</div>
            ${provLink}
          </div>
        `;
      }).join("");

      map.getSource("search_results").setData({ type: "FeatureCollection", features: mapFeats });
      if (scope === "listings") renderListingSummaryBanner();
      out.querySelectorAll(".entity-card").forEach((el) => {
        el.onclick = () => {
          if (el.dataset.bcode) {
            openBrandDeepDive(el.dataset.bcode);
            return;
          }
          if (el.dataset.pcode) {
            state.corpParentFilter = el.dataset.pcode;
            state.corpCatFilter = "all";
            if ($("lyr-corp")) $("lyr-corp").checked = true;
            updateActiveLayerBadge();
            refreshViewportLayers();
            showToast("Filtered map to " + el.querySelector(".ec-title").textContent + " holdings", "accent");
            return;
          }
          if (el.dataset.owner) {
            $("exp-q").value = el.dataset.owner;
            setExploreScope("parcels");
            return;
          }
          if (el.dataset.cid) openParcelWorkbench(el.dataset.cid);
          else if (el.dataset.lon && el.dataset.lat) {
            if (scope === "forecast" && $("lyr-growth-pipe")) {
              $("lyr-growth-pipe").checked = true;
              updateActiveLayerBadge();
            }
            flySmart(el.dataset.lon, el.dataset.lat, scope === "forecast" ? 12.8 : 16);
          }
        };
      });
    } catch (_) {
      out.innerHTML = `<div style="color:var(--sem-bear-fg);font-size:12px;padding:10px;">Search failed.</div>`;
    }
  }

  // === MODE 3: INTEL (Parcel-Aware Copilot + NC Building Codes) ===
  function syncCopilotScopeUI() {
    const box = $("copilot-scope");
    const p = state.activeParcel?.dossier?.parcel;
    if (p && state.copilotScoped) {
      $("copilot-scope-lbl").textContent = `📍 Scoped: ${p.situs_address || p.parcel_id} (${p.situs_city || "NC"})`;
      box.classList.add("active");
    } else {
      box.classList.remove("active");
    }
  }

  async function sendCopilot(customQ) {
    const inp = $("copilot-input");
    const q = (customQ ?? inp.value).trim();
    if (!q) return;
    inp.value = "";
    const thread = $("copilot-thread");
    const userDiv = document.createElement("div");
    userDiv.className = "chat-msg user";
    userDiv.textContent = q;
    thread.appendChild(userDiv);

    const botDiv = document.createElement("div");
    botDiv.className = "chat-msg";
    botDiv.innerHTML = `<span style="color:var(--accent);">Querying live NC Property Graph &amp; Owner Intelligence…</span>`;
    thread.appendChild(botDiv);
    thread.scrollTop = thread.scrollHeight;

    try {
      const cid = state.copilotScoped ? state.activeParcel?.dossier?.parcel?.canonical_id || null : null;
      const res = await fetch("/api/ai/copilot", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: q, canonical_id: cid }),
      });
      const d = await res.json();
      const chips = (d.parcels || []).map((pr) =>
        `<span style="display:inline-flex;gap:3px;margin:4px 4px 0 0;">
          <button class="chip active-filter" data-open-cid="${esc(pr.canonical_id)}">${esc(pr.label)}</button>
          <button class="chip" style="border-color:var(--sem-planned-bd);color:var(--sem-planned-fg);" data-ai-cid="${esc(pr.canonical_id)}">+7-Desk</button>
        </span>`
      ).join("");
      botDiv.innerHTML = `<div>${esc(d.answer || "No answer returned.")}</div>${chips ? `<div style="margin-top:6px;padding-top:6px;border-top:1px solid var(--border-subtle);">${chips}</div>` : ""}`;
      botDiv.querySelectorAll("[data-open-cid]").forEach((b) => { b.onclick = () => openParcelWorkbench(b.dataset.openCid); });
      botDiv.querySelectorAll("[data-ai-cid]").forEach((b) => { b.onclick = () => { openParcelWorkbench(b.dataset.aiCid).then(() => triggerOnDemandAiReview()); }; });
    } catch (_) {
      botDiv.innerHTML = `<span style="color:var(--sem-bear-fg);">Copilot request failed.</span>`;
    }
    thread.scrollTop = thread.scrollHeight;
  }

  async function runCodeSearch(prefillQ) {
    if (prefillQ != null) $("code-q").value = prefillQ;
    const q = ($("code-q").value || "").trim();
    if (!q) return;
    const fam = $("code-family").value;
    const p = new URLSearchParams({ q, limit: "25" });
    if (fam) p.set("code_family", fam);
    const out = $("code-results");
    out.innerHTML = `<div style="color:var(--accent);font-size:12px;">Searching NC Building Codes…</div>`;
    const res = await fetch(`/api/codes/search?${p}`);
    const d = await res.json();
    const items = d.items || [];
    if (!items.length) {
      out.innerHTML = `<div style="color:var(--text-muted);font-size:12px;">No code sections matched "${esc(q)}".</div>`;
      return;
    }
    out.innerHTML = items.map((it) => `
      <div class="entity-card">
        <div class="ec-row1">
          <span class="ec-title">${esc(it.section_num)} · ${esc(it.heading || it.code_family)}</span>
          <span class="pill accent">${esc(it.code_family)}</span>
        </div>
        <div style="font-size:11px;color:var(--text-secondary);margin-top:4px;">${esc((it.excerpt || "").slice(0, 260))}</div>
      </div>
    `).join("");
  }

  function isCarwashRelevantParcel(p, enr, d) {
    const cwSt = enr?.current_use_and_tenants?.carwash_status || d?.carwash_profile?.lifecycle_status;
    if (cwSt || d?.carwash_profile) return true;
    const uc = (p?.use_category || "").toLowerCase();
    return uc === "commercial" || uc === "industrial" || uc === "mixed_use" || uc === "vacant";
  }

  // === ZONE 3: EXECUTIVE DEAL & PARCEL WORKBENCH (5 Sub-Tabs + Live Offer Calculator) ===
  async function openParcelWorkbench(canonicalId, defaultTab = null) {
    state.workbenchOpen = true;
    document.body.classList.add("workbench-open");
    if (defaultTab) state.wbTab = defaultTab;

    $("wb-content").innerHTML = `<div style="padding:20px;color:var(--accent);font-size:12.5px;">Loading Executive Deal Workbench…</div>`;

    const [dosRes, netRes, compRes, riRes, rentEstRes] = await Promise.all([
      fetch(`/api/parcels/${encodeURIComponent(canonicalId)}`),
      fetch(`/api/identity/parcel/${encodeURIComponent(canonicalId)}`),
      fetch(`/api/parcels/${encodeURIComponent(canonicalId)}/comps?radius_miles=2.5&days=1095&limit=15`),
      fetch(`/api/parcels/${encodeURIComponent(canonicalId)}/rent-incentives`),
      fetch(`/api/parcels/${encodeURIComponent(canonicalId)}/rent-estimate`),
    ]);
    if (!dosRes.ok) {
      $("wb-content").innerHTML = `<div style="padding:20px;color:var(--sem-bear-fg);">Parcel not found.</div>`;
      return;
    }
    const dossier = await dosRes.json();
    const ownerNet = netRes.ok ? await netRes.json() : {};
    const compData = compRes.ok ? await compRes.json() : { comps: [] };
    const rentIncentives = riRes.ok ? await riRes.json() : null;
    const rentEst = rentEstRes.ok ? await rentEstRes.json() : null;

    const p = dossier.parcel;
    const showCw = isCarwashRelevantParcel(p, dossier.enrichment, dossier);
    // Only fetch car wash market dynamics & 5mi rival car washes for commercial/industrial/vacant/car-wash parcels!
    let marketDyn = null;
    let rivals = [];
    if (showCw && p.latitude != null && p.longitude != null) {
      const dLat = 5 / 69.0;
      const dLon = 5 / (69.0 * Math.cos((Number(p.latitude) * Math.PI) / 180));
      const rBbox = `${(Number(p.longitude) - dLon).toFixed(4)},${(Number(p.latitude) - dLat).toFixed(4)},${(Number(p.longitude) + dLon).toFixed(4)},${(Number(p.latitude) + dLat).toFixed(4)}`;
      try {
        const [mktRes, rRes] = await Promise.all([
          fetch(`/api/car-washes/market-dynamics?canonical_id=${encodeURIComponent(canonicalId)}&radius_miles=5`),
          fetch(`/api/map/car-washes?bbox=${rBbox}&state_fips=${p.state_fips || "37"}&limit=100`),
        ]);
        if (mktRes.ok) marketDyn = await mktRes.json();
        if (rRes.ok) rivals = (await rRes.json()).features || [];
      } catch (_) {}
    }

    state.activeParcel = {
      dossier,
      ownerNet,
      comps: compData.comps || [],
      rivals,
      marketDyn,
      rentIncentives,
      rentEst,
      improvements: null,
      selectedDeskCode: null,
    };

    // Seed Offer Calculator intelligently from live parcel data
    const ask = dossier.listings?.[0]?.asking_price ? Number(dossier.listings[0].asking_price) : null;
    const avm = dossier.enrichment?.valuation_deal?.avm_value ? Number(dossier.enrichment.valuation_deal.avm_value) : null;
    const assd = p.assessed_total ? Number(p.assessed_total) : 500000;
    const compMed = computeCompMedian(state.activeParcel.comps);
    const seedOffer = Math.round(((compMed || avm || ask || assd) * 0.85) / 10000) * 10000;
    state.calcInputs = { offer: Math.max(50000, seedOffer), capex: 250000, noi: Math.round((seedOffer + 250000) * 0.11 / 1000) * 1000 };
    seedLeverageChecklist();

    state.copilotScoped = true;
    syncCopilotScopeUI();
    flySmart(p.longitude, p.latitude, 16.5);
    renderDealStage();
    renderWorkbench();

    // Update URL query cleanly without page reload
    const u = new URL(window.location.href);
    u.searchParams.set("parcel", canonicalId);
    window.history.replaceState({}, "", u.toString());
  }

  function computeCompMedian(comps) {
    const prices = (comps || []).map((c) => Number(c.last_sale_price)).filter((x) => !isNaN(x) && x > 0).sort((a, b) => a - b);
    if (!prices.length) return null;
    const mid = Math.floor(prices.length / 2);
    return prices.length % 2 ? prices[mid] : (prices[mid - 1] + prices[mid]) / 2;
  }

  function computeDebtFloor(ownerNet) {
    let total = 0;
    const parts = [];
    for (const td of ownerNet?.tax_delinquency || []) {
      const a = Number(td.amount_due || 0);
      total += a;
      if (a > 0) parts.push(`Tax ${fmtUsd(a)}`);
    }
    for (const s of ownerNet?.sba_loans || []) {
      if (String(s.loan_status || "").toUpperCase().includes("P I F")) continue;
      const a = Number(s.gross_approval_usd || 0);
      total += a;
      if (a > 0) parts.push(`SBA ${s.program.toUpperCase()} ${fmtUsd(a)}`);
    }
    for (const c of ownerNet?.cmbs_loans || []) {
      const a = Number(c.evidence_json?.loan_balance || 0);
      total += a;
      if (a > 0) parts.push(`CMBS ${fmtUsd(a)}`);
    }
    return { total, summary: parts.slice(0, 2).join(" + ") || "None recorded" };
  }

  function buildLeverageItems() {
    const ap = state.activeParcel;
    if (!ap) return [];
    const p = ap.dossier.parcel;
    const enr = ap.dossier.enrichment || {};
    const cl = ap.ownerNet?.cluster || {};
    const items = [];
    if (enr.current_use_and_tenants?.carwash_status === "non_operating") items.push({ id: "dark", label: "Dark / Non-Operating Car Wash (zero current cashflow)", auto: true });
    if ((ap.ownerNet?.tax_delinquency || []).length) items.push({ id: "tax", label: `Tax Delinquent (${fmtUsd(cl.tax_delinquent_total_usd)} due across cluster)`, auto: true });
    if (cl.sba_chargeoff_flag || cl.cmbs_distress_flag) items.push({ id: "debt", label: "SBA Charge-Off or CMBS Watchlist/Special Servicing", auto: true });
    if (cl.estimated_principal_age && cl.estimated_principal_age >= 65) items.push({ id: "age", label: `Succession Window (Principal Age ~${cl.estimated_principal_age})`, auto: true });
    if (enr.derived_metrics?.hold_years >= 12) items.push({ id: "hold", label: `Long Hold (${enr.derived_metrics.hold_years} yrs — low cost basis / seller-carry angle)`, auto: true });
    if (p.is_absentee) items.push({ id: "abs", label: `Absentee Owner (${p.mail_city || ""}, ${p.mail_state || ""})`, auto: true });
    if (cl.sales_last_24m > cl.acquisitions_last_24m) items.push({ id: "sell", label: `Active Net Seller (${cl.sales_last_24m} sales vs ${cl.acquisitions_last_24m} buys in 24m)`, auto: true });
    if (cl.price_cuts_count >= 1) items.push({ id: "cut", label: `Price Cut Recorded on Sister Listing`, auto: true });
    if (isCarwashRelevantParcel(p, enr, ap.dossier)) {
      const plannedRivals = (ap.rivals || []).filter((f) => f.properties?.status === "future_planned").length;
      if (plannedRivals > 0) items.push({ id: "rival", label: `${plannedRivals} New Rival Car Wash(es) Planned <5mi (downside anchor)`, auto: false });
    }
    if (!items.length) items.push({ id: "clean", label: "Clean Off-Market Basis — Anchor to 2.5mi Land/Sales Comps", auto: true });
    return items;
  }

  function seedLeverageChecklist() {
    state.leverageChecked = new Set(buildLeverageItems().filter((i) => i.auto).map((i) => i.id));
  }

  function renderWorkbench() {
    const ap = state.activeParcel;
    if (!ap) return;
    const d = ap.dossier;
    const p = d.parcel;
    const enr = d.enrichment || {};
    const cl = ap.ownerNet?.cluster;
    const debt = computeDebtFloor(ap.ownerNet);
    const compMed = computeCompMedian(ap.comps);
    const ask = d.listings?.[0]?.asking_price ? Number(d.listings[0].asking_price) : null;
    const avm = enr.valuation_deal?.avm_value ? Number(enr.valuation_deal.avm_value) : null;
    const vpd = enr.traffic?.direct_vpd;
    const cwStatus = enr.current_use_and_tenants?.carwash_status || d.carwash_profile?.lifecycle_status;
    const cwFmt = d.carwash_profile?.wash_format || enr.current_use_and_tenants?.carwash_format;
    const cwTf = Boolean(d.carwash_profile?.is_touch_free || enr.current_use_and_tenants?.carwash_is_touch_free);
    const cwUst = Boolean(d.carwash_profile?.has_fuel_ust || enr.current_use_and_tenants?.carwash_has_fuel_ust);

    // Conditional Red-Flag / Status Strip
    const flags = [];
    if (cwStatus === "non_operating") flags.push(`<span class="pill distress">DARK CAR WASH</span>`);
    else if (cwStatus === "active") flags.push(`<span class="pill bull">ACTIVE CAR WASH</span>`);
    else if (cwStatus === "future_planned") flags.push(`<span class="pill planned">PLANNED CAR WASH</span>`);
    if (cwFmt && cwFmt !== "unknown") flags.push(fmtWashBadge(cwFmt, cwTf));
    if (d.carwash_profile?.opened_year || d.carwash_profile?.opened_is_pre_2014) {
      flags.push(fmtOpenedBadge(d.carwash_profile.opened_year, d.carwash_profile.opened_is_pre_2014, cwStatus));
    }
    if (cwUst) flags.push(`<span class="pill distress">FUEL / UST</span>`);
    if (d.corporate_parent) {
      flags.push(`<span class="pill planned">🏢 ${esc(d.corporate_parent.parent_name)}${d.corporate_parent.ticker ? " (" + esc(d.corporate_parent.ticker) + ")" : ""}</span>`);
    }
    if (p.gov_level) {
      flags.push(fmtGovBadge(p.gov_level, p.gov_agency_type));
    }
    if (p.use_category && USE_CAT_META[p.use_category]) {
      const um = USE_CAT_META[p.use_category];
      flags.push(`<span class="pill" style="border-color:${um.color}66;color:${um.color};">${esc(um.lbl.toUpperCase())}</span>`);
    }
    if (p.use_mix_summary) {
      flags.push(`<span class="pill" style="border-color:#14b8a666;color:#2dd4bf;">🏗 ${esc(p.use_mix_summary)}</span>`);
    }
    if (p.planned_use_mix_summary) {
      flags.push(`<span class="pill planned">⏩ PLANNED: ${esc(p.planned_use_mix_summary)}</span>`);
    }
    if (p.map_label) {
      flags.push(`<span class="pill accent">🏷 ${esc(p.map_label)}</span>`);
    }
    const of = d.opportunity_flags;
    if (of) {
      if (of.is_heir_estate) flags.push(`<span class="pill distress">🏚 HEIR / ESTATE</span>`);
      if (of.is_excess_land_ios) flags.push(`<span class="pill bull">🚛 EXCESS LAND / IOS${of.excess_land_coverage_pct != null ? " (" + of.excess_land_coverage_pct + "% cov)" : ""}</span>`);
      if (of.is_covered_land_teardown) flags.push(`<span class="pill planned">🏗 COVERED-LAND TEARDOWN</span>`);
      if (of.is_out_of_state_long_hold) flags.push(`<span class="pill accent">✈ OUT-OF-STATE 10Y+ HOLD</span>`);
      if (of.has_deq_ust) flags.push(`<span class="pill distress">⛽ NC DEQ UST</span>`);
      if (of.has_deq_dsca_or_hazmat) flags.push(`<span class="pill bear">☣ DEQ DSCA / HAZMAT</span>`);
      if (of.near_warn_closure_3mi) flags.push(`<span class="pill bear" title="${esc(of.warn_company_label || "")}">📉 WARN CLOSURE &lt;2MI</span>`);
      if (of.nearest_substation_mi != null && of.nearest_substation_mi <= 2.0) flags.push(`<span class="pill bull num">⚡ ${of.nearest_substation_mi}mi · ${of.nearest_substation_kv || "100+"}kV SUB</span>`);
    }
    const primaryListing = (d.listings || [])[0] || null;
    if (ask) flags.push(`<span class="pill accent">FOR SALE ${fmtUsd(ask)}${primaryListing?.source_name ? " · " + esc(fmtListingSource(primaryListing.source_name)) : ""}</span>`);
    if (cl?.has_tax_foreclosure_flag) flags.push(`<span class="pill bear">TAX FORECLOSURE</span>`);
    else if (p.tax_delinquent_flag || (ap.ownerNet?.tax_delinquency || []).length) flags.push(`<span class="pill bear">TAX DELINQUENT</span>`);
    if (p.open_violation_count && Number(p.open_violation_count) > 0) flags.push(`<span class="pill bear">${p.open_violation_count} CODE VIOLATION${p.open_violation_count > 1 ? "S" : ""}</span>`);
    if (cl?.sba_chargeoff_flag) flags.push(`<span class="pill bear">SBA CHARGE-OFF</span>`);
    if (p.is_sfha) flags.push(`<span class="pill distress">SFHA FLOOD ${esc(p.fema_flood_zone || "")}</span>`);
    if (d.community_floodplain?.in_community_floodway) flags.push(`<span class="pill bear">🌊 COMMUNITY FLOODWAY</span>`);
    else if (d.community_floodplain?.in_community_floodplain) flags.push(`<span class="pill distress">🌊 COMMUNITY FLOODPLAIN</span>`);
    if (d.local_historic) {
      const lh = d.local_historic;
      const hCls = (lh.demo_stay_risk === "365d_contributing_stay" || lh.demo_stay_risk === "local_landmark") ? "bear" : "planned";
      const hLbl = lh.is_local_landmark
        ? `🏛 LOCAL LANDMARK: ${lh.district_name}`
        : lh.is_surveyed_contributing
        ? `🏛 HDO CONTRIBUTING: ${lh.district_name} (365d Stay)`
        : `🏛 LOCAL HDO: ${lh.district_name} (${lh.overlay_code || "HDO"})`;
      flags.push(`<span class="pill ${hCls}">${esc(hLbl)}</span>`);
    }
    if (d.building_conditions?.asbestos_era_risk === "high") flags.push(`<span class="pill distress">⚠ PRE-1978 ASBESTOS/LEAD ERA</span>`);
    if (d.internet_broadband) {
      const ib = d.internet_broadband;
      const spdLbl = ib.max_down_mbps >= 1000 ? `${(ib.max_down_mbps / 1000).toFixed(ib.max_down_mbps % 1000 ? 1 : 0)} Gbps` : `${ib.max_down_mbps} Mbps`;
      if (ib.fiber_available) flags.push(`<span class="pill bull">⚡ FIBER · ${spdLbl}</span>`);
      else if (ib.cable_available) flags.push(`<span class="pill accent">📶 CABLE · ${spdLbl}</span>`);
      else if (ib.fixed_wireless_available) flags.push(`<span class="pill planned">📡 5G FWA · ${spdLbl}</span>`);
      else flags.push(`<span class="pill bear">🛰 SATELLITE ONLY</span>`);
    }
    if (d.power_grid) {
      const pg = d.power_grid;
      if (pg.utility?.utility_name) {
        const shortU = String(pg.utility.utility_name).replace(/\s*-\s*\(NC\)/i, "").replace(/,?\s*LLC\.?$/i, "").slice(0, 22);
        const rTag = pg.utility.com_rate_cents_kwh != null ? ` · ${Number(pg.utility.com_rate_cents_kwh).toFixed(1)}¢` : "";
        flags.push(`<span class="pill accent">🔌 ${esc(shortU)}${rTag}</span>`);
      }
      if (pg.hv_easement_risk) flags.push(`<span class="pill distress">⚠ HV TRANSMISSION ROW</span>`);
      if (pg.three_phase_curb_proof) flags.push(`<span class="pill bull">🔋 3-PHASE CURB PROOF</span>`);
    }
    if (d.public_assistance?.nonprofit_land_owner?.is_land_rich_rev_light) {
      flags.push(`<span class="pill accent">⛪ LAND-RICH NON-PROFIT INFILL</span>`);
    }
    if (d.alt_microlocation?.nearest_fire_station?.iso_rural_surcharge_risk) {
      flags.push(`<span class="pill bear">🚒 FIRE &gt;5mi (ISO RISK)</span>`);
    }
    if (d.alt_microlocation?.nearest_rail_transit && Number(d.alt_microlocation.nearest_rail_transit.dist_mi) <= 0.6) {
      flags.push(`<span class="pill bull">🚈 LYNX RAIL ${d.alt_microlocation.nearest_rail_transit.dist_mi}mi</span>`);
    }
    if (d.retail_quality) {
      const rq = d.retail_quality;
      const rCls = rq.score >= 65 ? "bull" : rq.score <= 35 ? "bear" : "accent";
      flags.push(`<span class="pill ${rCls}">🏪 RETAIL ${esc(rq.grade)} (${Math.round(rq.score)}/100) · ~$${Number(rq.est_retail_nnn_psf).toFixed(0)}/sf</span>`);
    }
    if (enr.incentives?.is_opportunity_zone) flags.push(`<span class="pill bull">OPPORTUNITY ZONE</span>`);
    if (p.is_absentee) flags.push(`<span class="pill">ABSENTEE</span>`);

    const showCw = isCarwashRelevantParcel(p, enr, d);
    const activeRivals3 = showCw ? (ap.rivals || []).filter((f) => f.properties?.status === "active" && f.properties?.cid !== p.canonical_id).length : 0;
    const avmDelta = ask && avm ? `${Math.round(((avm - ask) / ask) * 100)}% vs Ask` : (enr.valuation_deal?.avm_confidence ? `${Math.round(enr.valuation_deal.avm_confidence * 100)}% conf` : "—");

    const ADDR_SRC_LBL = {
      addressnc_e911: "E-911 AddressNC",
      permit_listing_poi: "Permit / Listing Addr",
      ng911_road_frontage: "Road Frontage (Vacant)",
      nearest_parcel_fallback: "Unaddressed Tract",
    };
    const addrSrcBadge = p.address_source && ADDR_SRC_LBL[p.address_source]
      ? ` <span class="pill" style="font-size:9.5px;vertical-align:middle;" title="Address provenance: ${esc(p.address_source)}">${esc(ADDR_SRC_LBL[p.address_source])}</span>`
      : "";
    const html = `
      <div class="wb-header">
        <div class="wb-title-row">
          <div>
            <div class="wb-addr">${esc(p.situs_address || p.parcel_id)}${addrSrcBadge}</div>
            <div class="wb-sub">${esc(p.situs_city || "")}, NC${p.situs_zip5 ? " " + esc(p.situs_zip5) : ""} · ${esc(countyLabel(p.county_fips))} County · ${esc(p.owner_name || "Unknown Owner")}</div>
          </div>
          <div style="display:flex;gap:4px;">
            <button class="icon-btn" id="wb-copy-link" title="Copy deep link">🔗</button>
            <button class="icon-btn" id="wb-close" title="Close Workbench (Esc)">✕</button>
          </div>
        </div>
        ${flags.length ? `<div class="wb-flags">${flags.join("")}</div>` : ""}
        <div class="wb-actions">
          <button class="btn-primary" id="wb-run-ai">⚡ 7-Desk Review</button>
          ${primaryListing?.listing_url ? `<a class="btn-ghost" href="${esc(primaryListing.listing_url)}" target="_blank" rel="noopener noreferrer" style="text-decoration:none;color:var(--accent);border-color:var(--accent-border);">↗ Original Listing (${esc(fmtHost(primaryListing.listing_url) || "source")})</a>` : ""}
          <button class="btn-ghost" id="wb-fit-3mi">◯ Fit 3mi Stage</button>
          <button class="btn-ghost" id="wb-copy-brief">📋 Copy LOI Brief</button>
        </div>
      </div>

      <div class="kpi-strip">
        <div class="kpi-tile">
          <div class="kpi-lbl">${ask ? "Asking Price" : "Tax Assessed"}</div>
          <div class="kpi-val num">${ask ? fmtUsd(ask) : fmtUsd(p.assessed_total)}</div>
          <div class="kpi-sub">${ask ? "Assd " + fmtUsd(p.assessed_total) : "Last " + fmtUsd(p.last_sale_price)}</div>
        </div>
        <div class="kpi-tile">
          <div class="kpi-lbl">AVM Estimate</div>
          <div class="kpi-val num">${fmtUsd(avm)}</div>
          <div class="kpi-sub">${esc(avmDelta)}</div>
        </div>
        <div class="kpi-tile">
          <div class="kpi-lbl">Comp Median</div>
          <div class="kpi-val num">${fmtUsd(compMed)}</div>
          <div class="kpi-sub">n=${ap.comps.length} (${ap.comps.filter((c) => c.same_neighborhood).length} local)</div>
        </div>
        <div class="kpi-tile">
          <div class="kpi-lbl">Debt / Tax Floor</div>
          <div class="kpi-val num" style="color:${debt.total > 0 ? "var(--sem-distress-fg)" : "var(--text-primary)"};">${debt.total > 0 ? fmtUsd(debt.total) : "None"}</div>
          <div class="kpi-sub" title="${esc(debt.summary)}">${esc(debt.summary)}</div>
        </div>
        <div class="kpi-tile">
          <div class="kpi-lbl">Traffic (VPD)</div>
          <div class="kpi-val num" style="color:${vpd >= 20000 ? "var(--sem-bull-fg)" : "var(--text-primary)"};">${vpd ? fmtNum(vpd) : "—"}</div>
          <div class="kpi-sub">${esc(enr.traffic?.direct_vpd_road || (showCw ? activeRivals3 + " active washes 5mi" : (vpd ? "NCDOT AADT" : "Neighborhood St")))}</div>
        </div>
        <div class="kpi-tile">
          <div class="kpi-lbl">Zoning &amp; Lot</div>
          <div class="kpi-val num">${esc(p.zoning_raw_code || p.zoning_code || "—")} · ${p.lot_acres ? Number(p.lot_acres).toFixed(2) + "ac" : "—"}</div>
          <div class="kpi-sub">${(d.building_conditions?.finished_sqft || p.building_sqft) ? fmtNum(d.building_conditions?.finished_sqft || p.building_sqft) + " sf" : "Land"}${d.building_conditions?.bedrooms ? " · " + d.building_conditions.bedrooms + "bd/" + (d.building_conditions.full_baths || 0) + "ba" : ""}${p.year_built ? " (" + p.year_built + ")" : ""}</div>
        </div>
      </div>

      <div class="wb-tabs" id="wb-tabs">
        <button class="wb-tab ${state.wbTab === "overview" ? "active" : ""}" data-tab="overview">Overview</button>
        <button class="wb-tab ${state.wbTab === "pricing" ? "active" : ""}" data-tab="pricing">Pricing &amp; Comps (${ap.comps.length})</button>
        <button class="wb-tab ${state.wbTab === "owner" ? "active" : ""}" data-tab="owner">Owner Network${cl ? " · " + Math.round(cl.motivation_score) : ""}</button>
        <button class="wb-tab ${state.wbTab === "zoning" ? "active" : ""}" data-tab="zoning">Zoning &amp; Codes</button>
        <button class="wb-tab ${state.wbTab === "history" ? "active" : ""}" data-tab="history">Deeds (${(d.ownership_history || []).length})</button>
      </div>

      <div class="wb-body" id="wb-body">
        ${renderWbTabContent()}
      </div>
    `;

    $("wb-content").innerHTML = html;
    bindWorkbenchEvents();
  }

  function renderWbTabContent() {
    const ap = state.activeParcel;
    const d = ap.dossier;
    const p = d.parcel;
    const enr = d.enrichment || {};
    const cl = ap.ownerNet?.cluster;

    if (state.wbTab === "overview") {
      const deal = d.ai_deal;
      const verdicts = d.ai_verdicts || [];
      let aiBlock = "";
      if (deal || verdicts.length) {
        const selV = verdicts.find((v) => v.desk_code === state.activeParcel.selectedDeskCode) || verdicts[0];
        const segs = verdicts.map((v) => `
          <div class="desk-block ${stanceClass(v.stance)} ${selV && selV.desk_code === v.desk_code ? "active" : ""}" data-desk="${esc(v.desk_code)}" title="${esc(v.desk_code)}">
            <span class="desk-abbr">${esc(DESK_ABBR[v.desk_code] || v.desk_code.slice(0, 4).toUpperCase())}</span>
            <span class="desk-sc">${v.stance > 0 ? "+" : ""}${v.stance}${v.verified_provenance ? "✓" : ""}</span>
          </div>
        `).join("");

        aiBlock = `
          <div class="wb-sec" style="border-color:var(--sem-planned-bd);">
            <h4>
              <span>7-Desk Dual-Graph Consensus</span>
              ${deal ? `<span class="pill ${deal.consensus_score >= 0.4 ? "bull" : "distress"} num">${esc(deal.desks_aligned)} · ${Number(deal.consensus_score).toFixed(2)}</span>` : `<span class="pill planned">Evaluated</span>`}
            </h4>
            ${deal?.headline ? `<div style="font-weight:600;font-size:12.5px;margin-bottom:5px;">${esc(deal.headline)}</div>` : ""}
            ${deal?.offer_guidance ? `<div class="wb-row" style="padding-top:0;"><b style="color:var(--accent);">Offer Guidance:</b> ${esc(deal.offer_guidance)}</div>` : ""}
            ${deal?.bear_summary ? `<div class="bear-callout" style="margin:6px 0;"><b>Adversarial Bear Critic:</b> ${esc(deal.bear_summary)}</div>` : ""}
            <div class="consensus-bar">${segs}</div>
            ${selV ? `
              <div style="margin-top:8px;padding:8px;background:var(--surface-0);border-radius:7px;border:1px solid var(--border-subtle);font-size:11.5px;">
                <div style="display:flex;justify-content:space-between;margin-bottom:3px;">
                  <b style="color:var(--accent);">${esc(selV.desk_code.replace(/_/g, " ").toUpperCase())}</b>
                  <span class="num" style="color:var(--text-muted);">Conf ${Math.round((selV.confidence || 0) * 100)}% · ${selV.verified_provenance ? "✓ SHA-256 Verified" : "Unverified"}</span>
                </div>
                <div>${esc(selV.summary || "")}</div>
                ${selV.invalidation_rule ? `<div style="margin-top:4px;font-size:10.5px;color:var(--text-muted);"><b>Invalidates if:</b> ${esc(selV.invalidation_rule)}</div>` : ""}
              </div>` : ""}
            ${deal && deal.decision === "pending" ? `
              <div class="deal-acts" style="margin-top:8px;">
                <button class="act-btn approve" id="wb-deal-approve">✓ Approve Deal</button>
                <button class="act-btn watch" id="wb-deal-watch">★ Watch</button>
                <button class="act-btn pass" id="wb-deal-pass">✕ Pass</button>
              </div>` : ""}
          </div>
        `;
      } else {
        aiBlock = `
          <div class="wb-sec" style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
            <div>
              <div style="font-weight:600;font-size:12px;">Not yet evaluated by 7-Desk AI</div>
              <div style="font-size:11px;color:var(--text-muted);">Run Tri-Lab specialist desks + Bear Critic + Owner Pricing.</div>
            </div>
            <button class="btn-primary" id="wb-run-ai-inline">Run 7-Desk</button>
          </div>
        `;
      }

      const listHtml = (d.listings || []).length ? `
        <div class="wb-sec" style="border-color:var(--accent-border);">
          <h4>
            <span>For-Sale Listing &amp; Full Provenance (${d.listings.length})</span>
            ${d.listings[0]?.source_name ? `<span class="pill accent">${esc(fmtListingSource(d.listings[0].source_name))}</span>` : ""}
          </h4>
          ${d.listings.slice(0, 3).map((l) => {
            const origP = l.original_price ? Number(l.original_price) : null;
            const curP = l.asking_price ? Number(l.asking_price) : null;
            const cutPct = (origP && curP && origP > curP) ? Math.round(((curP - origP) / origP) * 100) : null;
            const host = fmtHost(l.listing_url);
            const evs = (l.events || []).filter((e) => e.event_type !== "first_seen");
            return `
            <div class="wb-row">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
                <div>
                  <b class="num" style="color:var(--sem-bull-fg);font-size:13.5px;">${curP ? fmtUsdFull(curP) : (l.lease_rate_psf ? "$" + l.lease_rate_psf + "/sf Lease" : "For Sale / Lease")}</b>
                  ${cutPct != null ? `<span class="pill bear num" style="margin-left:4px;">${cutPct}% cut (was ${fmtUsd(origP)})</span>` : ""}
                </div>
                <span class="pill accent">${esc(l.asset_class || "")} · ${esc((l.status || "").toUpperCase())}${l.days_on_market != null ? " · " + l.days_on_market + " DOM" : ""}</span>
              </div>
              ${l.headline ? `<div style="font-size:11.5px;color:var(--text-primary);margin-top:4px;font-weight:500;">${esc(l.headline)}</div>` : ""}
              ${l.listing_url ? `
                <div style="margin:7px 0;">
                  <a href="${esc(l.listing_url)}" target="_blank" rel="noopener noreferrer" class="btn-primary" style="display:inline-flex;align-items:center;gap:6px;text-decoration:none;padding:5px 10px;font-size:11.5px;">
                    ↗ Open Original Listing${host ? " on " + esc(host) : ""}
                  </a>
                  <div class="num" style="font-size:10px;color:var(--text-muted);margin-top:3px;word-break:break-all;">${esc(l.listing_url)}</div>
                </div>` : ""}
              <div class="kv-grid" style="margin-top:6px;font-size:11px;">
                <div class="k">Source Feed</div><div class="v"><b>${esc(fmtListingSource(l.source_name))}</b> <span style="color:var(--text-muted);">(${esc(l.source_name || "—")})</span></div>
                <div class="k">MLS / Source ID</div><div class="v num">${l.mls_number ? "MLS #" + esc(l.mls_number) + " · " : ""}ID: ${esc(l.source_listing_id || l.listing_uid || "—")}</div>
                <div class="k">Listing Address</div><div class="v">${esc(l.address_raw || "—")}${l.city ? ", " + esc(l.city) : ""}${l.zip5 ? " " + esc(l.zip5) : ""}</div>
                <div class="k">Agent &amp; Broker</div><div class="v">${esc([l.agent_name, l.co_agent_name ? "Co: " + l.co_agent_name : "", l.brokerage_name].filter(Boolean).join(" · ") || "Not disclosed in source feed")}${l.agent_license_no ? " (Lic " + esc(l.agent_license_no) + ")" : ""}</div>
                ${(l.agent_phone || l.brokerage_phone || l.agent_email) ? `<div class="k">Direct Contact</div><div class="v num">${esc([l.agent_phone || l.brokerage_phone, l.agent_email].filter(Boolean).join(" · "))}</div>` : ""}
                <div class="k">Listed / Verified</div><div class="v num">Listed ${esc(fmtDateShort(l.listed_date))} · First seen ${esc(fmtDateShort(l.first_seen_at))} · Verified ${esc(fmtDateShort(l.last_seen_at))}</div>
                <div class="k">Parcel Match</div><div class="v num">${esc(l.match_method || "spatial")}${l.match_confidence != null ? " (" + Math.round(Number(l.match_confidence) * 100) + "% conf)" : ""}</div>
              </div>
              ${evs.length ? `
                <div style="margin-top:6px;padding-top:5px;border-top:1px solid var(--border-subtle);font-size:10.5px;color:var(--text-secondary);">
                  <b>Observed Listing History:</b>
                  ${evs.slice(0, 4).map((e) => `<div class="num">• ${esc(fmtDateShort(e.observed_at))} · ${esc(e.event_type.replace(/_/g, " "))}: ${esc(e.old_value || "—")} → <b>${esc(e.new_value || "—")}</b></div>`).join("")}
                </div>` : ""}
            </div>
          `;
          }).join("")}
        </div>` : "";

      const occHtml = (d.occupants || []).length ? `
        <div class="wb-sec">
          <h4>Current Use &amp; Parcel Tenants (${d.occupants.length})</h4>
          ${d.occupants.slice(0, 5).map((o) => `
            <div class="wb-row">
              <b>${esc(o.brand_name || o.name)}</b> <span class="pill">${esc(o.primary_category || "business")}</span>
              ${o.operating_status === "closed" ? `<span class="pill bear">CLOSED</span>` : ""}
              ${o.phone ? `<div class="num" style="font-size:10.5px;color:var(--text-muted);">${esc(o.phone)}</div>` : ""}
            </div>
          `).join("")}
        </div>` : "";

      const mac = enr.macro_market || {};
      const crm = enr.crime_safety || {};
      const pol = enr.politics || {};
      const cen = d.census_tract_context || {};

      // Format-aware 5-mile car wash competition breakdown — ONLY shown on commercial/industrial/vacant/car-wash parcels!
      const showCwCard = isCarwashRelevantParcel(p, enr, d);
      const otherRivals = showCwCard ? (ap.rivals || []).filter((f) => f.properties?.cid !== p.canonical_id && f.properties?.status === "active") : [];
      const rTunnels = otherRivals.filter((f) => f.properties?.wash_format === "express_tunnel").length;
      const rSelf = otherRivals.filter((f) => f.properties?.wash_format === "self_serve").length;
      const rTf = otherRivals.filter((f) => f.properties?.wash_format === "touch_free_iba" || f.properties?.is_touch_free).length;
      const rGas = otherRivals.filter((f) => f.properties?.wash_format === "gas_station_wash").length;
      const rPlanned = showCwCard ? (ap.rivals || []).filter((f) => f.properties?.cid !== p.canonical_id && f.properties?.status === "future_planned").length : 0;
      const md = showCwCard && ap.marketDyn && !ap.marketDyn.error ? ap.marketDyn : null;
      const tms = md?.tunnel_market_share;
      const ds = md?.demand_saturation;
      const cd = md?.competitive_dynamics;
      const tCoh = cd?.tunnel_vintage_cohorts || {};
      const legacyTunnels = (tCoh.legacy_pre_2010 || 0) + (tCoh.established_pre_2014 || 0) + (tCoh.modern_2010_2016 || 0);
      const satCls = ds?.saturation_tier === "saturated" ? "bear" : ds?.saturation_tier === "underserved" || ds?.saturation_tier === "underserved_zero_tunnels" ? "bull" : "accent";
      const brandBarsHtml = (tms?.top_brands || []).slice(0, 5).map((b) => `
        <div style="display:flex;align-items:center;gap:6px;margin-top:4px;font-size:11px;">
          <div style="width:118px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-secondary);" title="${esc(b.brand)}">${esc(b.brand)}</div>
          <div style="flex:1;height:6px;background:rgba(148,163,184,0.16);border-radius:3px;overflow:hidden;">
            <div style="width:${Math.min(100, Number(b.share_pct || 0))}%;height:100%;background:${b.brand === "Independent / Local" ? "#fbbf24" : "#38bdf8"};border-radius:3px;"></div>
          </div>
          <div class="num" style="width:62px;text-align:right;color:var(--text-primary);">${b.share_pct}% (${b.sites})</div>
        </div>
      `).join("");

      const rivalBreakdownHtml = (showCwCard && (otherRivals.length || rPlanned || md)) ? `
        <div class="wb-sec">
          <h4>5-Mile Car Wash Mix &amp; Market Share</h4>
          <div class="chip-row">
            <span class="pill" style="border-color:#38bdf855;color:#38bdf8;">Tunnels: <b class="num">${rTunnels}</b></span>
            <span class="pill" style="border-color:#fbbf2455;color:#fbbf24;">Self-Serve: <b class="num">${rSelf}</b></span>
            <span class="pill" style="border-color:#a78bfa55;color:#a78bfa;">Touch-Free: <b class="num">${rTf}</b></span>
            <span class="pill" style="border-color:#fb923c55;color:#fb923c;">Gas/C-Store: <b class="num">${rGas}</b></span>
            ${rPlanned ? `<span class="pill planned">Planned: <b class="num">${rPlanned}</b></span>` : ""}
          </div>
          ${md ? `
            <div class="chip-row" style="margin-top:6px;">
              ${ds?.people_per_tunnel ? `<span class="pill ${satCls} num">${fmtNum(ds.people_per_tunnel)} ppl/tunnel · ${esc((ds.saturation_tier || "").replace(/_/g, " ").toUpperCase())}</span>` : `<span class="pill bull">0 TUNNELS (${fmtNum(md.population_estimate)} pop)</span>`}
              ${tms?.hhi ? `<span class="pill num">HHI ${fmtNum(tms.hhi)} · ${esc((tms.market_structure || "").replace(/_/g, " "))}</span>` : ""}
              ${cd?.newest_tunnel_year ? `<span class="pill num">Newest Tunnel: ${cd.newest_tunnel_year}</span>` : ""}
            </div>
            <div style="margin-top:6px;font-size:10.5px;color:var(--text-muted);">
              Tunnel Entry Waves: <b class="num" style="color:var(--accent);">${tCoh.new_wave_2022_plus || 0}</b> (2022+) · <b class="num" style="color:var(--sem-bull-fg);">${tCoh.boom_2017_2021 || 0}</b> (2017–21) · <b class="num">${legacyTunnels}</b> (Pre-2017)
            </div>
            ${brandBarsHtml ? `<div style="margin-top:6px;">${brandBarsHtml}</div>` : ""}
          ` : ""}
        </div>` : "";

      const ri = ap.rentIncentives || {};
      const s8 = ri.section8_rental || {};
      const ti = ri.tax_incentives || {};
      const stipList = ri.path_of_growth?.nearby_ncdot_stip_3mi || [];
      const flipUw = ri.fix_and_flip || null;
      const creUw = ri.large_cre_rental || null;
      const flipCreHtml = (flipUw || creUw) ? `
        ${flipUw ? `
          <div class="wb-sec">
            <h4>Fix &amp; Flip Underwriting (70%-Rule MAO)</h4>
            <div class="chip-row" style="margin-bottom:6px;">
              <span class="pill accent num">ARV ${fmtUsd(flipUw.est_arv_usd)}</span>
              <span class="pill num">Rehab ${fmtUsd(flipUw.est_rehab_usd)} ($${flipUw.rehab_psf}/sf)</span>
              <span class="pill planned num">70% MAO ${fmtUsd(flipUw.mao_70_rule_usd)}</span>
              ${flipUw.est_net_profit_usd != null ? `<span class="pill ${flipUw.est_net_profit_usd >= 35000 ? "bull" : "bear"} num">${flipUw.est_net_profit_usd >= 0 ? "+" : ""}${fmtUsd(flipUw.est_net_profit_usd)} Net</span>` : ""}
              ${flipUw.est_cash_roi_pct != null ? `<span class="pill num">${flipUw.est_cash_roi_pct}% Cash ROI</span>` : ""}
            </div>
            <div style="font-size:10.5px;color:var(--text-muted);">
              Tier: <b>${esc((flipUw.rehab_tier || "").replace(/_/g, " "))}</b> · 6m Carry/Sell: <b class="num">${fmtUsd(flipUw.est_carry_sell_usd)}</b>${flipUw.spread_vs_mao_usd != null ? ` · vs MAO: <b class="num">${flipUw.spread_vs_mao_usd >= 0 ? "+" : ""}${fmtUsd(flipUw.spread_vs_mao_usd)}</b>` : ""}
            </div>
          </div>` : ""}
        ${creUw ? `
          <div class="wb-sec">
            <h4>Large Building CRE Rental (${fmtNum(creUw.building_sqft)} sf)</h4>
            <div class="chip-row" style="margin-bottom:6px;">
              ${creUw.basis_psf != null ? `<span class="pill accent num">$${creUw.basis_psf}/sf</span>` : ""}
              ${creUw.discount_vs_replacement_pct != null ? `<span class="pill ${creUw.discount_vs_replacement_pct >= 20 ? "bull" : "num"} num">${creUw.discount_vs_replacement_pct >= 0 ? "-" : "+"}${Math.abs(creUw.discount_vs_replacement_pct)}% vs Repl ($${creUw.est_replacement_cost_psf}/sf)</span>` : ""}
              ${creUw.est_cap_rate_pct != null ? `<span class="pill bull num">${creUw.est_cap_rate_pct}% NNN Cap</span>` : ""}
              ${creUw.est_sba_504_dscr != null ? `<span class="pill ${creUw.est_sba_504_dscr >= 1.25 ? "bull" : "distress"} num">SBA 504 DSCR ${creUw.est_sba_504_dscr}x</span>` : ""}
            </div>
            <div style="font-size:10.5px;color:var(--text-muted);">
              Est. NNN Rent: <b class="num">$${creUw.est_nnn_rent_psf}/sf</b> · Est. NOI: <b class="num">${fmtUsd(creUw.est_annual_nnn_noi_usd)}/yr</b> · 85% LTV SBA 504 @ <b class="num">${creUw.sba_504_rate_pct}%</b>
            </div>
          </div>` : ""}
      ` : "";
      const s8IncHtml = (s8.safmr_2br || (ti.stacked_programs || []).length || stipList.length) ? `
        <div class="wb-sec">
          <h4>Section 8 SAFMR (FY${esc(s8.hud_fmr_fy || 2027)}) &amp; Tax Incentives</h4>
          ${s8.safmr_2br ? `
            <div class="chip-row" style="margin-bottom:6px;">
              <span class="pill bull num">2BR $${fmtNum(s8.safmr_2br)}</span>
              <span class="pill bull num">3BR $${fmtNum(s8.safmr_3br)}</span>
              <span class="pill bull num">4BR $${fmtNum(s8.safmr_4br)}</span>
              ${s8.gross_yield_110_pct ? `<span class="pill accent num">${s8.gross_yield_110_pct}% S8 Yield (110%)</span>` : ""}
              ${s8.est_dscr_at_110_safmr ? `<span class="pill num">DSCR ${s8.est_dscr_at_110_safmr}x</span>` : ""}
            </div>
            <div style="font-size:10.5px;color:var(--text-muted);margin-bottom:6px;">
              110% PHA Voucher (${esc(s8.inferred_bedroom)}): <b class="num">$${fmtNum(s8.safmr_110_pha_monthly)}/mo</b>${s8.section8_vs_market_pct != null ? ` (${s8.section8_vs_market_pct >= 0 ? "+" : ""}${s8.section8_vs_market_pct}% vs mkt)` : ""} · PE SFR in ZIP: <b class="num">${fmtNum(s8.pe_sfr_homes_in_zip)}</b>
            </div>
          ` : ""}
          ${(ti.stacked_programs || []).length ? `
            <div class="chip-row">
              ${ti.stacked_programs.map((pr) => `<span class="pill planned" title="${esc(pr.benefit + " — " + pr.detail)}">★ ${esc(pr.program)}</span>`).join("")}
            </div>
          ` : ""}
          ${stipList.length ? `
            <div style="margin-top:6px;font-size:10.5px;color:var(--text-secondary);">
              🛣 <b>NCDOT STIP &lt;3mi:</b> ${stipList.slice(0, 2).map((x) => `${esc(x.tip_id)} ${esc(x.route || "")} (${x.dist_mi}mi)`).join(" · ")}
            </div>
          ` : ""}
        </div>` : "";

      const topBanks = d.county_top_banks || [];
      const bankHtml = topBanks.length ? `
        <div class="wb-sec">
          <h4>County Bank Deposits (FDIC ${esc(topBanks[0].sod_year || 2026)} · ${fmtUsd(topBanks[0].county_total_deposits_usd)})</h4>
          ${topBanks.slice(0, 4).map((b) => `
            <div style="display:flex;align-items:center;gap:6px;margin-top:3px;font-size:11px;">
              <div style="width:128px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-secondary);" title="${esc(b.institution_name)}">${esc(b.institution_name)}</div>
              <div style="flex:1;height:5px;background:rgba(148,163,184,0.16);border-radius:3px;overflow:hidden;">
                <div style="width:${Math.min(100, Number(b.market_share_pct || 0))}%;height:100%;background:#eab308;border-radius:3px;"></div>
              </div>
              <div class="num" style="width:74px;text-align:right;color:var(--text-primary);">${b.market_share_pct}% (${fmtUsd(b.total_deposits_usd)})</div>
            </div>
          `).join("")}
        </div>` : "";

      const gf = d.growth_forecast_2_3yr || null;
      const zf = gf?.zip_scorecard || null;
      const nPipe = gf?.nearby_pipeline_3mi || [];
      const growthForecastHtml = (zf || nPipe.length) ? `
        <div class="wb-sec" style="border-color:var(--sem-bull-bd);">
          <h4>
            <span>📈 2–3 Year Submarket Forecast${zf?.zip5 ? " (ZIP " + esc(zf.zip5) + ")" : ""}</span>
            ${zf ? `<span class="pill ${zf.forecast_tier === "HEADWIND_WARN" ? "bear" : zf.growth_forecast_score >= 55 ? "bull" : "accent"} num">${esc((zf.forecast_tier || "").replace(/_/g, " "))} · ${zf.growth_forecast_score}/100</span>` : ""}
          </h4>
          ${zf ? `
            <div class="chip-row" style="margin-bottom:6px;">
              <span class="pill bull num">+${fmtNum(zf.est_new_residents_2_3yr)} Est. Residents</span>
              <span class="pill ${zf.net_jobs_2_3yr >= 0 ? "accent" : "bear"} num">${zf.net_jobs_2_3yr >= 0 ? "+" : ""}${fmtNum(zf.net_jobs_2_3yr)} Net Jobs</span>
              <span class="pill planned num">${fmtNum(zf.incoming_retail_projects)} New Retail/QSR</span>
              ${zf.builder_landbank_lots ? `<span class="pill num">${fmtNum(zf.builder_landbank_lots)} Builder Lots</span>` : ""}
              ${zf.stip_highway_projects ? `<span class="pill num">${zf.stip_highway_projects} STIP Roads</span>` : ""}
            </div>
            <div style="font-size:11px;color:var(--text-secondary);margin-bottom:6px;">
              <b>Wealth Trajectory:</b> ${esc(zf.wealth_shift_label || "Steady")}${zf.avg_new_sfr_permit_val ? ` · Avg New-Build Permit <b class="num">${fmtUsd(zf.avg_new_sfr_permit_val)}</b>` : ""}${zf.warn_jobs_lost_2026 ? ` · <span style="color:var(--sem-bear-fg);">2026 WARN: -${fmtNum(zf.warn_jobs_lost_2026)} jobs</span>` : ""}
            </div>
          ` : ""}
          ${nPipe.length ? `
            <div style="font-size:10.5px;color:var(--text-muted);margin-bottom:3px;"><b>Upcoming Developments &lt;3mi (${nPipe.length}):</b></div>
            ${nPipe.slice(0, 5).map((pr) => `
              <div class="wb-row" style="padding:4px 0;">
                <div style="display:flex;justify-content:space-between;gap:6px;">
                  <b>${esc(pr.project_name)}</b>
                  <span class="pill ${pr.growth_pillar === "residential_neighborhood" ? "bull" : pr.growth_pillar === "retail_gravity" ? "distress" : "accent"}">${esc((pr.growth_pillar || "").replace(/_/g, " "))}</span>
                </div>
                <div class="num" style="font-size:10.5px;color:var(--text-secondary);">
                  ${pr.dist_mi}mi · ${esc(pr.est_delivery_window || "")}${pr.units_or_lots ? " · " + fmtNum(pr.units_or_lots) + " units" : ""}${pr.est_jobs_created ? " · ~" + fmtNum(pr.est_jobs_created) + " jobs" : ""}${pr.valuation ? " · " + fmtUsd(pr.valuation) : ""}${pr.wealth_tier && pr.wealth_tier !== "unknown" ? " · " + esc(pr.wealth_tier.replace(/_/g, " ")) : ""}
                </div>
              </div>
            `).join("")}
          ` : ""}
        </div>` : "";

      const uc = d.use_components || null;
      const lin = d.parcel_lineage || [];
      const fmtCompRow = (c) => {
        const qty = c.units_or_spaces ? `${fmtNum(c.units_or_spaces)} ${esc(c.unit_label || "units")}` : "";
        const sf = c.area_sqft ? `${fmtNum(Math.round(c.area_sqft))} sf` : (c.area_acres ? `${Number(c.area_acres).toFixed(2)} ac` : "");
        const fl = c.floor_range ? `Fl ${esc(c.floor_range)}` : "";
        const acc = c.access_type && c.access_type !== "private" ? esc(c.access_type.replace(/_/g, " ")) : "";
        const aff = c.affordability_notes ? esc(c.affordability_notes) : "";
        const meta = [qty, sf, fl, acc, aff, c.delivery_window ? esc(c.delivery_window) : ""].filter(Boolean).join(" · ");
        return `
          <div class="wb-row" style="padding:4px 0;">
            <div style="display:flex;justify-content:space-between;gap:6px;align-items:center;">
              <span><b>${esc((c.component_use || "").replace(/_/g, " ").toUpperCase())}</b>${c.sub_use ? ` <span style="font-size:10.5px;color:var(--text-muted);">(${esc(c.sub_use.replace(/_/g, " "))})</span>` : ""}</span>
              <span class="pill ${c.horizon === "planned" ? "planned" : "accent"}">${esc((c.lifecycle_stage || c.horizon || "").replace(/_/g, " "))}</span>
            </div>
            ${meta ? `<div class="num" style="font-size:10.5px;color:var(--text-secondary);">${meta}</div>` : ""}
            ${c.evidence_text ? `<div style="font-size:10px;color:var(--text-muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" title="${esc(c.evidence_text)}">${esc(c.source_ref || c.source_kind)}: ${esc(c.evidence_text)}</div>` : ""}
          </div>`;
      };
      const useStackHtml = (uc || lin.length) ? `
        <div class="wb-sec" style="border-color:#14b8a655;">
          <h4>
            <span>🏗 Multi-Use Stack &amp; Parcel Lineage</span>
            ${p.is_mixed_use ? `<span class="pill" style="border-color:#14b8a666;color:#2dd4bf;">MIXED-USE</span>` : ""}
          </h4>
          ${uc?.planned?.length ? `
            <div style="font-size:10.5px;color:#fbbf24;margin-bottom:3px;"><b>Planned / Redeveloping Components (${uc.planned.length}):</b></div>
            ${uc.planned.map(fmtCompRow).join("")}
          ` : ""}
          ${uc?.existing?.length ? `
            <div style="font-size:10.5px;color:#2dd4bf;margin:${uc?.planned?.length ? "8px" : "0"} 0 3px;"><b>Existing Physical Use Components (${uc.existing.length}):</b></div>
            ${uc.existing.map(fmtCompRow).join("")}
          ` : ""}
          ${lin.length ? `
            <div style="font-size:10.5px;color:var(--text-muted);margin:${uc ? "8px" : "0"} 0 3px;"><b>Parcel Lineage &amp; Splits (${lin.length}):</b></div>
            ${lin.slice(0, 6).map((l) => `
              <div class="wb-row" style="padding:3px 0;font-size:11px;">
                <div style="display:flex;justify-content:space-between;gap:6px;">
                  <span class="pill ${l.event_type === "redevelopment_transition" ? "planned" : "accent"}">${esc((l.event_type || "").replace(/_/g, " "))}</span>
                  ${l.related_canonical_id ? `<a href="#" onclick="event.preventDefault();openParcelWorkbench('${esc(l.related_canonical_id)}');" style="color:var(--accent);font-size:10.5px;">${esc(l.related_address || "Open Related Parcel")} ↗</a>` : ""}
                </div>
                <div style="color:var(--text-secondary);margin-top:2px;">${esc(l.summary || ((l.from_use || "") + " → " + (l.to_use || "")))}</div>
              </div>
            `).join("")}
          ` : ""}
        </div>` : "";

      const ia = d.infrastructure_assets || null;
      const bbs = ia?.billboards || [];
      const cts = ia?.cell_towers || [];
      const bOrd = ia?.billboard_ordinance || null;
      const lq = ia?.listing_quality || null;
      const infraHtml = (bbs.length || cts.length || bOrd || lq || ia?.billboard_eligible_new) ? `
        <div class="wb-sec" style="border-color:#06b6d455;">
          <h4>
            <span>📡 Passive Rent Infra &amp; Billboard Rules</span>
            ${lq ? fmtQualityPill(lq.quality_grade, lq.quality_score) : (ia?.billboard_eligible_new ? `<span class="pill bull">NEW BILLBOARD ELIGIBLE</span>` : "")}
          </h4>
          ${lq ? `
            <div style="font-size:11px;margin-bottom:6px;padding:6px 8px;border-radius:6px;background:rgba(15,23,42,0.65);border:1px solid var(--border-subtle);">
              <div style="font-weight:600;color:var(--text-primary);">${esc(lq.verdict_summary || "")}</div>
              <div class="num" style="font-size:10px;color:var(--text-muted);margin-top:3px;">
                Loc/Growth ${lq.location_growth_pts}/25 · Value ${lq.valuation_pricing_pts}/25 · Site ${lq.physical_utility_pts}/15 · Passive Infra ${lq.passive_infra_pts}/15 · Catalysts ${lq.catalyst_incentive_pts}/10 · Risk ${lq.risk_penalty_pts}
              </div>
              ${(lq.strengths_json || []).length ? `<div style="font-size:10.5px;color:#6ee7b7;margin-top:3px;">✓ ${lq.strengths_json.slice(0, 3).map(esc).join(" · ")}</div>` : ""}
              ${(lq.red_flags_json || []).length ? `<div style="font-size:10.5px;color:#fda4af;margin-top:2px;">⚠ ${lq.red_flags_json.slice(0, 3).map(esc).join(" · ")}</div>` : ""}
            </div>` : ""}
          ${cts.length ? `
            <div style="font-size:10.5px;color:#22d3ee;margin-bottom:3px;"><b>FCC Cellular Towers on Parcel (${cts.length}):</b></div>
            ${cts.map((t) => `
              <div class="wb-row" style="padding:4px 0;">
                <div style="display:flex;justify-content:space-between;gap:6px;">
                  <b>${esc(t.towerco_group || t.owner_name || "Cell Tower")} (FCC #${esc(t.fcc_reg_num || "—")})</b>
                  <span class="pill ${t.parcel_owner_is_towerco ? "" : "bull"} num">${t.parcel_owner_is_towerco ? "TowerCo Fee-Owned" : "$" + fmtNum(t.est_monthly_rent_low) + "–$" + fmtNum(t.est_monthly_rent_high) + "/mo"}</span>
                </div>
                <div class="num" style="font-size:10.5px;color:var(--text-secondary);">${esc(t.structure_type || "Tower")}${t.height_agl_ft ? " · " + Math.round(Number(t.height_agl_ft)) + " ft AGL" : ""}${t.constructed_date ? " · Built " + esc(t.constructed_date) : ""}</div>
              </div>
            `).join("")}
          ` : ""}
          ${bbs.length ? `
            <div style="font-size:10.5px;color:#fbbf24;margin-top:4px;margin-bottom:3px;"><b>NCDOT Permitted Billboards on Parcel (${bbs.length}):</b></div>
            ${bbs.map((b) => `
              <div class="wb-row" style="padding:4px 0;">
                <div style="display:flex;justify-content:space-between;gap:6px;">
                  <b>${esc(b.operator_group || b.operator_name || "Billboard")} · ${b.is_digital ? "DIGITAL LED" : esc(b.face_type || "Static")}</b>
                  <span class="pill ${b.scarcity_tier === "TROPHY_SCARCE" ? "bull" : "accent"} num">$${fmtNum(b.est_monthly_rent_low)}–$${fmtNum(b.est_monthly_rent_high)}/mo</span>
                </div>
                <div class="num" style="font-size:10.5px;color:var(--text-secondary);">Tag ${esc(b.permit_tag || "—")} · ${esc(b.route_name || "")}${b.structure_type ? " · " + esc(b.structure_type) : ""}${b.sign_area_sqft ? " · " + fmtNum(b.sign_area_sqft) + " sf" : ""}${b.nearby_vpd ? " · " + fmtNum(b.nearby_vpd) + " VPD" : ""}</div>
              </div>
            `).join("")}
          ` : ""}
          ${bOrd ? `
            <div style="margin-top:6px;padding-top:6px;border-top:1px solid var(--border-subtle);font-size:11px;">
              <div style="display:flex;justify-content:space-between;gap:6px;align-items:center;">
                <b>Local Billboard Rule (${esc(bOrd.jurisdiction_name)})</b>
                <span class="pill ${bOrd.ordinance_status === "PROHIBITED_MORATORIUM" ? "bear" : bOrd.ordinance_status === "CAP_AND_REPLACE_DIGITAL" ? "planned" : "bull"}">${esc((bOrd.ordinance_status || "").replace(/_/g, " "))}</span>
              </div>
              <div style="color:var(--text-secondary);margin-top:3px;">
                New Static: <b>${bOrd.new_static_allowed ? "Allowed" : "Banned"}</b> · Digital LED: <b>${bOrd.digital_allowed ? "Allowed" : "Banned"}</b> · Spacing: <span class="num">${bOrd.min_spacing_interstate_ft || 500}ft Int / ${bOrd.min_spacing_primary_ft || 300}ft Pri</span> · Max <span class="num">${bOrd.max_height_ft || 50}ft / ${bOrd.max_area_sqft || 672}sf</span>
              </div>
              <div style="font-size:10.5px;color:var(--text-muted);margin-top:2px;"><b>Zoning:</b> ${esc(bOrd.eligible_zoning_summary)} · <i>${esc(bOrd.ordinance_citation)}</i></div>
              <div style="font-size:10.5px;color:#fcd34d;margin-top:2px;">${esc(bOrd.scarcity_investment_thesis)}</div>
              <details style="margin-top:5px;font-size:10.5px;color:var(--text-secondary);">
                <summary style="cursor:pointer;color:var(--accent);">Permitting Rules &amp; Step-by-Step Process (${(bOrd.permitting_process_steps || []).length} steps)</summary>
                <div style="margin-top:4px;line-height:1.45;">
                  ${(bOrd.permitting_process_steps || []).map((st) => `<div style="margin-bottom:3px;">${esc(st)}</div>`).join("")}
                </div>
              </details>
            </div>` : ""}
        </div>` : "";

      const bd = d.brand_expansion_demand || null;
      const bdWs = bd?.predicted_whitespace_brands || [];
      const bdPl = bd?.planned_announced_in_zip || [];
      const brandDemandHtml = (bdWs.length || bdPl.length) ? `
        <div class="wb-sec" style="border-color:rgba(16,185,129,0.45);">
          <h4>
            <span>🚀 Brand Expansion Demand (ZIP ${esc(bd.zip5 || "")})</span>
            <span class="pill bull num">${bdWs.length} White-Space · ${bdPl.length} Planned</span>
          </h4>
          ${bdWs.length ? `
            <div style="font-size:10.5px;color:#6ee7b7;margin-bottom:4px;"><b>Top Major Brands Predicted to Target This Submarket:</b></div>
            <div class="chip-row" style="margin-bottom:6px;">
              ${bdWs.slice(0, 8).map((b) => `<button type="button" class="chip" onclick="setMode('explore');setExploreScope('brands');openBrandDeepDive('${esc(b.brand_code)}');" style="border-color:#10b98166;color:#6ee7b7;">${esc(b.brand_name)} (${b.likelihood_score})</button>`).join("")}
            </div>
          ` : ""}
          ${bdPl.length ? `
            <div style="font-size:10.5px;color:#fda4af;margin-bottom:3px;"><b>Planned / Announced Major Brands Coming to This ZIP:</b></div>
            ${bdPl.slice(0, 5).map((b) => `
              <div class="wb-row" style="padding:3px 0;font-size:11px;">
                <b>${esc(b.brand_name)}</b> · ${esc(b.location_name || b.address || "")} <span class="num" style="color:var(--text-muted);">${b.event_date ? "(" + esc(b.event_date) + ")" : ""}</span>
              </div>
            `).join("")}
          ` : ""}
        </div>` : "";

      // Self-Calibrating Rent Estimate & Live Rental Comps Card
      const re = ap.rentEst || null;
      let rentEngineHtml = "";
      if (re && re.mode === "residential_rent_avm" && re.rent_mid_monthly) {
        const mc = re.model_calibration || null;
        const rComps = re.rental_comps || [];
        const bSel = [1, 2, 3, 4].map((b) => `<button type="button" class="chip ${re.estimated_bedrooms === b ? "active-filter" : ""}" data-rent-beds="${b}" style="padding:1px 7px;font-size:10px;">${b}BR</button>`).join("");
        rentEngineHtml = `
          <div class="wb-sec" style="border-color:rgba(45,212,191,0.42);">
            <h4>
              <span>🏠 Calibrated Rent Estimate (${re.estimated_bedrooms}BR ${esc((re.rental_type || "sfr").toUpperCase())})</span>
              <span class="pill bull num">Conf ${re.confidence_score}%</span>
            </h4>
            <div style="display:flex;justify-content:space-between;align-items:baseline;gap:8px;margin-bottom:6px;flex-wrap:wrap;">
              <div>
                <b class="num" style="font-size:18px;color:#5eead4;">${fmtUsdFull(re.rent_mid_monthly)}<span style="font-size:11px;font-weight:500;color:var(--text-secondary);">/mo</span></b>
                <span class="num" style="font-size:11px;color:var(--text-muted);margin-left:6px;">Range ${fmtUsdFull(re.rent_low_monthly)} – ${fmtUsdFull(re.rent_high_monthly)}${re.rent_psf_monthly ? " · $" + Number(re.rent_psf_monthly).toFixed(2) + "/sf" : ""}</span>
              </div>
              <div style="display:flex;gap:3px;">${bSel}</div>
            </div>
            ${re.subject_active_rental ? `
              <div style="margin-bottom:6px;padding:5px 8px;background:rgba(45,212,191,0.12);border:1px solid rgba(45,212,191,0.38);border-radius:6px;font-size:11px;display:flex;justify-content:space-between;align-items:center;">
                <span><b>LIVE RENTAL LISTING:</b> <span class="num">${fmtUsdFull(re.subject_active_rental.rent_mid)}/mo</span> (${re.subject_active_rental.days_on_market}d tracked)</span>
                ${re.subject_active_rental.listing_url ? `<a href="${esc(re.subject_active_rental.listing_url)}" target="_blank" rel="noopener noreferrer" style="color:#5eead4;font-weight:700;text-decoration:none;">Open ↗</a>` : ""}
              </div>` : ""}
            <div class="chip-row" style="margin-bottom:6px;">
              ${re.gross_yield_pct != null ? `<span class="pill accent num">${re.gross_yield_pct}% Gross Yield (${esc(re.valuation_basis_label || "Basis")})</span>` : ""}
              ${re.est_cap_rate_pct != null ? `<span class="pill bull num">${re.est_cap_rate_pct}% Est. Net Cap</span>` : ""}
              ${re.rent_to_price_pct != null ? `<span class="pill num">${re.rent_to_price_pct}% Rent/Price</span>` : ""}
              ${re.section8_110_ceiling_monthly ? `<span class="pill planned num">Sec 8 110%: ${fmtUsdFull(re.section8_110_ceiling_monthly)}/mo${re.section8_vs_market_spread != null ? " (" + (re.section8_vs_market_spread >= 0 ? "+" : "") + fmtUsdFull(re.section8_vs_market_spread) + ")" : ""}</span>` : ""}
              ${re.zori_1y_growth_pct != null ? `<span class="pill num">ZORI ${re.zori_1y_growth_pct >= 0 ? "+" : ""}${re.zori_1y_growth_pct}% YoY</span>` : ""}
            </div>
            <div style="font-size:10.5px;color:var(--text-secondary);margin-bottom:6px;">
              ${(re.signals || []).map((s) => `<span style="margin-right:8px;">• <b>${esc(s.name)}:</b> <span class="num">${fmtUsdFull(s.estimate_monthly)}</span> (${esc(s.detail)})</span>`).join("<br/>")}
              ${re.learned_zip_multiplier && Math.abs(re.learned_zip_multiplier - 1) >= 0.005 ? `<br/>• <b>Learned ZIP Calibration:</b> <span class="num">×${Number(re.learned_zip_multiplier).toFixed(3)}</span>` : ""}
            </div>
            ${rComps.length ? `
              <div style="border-top:1px solid var(--border-subtle);padding-top:6px;">
                <div style="font-size:10.5px;font-weight:700;color:#5eead4;margin-bottom:4px;">Live &amp; Recent Local Rental Comps (${rComps.length})</div>
                ${rComps.slice(0, 6).map((c) => {
                  const rTxt = c.rent_min && c.rent_max && c.rent_max > c.rent_min * 1.02 ? `${fmtUsdFull(c.rent_min)}–${fmtUsdFull(c.rent_max)}` : fmtUsdFull(c.rent_mid);
                  const locTag = c.same_neighborhood ? ` <span class="pill bull" style="font-size:9px;padding:1px 4px;">LOCAL</span>` : "";
                  const cutTag = c.price_cut_count > 0 ? ` <span class="pill bear" style="font-size:9px;padding:1px 4px;">${c.price_change_pct}%</span>` : "";
                  const lsdTag = c.status === "leased_or_delisted" ? ` <span class="pill accent" style="font-size:9px;padding:1px 4px;">LEASED</span>` : "";
                  return `
                    <div class="wb-row" style="padding:4px 0;">
                      <div style="display:flex;justify-content:space-between;gap:6px;align-items:center;">
                        <span style="font-size:11px;"><b>${esc(c.address || c.property_name || "Rental")}</b>${locTag}${lsdTag}${cutTag}</span>
                        <b class="num" style="color:#5eead4;white-space:nowrap;">${rTxt}/mo</b>
                      </div>
                      <div class="num" style="display:flex;justify-content:space-between;font-size:10px;color:var(--text-muted);margin-top:1px;">
                        <span>${c.distance_miles}mi · ${esc((c.property_type || "").toUpperCase())} · ${c.beds_min != null ? c.beds_min + "bd" : "?"}/${c.baths_min != null ? c.baths_min + "ba" : "?"}${c.sqft_min ? " · " + fmtNum(c.sqft_min) + "sf" : ""} · ${Math.round(c.match_score)}% match</span>
                        ${c.listing_url ? `<a href="${esc(c.listing_url)}" target="_blank" rel="noopener noreferrer" style="color:var(--accent);text-decoration:none;">Listing ↗</a>` : ""}
                      </div>
                    </div>
                  `;
                }).join("")}
              </div>` : `<div style="font-size:10.5px;color:var(--text-muted);">No live rental comps within 2.5mi yet — anchored to ZORI, HUD SAFMR &amp; Tract ACS.</div>`}
            ${mc ? `<div class="num" style="margin-top:6px;padding-top:5px;border-top:1px solid var(--border-subtle);font-size:10px;color:var(--text-muted);">Daily Rental Engine: ${fmtNum(mc.active_listings_count)} live NC rentals · Out-of-sample MAPE ${mc.calibrated_mape_pct}% (med err ${fmtUsdFull(mc.median_abs_error_usd)}, ${mc.within_15pct_rate}% within 15%)</div>` : ""}
          </div>
        `;
      }

      // Local Historic District (HDO) + CAMA Building Conditions + Nearby New-Build Blueprints Cards
      const lh = d.local_historic || null;
      const localHdoHtml = lh ? `
        <div class="wb-sec" style="border-color:${lh.is_surveyed_contributing || lh.is_local_landmark ? "rgba(244,63,94,0.48)" : "rgba(192,132,252,0.48)"};">
          <h4>
            <span>🏛 Local Historic District (${esc(lh.district_name)})</span>
            <span class="pill ${lh.is_surveyed_contributing || lh.is_local_landmark ? "bear" : "planned"}">${lh.is_local_landmark ? "LANDMARK" : lh.is_surveyed_contributing ? "CONTRIBUTING · 365d STAY" : "HDO DESIGN REVIEW"}</span>
          </h4>
          <div style="font-size:11px;color:var(--text-primary);line-height:1.4;margin-bottom:5px;">${esc(lh.guidance_summary || "")}</div>
          <div class="chip-row" style="margin-bottom:4px;">
            ${lh.zoning_raw_code ? `<span class="pill accent num">Zoning: ${esc(lh.zoning_raw_code)}</span>` : ""}
            ${lh.survey_code ? `<span class="pill num">Survey: ${esc(lh.survey_code)}</span>` : `<span class="pill">Not on Contributing Survey List</span>`}
            ${lh.survey_height_ft ? `<span class="pill num">Survey Ht: ${lh.survey_height_ft} ft</span>` : ""}
            <span class="pill num">Max Demo Stay: ${lh.demo_delay_days || 365}d</span>
          </div>
          ${(lh.design_standards_url || lh.agendas_url) ? `
            <div style="display:flex;gap:10px;font-size:10.5px;margin-top:4px;">
              ${lh.design_standards_url ? `<a href="${esc(lh.design_standards_url)}" target="_blank" rel="noopener noreferrer" style="color:var(--accent);text-decoration:none;">↗ HDC Design Standards PDF</a>` : ""}
              ${lh.agendas_url ? `<a href="${esc(lh.agendas_url)}" target="_blank" rel="noopener noreferrer" style="color:#c084fc;text-decoration:none;">↗ HDC Agendas &amp; Cases</a>` : ""}
            </div>` : ""}
        </div>` : "";

      const bc = d.building_conditions || null;
      const bldgCondHtml = bc ? `
        <div class="wb-sec">
          <h4>
            <span>🧱 Building Conditions &amp; Physical Specs (CAMA)</span>
            ${bc.grade ? `<span class="pill accent">Grade: ${esc(bc.grade)}</span>` : ""}
          </h4>
          <div class="chip-row" style="margin-bottom:6px;">
            ${bc.finished_sqft ? `<span class="pill bull num">${fmtNum(bc.finished_sqft)} Heated sf</span>` : ""}
            ${bc.total_sqft ? `<span class="pill num">${fmtNum(bc.total_sqft)} Total sf</span>` : ""}
            ${(bc.bedrooms || bc.full_baths) ? `<span class="pill num">${bc.bedrooms || 0}bd / ${bc.full_baths || 0}${bc.half_baths ? "." + bc.half_baths : ""}ba</span>` : ""}
            ${bc.story_height ? `<span class="pill">${esc(bc.story_height)}</span>` : ""}
            ${bc.effective_year_built ? `<span class="pill num">Eff. Yr ${bc.effective_year_built}</span>` : ""}
            ${bc.asbestos_era_risk === "high" ? `<span class="pill distress">⚠ High Asbestos/Lead Era (${bc.year_built})</span>` : (bc.asbestos_era_risk === "moderate" ? `<span class="pill planned">Pre-1980 Era</span>` : "")}
            ${bc.crawlspace_flag ? `<span class="pill">Crawlspace</span>` : ""}
          </div>
          <div class="kv-grid" style="font-size:11px;">
            <div class="k">Roof Cover</div><div class="v">${esc(bc.roof_cover || "—")}</div>
            <div class="k">Exterior Wall</div><div class="v">${esc(bc.exterior_wall || "—")}</div>
            <div class="k">Foundation</div><div class="v">${esc(bc.foundation_type || "—")}</div>
            <div class="k">Interior Wall</div><div class="v">${esc(bc.interior_wall || "—")}</div>
            <div class="k">HVAC / Fuel</div><div class="v">${esc([bc.heat_type, bc.heat_fuel, bc.ac_type].filter(Boolean).join(" · ") || "—")}</div>
            ${(bc.garage_sqft || bc.carport_sqft) ? `<div class="k">Garage / Carport</div><div class="v num">${bc.garage_sqft ? fmtNum(bc.garage_sqft) + " sf garage" : ""}${bc.carport_sqft ? " · " + fmtNum(bc.carport_sqft) + " sf carport" : ""}</div>` : ""}
          </div>
        </div>` : "";

      const nbb = d.nearby_new_build_blueprints || null;
      const nbPermits = nbb?.recent_permits || [];
      const nbCompleted = nbb?.completed_new_builds || [];
      const blueprintsHtml = (nbPermits.length || nbCompleted.length) ? `
        <div class="wb-sec" style="border-color:rgba(56,189,248,0.38);">
          <h4>
            <span>📐 Nearby New-Build Blueprints &amp; Demo Permits</span>
            <span class="pill accent num">${nbPermits.length} permits · ${nbCompleted.length} builds</span>
          </h4>
          ${nbPermits.length ? `
            <div style="font-size:10.5px;font-weight:700;color:var(--accent);margin-bottom:3px;">Active &amp; Recent New-Build / Demo Permits (&lt;0.4mi)</div>
            ${nbPermits.slice(0, 6).map((bp) => {
              const catCls = bp.work_category === "new_build" ? "bull" : (bp.work_category === "demolition" ? "bear" : "accent");
              return `
                <div class="wb-row" style="padding:4px 0;">
                  <div style="display:flex;justify-content:space-between;gap:6px;align-items:center;">
                    <span style="font-size:11px;">
                      <span class="pill ${catCls}" style="font-size:9px;padding:1px 4px;">${esc((bp.work_category || "").replace("_", " ").toUpperCase())}</span>
                      <b>${esc(bp.address || bp.permit_number)}</b>
                    </span>
                    <b class="num" style="color:var(--accent);white-space:nowrap;">${bp.heated_sqft ? fmtNum(bp.heated_sqft) + " sf" : (bp.declared_cost_usd ? fmtUsd(bp.declared_cost_usd) : "")}</b>
                  </div>
                  <div class="num" style="display:flex;justify-content:space-between;font-size:10px;color:var(--text-muted);margin-top:1px;">
                    <span>${bp.distance_miles}mi · ${esc(bp.permit_number)}${bp.declared_cost_usd ? " · " + fmtUsd(bp.declared_cost_usd) : ""}${bp.cost_per_sqft ? " ($" + Math.round(bp.cost_per_sqft) + "/sf)" : ""}${bp.permit_status ? " · " + esc(bp.permit_status) : ""}</span>
                    ${bp.accela_lookup_url ? `<a href="${esc(bp.accela_lookup_url)}" target="_blank" rel="noopener noreferrer" style="color:var(--accent);text-decoration:none;">Accela ↗</a>` : ""}
                  </div>
                  ${bp.description_of_work ? `<div style="font-size:10px;color:var(--text-secondary);margin-top:1px;">${esc(bp.description_of_work.slice(0, 140))}</div>` : ""}
                </div>
              `;
            }).join("")}
          ` : ""}
          ${nbCompleted.length ? `
            <div style="font-size:10.5px;font-weight:700;color:#6ee7b7;margin:${nbPermits.length ? "7px" : "0"} 0 3px;">Completed 2016–2026 New Builds on Block (&lt;0.3mi)</div>
            ${nbCompleted.slice(0, 6).map((cb) => `
              <div class="wb-row" style="padding:4px 0;">
                <div style="display:flex;justify-content:space-between;gap:6px;align-items:center;">
                  <a href="#" onclick="event.preventDefault();openParcelWorkbench('${esc(cb.canonical_id)}');" style="color:var(--text-primary);font-weight:600;font-size:11px;text-decoration:none;">${esc(cb.situs_address)} (${cb.year_built}) ↗</a>
                  <b class="num" style="color:#6ee7b7;">${cb.last_sale_price > 0 ? fmtUsdFull(cb.last_sale_price) : "Assd " + fmtUsd(cb.assessed_total)}</b>
                </div>
                <div class="num" style="font-size:10px;color:var(--text-muted);">
                  ${cb.distance_miles}mi${cb.finished_sqft ? " · " + fmtNum(cb.finished_sqft) + " sf" : ""}${cb.story_height ? " · " + esc(cb.story_height) : ""}${cb.bedrooms ? " · " + cb.bedrooms + "bd/" + (cb.full_baths || 0) + "ba" : ""}${cb.lot_sqft ? " · " + fmtNum(Math.round(cb.lot_sqft)) + " sf lot" : ""}${cb.exterior_wall ? " · " + esc(cb.exterior_wall) : ""}
                </div>
              </div>
            `).join("")}
          ` : ""}
        </div>` : "";

      const ib = d.internet_broadband || null;
      const broadbandHtml = ib ? (() => {
        const fmtSpd = (m) => m >= 1000 ? `${(m / 1000).toFixed(m % 1000 ? 1 : 0)} Gbps` : `${m} Mbps`;
        const provs = ib.providers || [];
        const grants = ib.funded_buildouts || [];
        return `
          <div class="wb-sec" style="border-color:rgba(16,185,129,0.38);">
            <h4>
              <span>🌐 Internet Access &amp; Speeds (FCC BDC ${esc(ib.fcc_version || "v8")})</span>
              <span class="pill ${ib.fiber_available ? "bull" : ib.cable_available ? "accent" : "planned"} num">${fmtSpd(ib.max_down_mbps)} ↓ / ${fmtSpd(ib.max_up_mbps)} ↑</span>
            </h4>
            <div class="chip-row" style="margin-bottom:6px;">
              <span class="pill ${ib.pct_fiber >= 50 ? "bull" : "num"} num">Fiber ${Math.round(ib.pct_fiber || 0)}%</span>
              <span class="pill ${ib.pct_cable >= 50 ? "accent" : "num"} num">Cable ${Math.round(ib.pct_cable || 0)}%</span>
              <span class="pill num">5G FWA ${Math.round(ib.pct_fixed_wireless || 0)}%</span>
              <span class="pill ${ib.pct_unserved > 10 ? "bear" : "num"} num">${Math.round(ib.pct_served || 0)}% Served</span>
            </div>
            ${provs.slice(0, 7).map((pr) => {
              const tU = (pr.tech_family || "").toLowerCase();
              const tCls = tU.includes("fiber") ? "bull" : tU.includes("cable") ? "accent" : tU.includes("wireless") ? "planned" : "";
              const tShort = tU.includes("fiber") ? "FIBER" : tU.includes("cable") ? "CABLE" : tU.includes("wireless") ? "5G FWA" : tU.includes("satellite") ? "SAT" : "DSL";
              return `
                <div class="wb-row" style="padding:3px 0;display:flex;justify-content:space-between;align-items:center;gap:6px;">
                  <span style="font-size:11px;">
                    <span class="pill ${tCls}" style="font-size:9px;padding:1px 5px;">${tShort}</span>
                    <b>${esc(pr.provider)}</b>
                    <span style="font-size:10px;color:var(--text-muted);">(${Math.round(pr.pct_served || 0)}% blk)</span>
                  </span>
                  <span class="num" style="font-size:10.5px;color:var(--text-primary);white-space:nowrap;">${fmtSpd(pr.est_max_down_mbps)} / ${fmtSpd(pr.est_max_up_mbps)}</span>
                </div>
              `;
            }).join("")}
            ${grants.length ? `
              <div style="margin-top:6px;padding:5px 7px;background:rgba(16,185,129,0.10);border:1px solid rgba(16,185,129,0.32);border-radius:6px;font-size:10.5px;">
                <b style="color:#6ee7b7;">🚧 Funded NC Fiber Grant Buildout:</b>
                ${grants.map((g) => `<div>${esc(g.marketing_name || g.provider_name)} · ${esc(g.technology || "Fiber")} ${g.avg_download_mbps ? fmtSpd(g.avg_download_mbps) : ""} (${esc(g.program || "NC DIT")}${g.completion_date_text ? " · Target " + esc(g.completion_date_text) : ""})</div>`).join("")}
              </div>` : ""}
          </div>
        `;
      })() : "";

      const pg = d.power_grid || null;
      const powerGridHtml = pg ? (() => {
        const u = pg.utility || null;
        const tx = pg.nearest_transmission || null;
        const sub = pg.nearest_substation || null;
        const plan = pg.planned_generation_10mi || null;
        const planList = pg.nearest_planned_projects || [];
        const dcfc = pg.nearest_dcfc || null;
        const ev3 = pg.ev_within_3mi || null;
        const ng = pg.nearest_natgas_pipeline || null;
        return `
          <div class="wb-sec" style="border-color:rgba(250,204,21,0.38);">
            <h4>
              <span>⚡ Power, Grid &amp; Electrification</span>
              ${u?.ownership_type ? `<span class="pill accent">${esc(u.ownership_type)}</span>` : ""}
            </h4>
            ${pg.hv_easement_risk ? `
              <div style="margin-bottom:6px;padding:6px 8px;background:rgba(244,63,94,0.14);border:1px solid rgba(244,63,94,0.45);border-radius:6px;font-size:11px;color:#fda4af;">
                <b>⚠ High-Voltage Transmission Corridor Alert:</b> ${tx?.intersects_parcel ? "Line intersects parcel boundary" : `Line ~${fmtNum(tx?.dist_ft)} ft away`} (${tx?.voltage_kv ? `${tx.voltage_kv} kV` : esc(tx?.volt_class || "HV")}${tx?.owner ? " · " + esc(tx.owner) : ""}) — verify utility ROW/setback on survey.
              </div>` : ""}
            ${u ? `
              <div class="wb-row"><span class="k">Electric Utility</span><span class="v"><b>${esc(u.utility_name)}</b></span></div>
              <div class="chip-row" style="margin:5px 0;">
                ${u.res_rate_cents_kwh != null ? `<span class="pill num">Res ${Number(u.res_rate_cents_kwh).toFixed(2)}¢/kWh</span>` : ""}
                ${u.com_rate_cents_kwh != null ? `<span class="pill ${u.com_rate_cents_kwh <= 10.2 ? "bull" : u.com_rate_cents_kwh >= 12.5 ? "bear" : "accent"} num">Com ${Number(u.com_rate_cents_kwh).toFixed(2)}¢/kWh</span>` : ""}
                ${u.ind_rate_cents_kwh != null ? `<span class="pill num">Ind ${Number(u.ind_rate_cents_kwh).toFixed(2)}¢/kWh</span>` : ""}
                ${u.rate_year ? `<span class="pill">EIA-${u.rate_year}</span>` : ""}
              </div>
              ${(u.saidi_no_med_min != null || u.saidi_all_min != null) ? `
                <div class="wb-row"><span class="k">Outage Reliability (${u.reliability_year || "EIA"})</span><span class="v num">${u.saidi_no_med_min != null ? `${Math.round(u.saidi_no_med_min)} min/yr` : "—"}${u.saidi_all_min != null ? ` (${Math.round(u.saidi_all_min)}m w/ storms)` : ""}${u.saifi_no_med_cnt != null ? ` · ${Number(u.saifi_no_med_cnt).toFixed(2)}/yr` : ""}</span></div>` : ""}
            ` : ""}
            ${tx ? `<div class="wb-row"><span class="k">Nearest HV Line</span><span class="v num">${tx.dist_mi} mi${tx.voltage_kv ? ` · <b>${tx.voltage_kv} kV</b>` : (tx.volt_class ? ` · ${esc(tx.volt_class)}` : "")}${tx.owner ? ` · ${esc(tx.owner.slice(0, 26))}` : ""}</span></div>` : ""}
            ${sub ? `<div class="wb-row"><span class="k">Nearest Substation</span><span class="v num">${sub.dist_mi} mi · ${esc(sub.name || "Substation")}${sub.max_volt_kv ? ` (${sub.max_volt_kv} kV)` : ""}</span></div>` : ""}
            ${dcfc ? `
              <div class="wb-row">
                <span class="k">EV Fast Charging (DCFC)</span>
                <span class="v num"><b>${dcfc.dist_mi} mi</b> · ${dcfc.dc_fast_count} stalls (${esc(dcfc.ev_network || "Public")})${ev3?.dcfc_stalls_3mi ? ` · ${ev3.dcfc_stalls_3mi} within 3mi` : ""}</span>
              </div>` : ""}
            ${pg.three_phase_curb_proof ? `<div style="margin-top:4px;font-size:10.5px;color:#6ee7b7;">🔋 <b>3-Phase Curb Proof:</b> High-power DC Fast Charger ≤0.75 mi confirms heavy 480V 3-phase feeder &amp; EV dwell traffic nearby.</div>` : ""}
            ${plan && Number(plan.planned_mw || 0) > 0 ? `
              <div style="margin-top:6px;padding:5px 7px;background:rgba(168,85,247,0.12);border:1px solid rgba(168,85,247,0.34);border-radius:6px;font-size:10.5px;">
                <b style="color:#e879f9;">🚧 Planned Grid Pipeline (&lt;10 mi): ${plan.planned_projects} projects · ${plan.planned_mw} MW</b>${Number(plan.planned_bess_mw || 0) > 0 ? ` (${plan.planned_bess_mw} MW BESS)` : ""}
                ${planList.map((pr) => `<div style="margin-top:2px;">${esc(pr.plant_name)} · <b>${pr.total_mw} MW</b> ${esc(pr.technology || "")} (${pr.dist_mi} mi${pr.planned_op_year ? " · " + pr.planned_op_year : ""})</div>`).join("")}
              </div>` : ""}
            ${ng ? `<div class="wb-row" style="margin-top:4px;"><span class="k">Natural Gas Pipeline</span><span class="v num">${ng.dist_mi} mi · ${esc(ng.operator || "Pipeline")} (${esc(ng.pipe_type || "Tx")})${ng.gas_row_risk ? ' <span class="pill distress">ROW &lt;200ft</span>' : ""}</span></div>` : ""}
          </div>
        `;
      })() : "";

      const pa = d.public_assistance || null;
      const publicAssistHtml = pa ? (() => {
        const tr = pa.tract || null;
        const huds = pa.nearby_hud_housing || [];
        const sn = pa.snap_retailers_1mi || null;
        const soc = pa.nearby_social_facilities || [];
        const np = pa.nonprofit_land_owner || null;
        return `
          <div class="wb-sec" style="border-color:rgba(251,113,133,0.34);">
            <h4>
              <span>🏛 Public Assistance, Sec 8 &amp; Social Context</span>
              ${tr?.assistance_index != null ? `<span class="pill ${tr.assistance_index >= 55 ? "bear" : tr.assistance_index >= 30 ? "accent" : "bull"} num">Idx ${tr.assistance_index}/100</span>` : ""}
            </h4>
            ${np ? `
              <div style="margin-bottom:6px;padding:6px 8px;background:rgba(234,179,8,0.12);border:1px solid rgba(234,179,8,0.42);border-radius:6px;font-size:11px;color:#fde047;">
                <b>⛪ IRS Tax-Exempt Owner (${esc(np.org_category.replace(/_/g, " "))}):</b> ${esc(np.org_name)} · IRS Revenue ${fmtUsdFull(np.revenue_amt || 0)} · Assets ${fmtUsdFull(np.asset_amt || 0)}${np.is_land_rich_rev_light ? " — <b>Land-Rich / Rev-Light Off-Market Infill Target!</b>" : ""}
              </div>` : ""}
            ${tr ? `
              <div class="chip-row" style="margin-bottom:5px;">
                ${tr.snap_pct != null ? `<span class="pill ${tr.snap_pct >= 20 ? "bear" : "num"} num">SNAP ${Number(tr.snap_pct).toFixed(1)}%</span>` : ""}
                ${tr.hcv_voucher_count != null ? `<span class="pill accent num">Sec 8 HCV: ${fmtNum(tr.hcv_voucher_count)} (${Number(tr.hcv_voucher_pct || 0).toFixed(1)}%)</span>` : ""}
                ${tr.medicaid_pct != null ? `<span class="pill num">Medicaid ${Number(tr.medicaid_pct).toFixed(1)}%</span>` : ""}
                ${tr.severe_rent_burden_pct != null ? `<span class="pill ${tr.severe_rent_burden_pct >= 30 ? "bear" : "num"} num">Rent &gt;50% Inc: ${Number(tr.severe_rent_burden_pct).toFixed(1)}%</span>` : ""}
                ${tr.cash_assist_pct != null ? `<span class="pill num">TANF ${Number(tr.cash_assist_pct).toFixed(1)}%</span>` : ""}
                ${tr.ssi_pct != null ? `<span class="pill num">SSI ${Number(tr.ssi_pct).toFixed(1)}%</span>` : ""}
              </div>` : ""}
            ${sn && sn.total_1mi > 0 ? `
              <div class="wb-row"><span class="k">SNAP Stores (1 mi)</span><span class="v num"><b>${sn.total_1mi}</b> (${sn.supermarkets_1mi} Supermkt · ${sn.conv_dollar_1mi} Conv/Dollar · ${sn.small_grocery_1mi} Small Groc)</span></div>` : ""}
            ${huds.length ? `
              <div style="margin-top:5px;font-size:10.5px;">
                <b style="color:#fda4af;">HUD Public Housing &amp; Project-Based Sec 8 (&lt;1.5 mi):</b>
                ${huds.slice(0, 3).map((h) => `<div style="margin-top:2px;">${esc(h.property_name)} · <b>${h.assisted_units || h.total_units || "?"} u</b> (${h.dist_mi} mi${h.reac_score ? " · REAC " + h.reac_score : ""})</div>`).join("")}
              </div>` : ""}
            ${soc.length ? `
              <div style="margin-top:5px;font-size:10.5px;">
                <b style="color:#fbbf24;">Nearby Shelters, Clinics &amp; Correctional (&lt;2 mi):</b>
                ${soc.slice(0, 4).map((s) => `<div style="margin-top:2px;"><span class="pill" style="font-size:9px;padding:1px 4px;">${esc(s.facility_category.replace(/_/g, " "))}</span> ${esc(s.facility_name)} (${s.dist_mi} mi)</div>`).join("")}
              </div>` : ""}
          </div>
        `;
      })() : "";

      const am = d.alt_microlocation || null;
      const altMicroHtml = am ? (() => {
        const fi = am.nearest_fire_station || null;
        const ho = am.nearest_hospital || null;
        const rl = am.nearest_rail_transit || null;
        const bu = am.nearest_bus_stop || null;
        const tri = am.nearest_epa_tri || null;
        const p311 = am.charlotte_311_half_mi || null;
        return `
          <div class="wb-sec" style="border-color:rgba(56,189,248,0.34);">
            <h4><span>🛰 Alternative Micro-Location Pulse</span></h4>
            ${fi ? `<div class="wb-row"><span class="k">Nearest Fire Station</span><span class="v num"><b>${fi.dist_mi} mi</b> · ${esc(fi.facility_name)}${fi.iso_rural_surcharge_risk ? ' <span class="pill bear">ISO &gt;5mi</span>' : ""}</span></div>` : ""}
            ${ho ? `<div class="wb-row"><span class="k">Nearest Hospital</span><span class="v num"><b>${ho.dist_mi} mi</b> · ${esc(ho.facility_name)}${ho.beds_or_pop ? " (" + fmtNum(ho.beds_or_pop) + " beds)" : ""}</span></div>` : ""}
            ${rl ? `<div class="wb-row"><span class="k">Light Rail / Streetcar</span><span class="v num"><b>${rl.dist_mi} mi</b> · ${esc(rl.stop_name)} (${esc(rl.line_or_routes || "")})</span></div>` : ""}
            ${bu ? `<div class="wb-row"><span class="k">Nearest CATS Bus Stop</span><span class="v num"><b>${bu.dist_mi} mi</b> · ${esc(bu.stop_name)}${bu.avg_daily_boardings ? " (" + Math.round(bu.avg_daily_boardings) + "/day)" : ""}</span></div>` : ""}
            ${tri ? `<div class="wb-row"><span class="k">EPA TRI Toxic Plant</span><span class="v num"><b style="color:#f87171;">${tri.dist_mi} mi</b> · ${esc(tri.facility_name)}</span></div>` : ""}
            ${p311 ? `
              <div style="margin-top:6px;padding:5px 7px;background:rgba(192,132,252,0.10);border:1px solid rgba(192,132,252,0.30);border-radius:6px;font-size:10.5px;">
                <b style="color:#d8b4fe;">📣 Charlotte 311 Pulse (0.5 mi · FY25–26):</b>
                <div class="chip-row" style="margin-top:4px;">
                  ${p311.homeless_outreach ? `<span class="pill bear num">Outreach ${p311.homeless_outreach}</span>` : ""}
                  ${p311.sanitation_blight ? `<span class="pill num">Sanitation/Blight ${p311.sanitation_blight}</span>` : ""}
                  ${p311.housing_complaints ? `<span class="pill num">Housing ${p311.housing_complaints}</span>` : ""}
                  ${p311.zoning_complaints ? `<span class="pill num">Zoning ${p311.zoning_complaints}</span>` : ""}
                  ${p311.new_build_moveins ? `<span class="pill bull num">🏗 New-Build Carts ${p311.new_build_moveins}</span>` : ""}
                </div>
              </div>` : ""}
          </div>
        `;
      })() : "";

      const rq = d.retail_quality || null;
      const retailQualHtml = rq ? (() => {
        const c = rq.counts || {};
        const pos = rq.nearest_positive || [];
        const neg = rq.nearest_distress || [];
        const gCls = rq.score >= 65 ? "bull" : rq.score <= 35 ? "bear" : "accent";
        return `
          <div class="wb-sec" style="border-color:rgba(16,185,129,0.36);">
            <h4>
              <span>🏪 Retail Tenant Quality (${esc(rq.radius_used)})</span>
              <span class="pill ${gCls} num">Grade ${esc(rq.grade)} · ${rq.score}/100</span>
            </h4>
            <div class="wb-row"><span class="k">Implied Retail NNN Rent</span><span class="v num"><b>~$${Number(rq.est_retail_nnn_psf).toFixed(2)} / SF / yr</b>${rq.model_corr_nnn_r != null ? ` <span style="font-size:10px;color:var(--text-muted);">(NC r=${Number(rq.model_corr_nnn_r).toFixed(2)})</span>` : ""}</span></div>
            <div class="chip-row" style="margin:5px 0;">
              <span class="pill bull num">Prime Anchors (2mi): ${Number(c.affluent_2mi || 0) + Number(c.emerging_2mi || 0)}</span>
              <span class="pill ${Number(c.subprime_1mi || 0) >= 4 ? "bear" : "num"} num">Subprime (1mi): ${c.subprime_1mi || 0}</span>
              ${c.pawn_2mi ? `<span class="pill bear num">Pawn ${c.pawn_2mi}</span>` : ""}
              ${c.payday_2mi ? `<span class="pill bear num">Payday ${c.payday_2mi}</span>` : ""}
              ${c.vape_1mi ? `<span class="pill bear num">Vape/Smoke ${c.vape_1mi}</span>` : ""}
              ${c.cell_repair_1mi ? `<span class="pill bear num">Cell/Prepaid ${c.cell_repair_1mi}</span>` : ""}
              ${c.dollar_1mi ? `<span class="pill num">Dollar ${c.dollar_1mi}</span>` : ""}
              ${c.nail_1mi ? `<span class="pill num">Nail ${c.nail_1mi}</span>` : ""}
              ${c.laundromat_1mi ? `<span class="pill num">Laundromat ${c.laundromat_1mi}</span>` : ""}
            </div>
            ${pos.length ? `<div style="margin-top:4px;font-size:10.5px;"><b style="color:#6ee7b7;">Prime / Gentrifying Anchors:</b> ${pos.map((x) => `${esc(x.tenant_name)} (${x.dist_mi} mi)`).join(" · ")}</div>` : ""}
            ${neg.length ? `<div style="margin-top:4px;font-size:10.5px;"><b style="color:#fda4af;">Subprime / Distress Signals:</b> ${neg.map((x) => `${esc(x.tenant_name)} (${x.dist_mi} mi)`).join(" · ")}</div>` : ""}
          </div>
        `;
      })() : "";

      return `
        ${aiBlock}
        ${localHdoHtml}
        ${bldgCondHtml}
        ${broadbandHtml}
        ${powerGridHtml}
        ${retailQualHtml}
        ${publicAssistHtml}
        ${altMicroHtml}
        ${listHtml}
        ${rentEngineHtml}
        ${blueprintsHtml}
        ${infraHtml}
        ${brandDemandHtml}
        ${useStackHtml}
        ${growthForecastHtml}
        ${rivalBreakdownHtml}
        ${flipCreHtml}
        ${s8IncHtml}
        ${bankHtml}
        ${occHtml}
        <div class="wb-sec">
          <h4>Market &amp; Trade-Area Fundamentals</h4>
          <div class="kv-grid">
            <div class="k">Resolved Use</div><div class="v">${esc(enr.current_use_and_tenants?.resolved_current_use || p.land_use_desc || "—")}</div>
            <div class="k">Tract HH Income</div><div class="v num">${fmtUsdFull(cen.median_household_income)}</div>
            <div class="k">4y Pop Growth</div><div class="v num">${mac.pep_pop_growth_4y_pct != null ? mac.pep_pop_growth_4y_pct + "%" : "—"}</div>
            <div class="k">Est. Monthly Rent</div><div class="v num">${fmtUsdFull(re?.rent_mid_monthly || enr.rent_investment?.estimated_monthly_rent)} (${re?.gross_yield_pct != null ? re.gross_yield_pct + "% gross yield" : (enr.rent_investment?.rent_yield_pct != null ? enr.rent_investment.rent_yield_pct + "% yield" : "—")})</div>
            <div class="k">Violent Crime</div><div class="v">${crm.crime_tier ? esc(crm.crime_tier) + " (" + fmtNum(crm.county_violent_crime_rate) + "/100k)" : "—"}</div>
            <div class="k">Owner Motivation</div><div class="v num">${cl ? Math.round(cl.motivation_score) + "/100 (" + esc(cl.cluster_kind.replace(/_/g, " ")) + ")" : "—"}</div>
          </div>
          <details style="margin-top:8px;font-size:11px;color:var(--text-secondary);">
            <summary style="cursor:pointer;color:var(--text-muted);">Civic, Political &amp; Hazard Metadata</summary>
            <div class="kv-grid" style="margin-top:6px;">
              <div class="k">2024 Politics</div><div class="v">${pol.pres_margin_pct != null ? (pol.pres_margin_pct >= 0 ? "D+" : "R+") + Math.abs(pol.pres_margin_pct).toFixed(1) + "%" : "—"}</div>
              <div class="k">FEMA Flood / NRI</div><div class="v">${esc(p.fema_flood_zone || "X")} · ${esc(enr.risk_hazards?.nri_risk_rating || "—")}</div>
              <div class="k">Seismic SDC</div><div class="v">${esc(enr.seismic?.seismic_sdc || "—")}</div>
              <div class="k">Historic NRHP</div><div class="v">${enr.historic?.is_historic_district || enr.historic?.is_historic_landmark ? "YES (" + esc(enr.historic.historic_site_name || "") + ")" : "No"}</div>
              <div class="k">Parcel ID</div><div class="v num">${esc(p.parcel_id)}</div>
            </div>
          </details>
        </div>
      `;
    }

    if (state.wbTab === "pricing") {
      const debt = computeDebtFloor(ap.ownerNet);
      const compMed = computeCompMedian(ap.comps);
      const ask = d.listings?.[0]?.asking_price ? Number(d.listings[0].asking_price) : null;
      const avm = enr.valuation_deal?.avm_value ? Number(enr.valuation_deal.avm_value) : null;
      const assd = Number(p.assessed_total || 0);
      const maxVal = Math.max(debt.total, assd, compMed || 0, avm || 0, ask || 0, state.calcInputs.offer || 1, 1);

      const anchors = [
        { lbl: "Debt Floor", val: debt.total, col: "#f43f5e" },
        { lbl: "Tax Assessed", val: assd, col: "#64748b" },
        { lbl: "Comp Median", val: compMed, col: "#fb7185" },
        { lbl: "AVM Est.", val: avm, col: "#38bdf8" },
        { lbl: "Asking Price", val: ask, col: "#10b981" },
        { lbl: "Your Offer", val: state.calcInputs.offer, col: "#fbbf24" },
      ].filter((a) => a.val && a.val > 0);

      const allIn = (state.calcInputs.offer || 0) + (state.calcInputs.capex || 0);
      const yoc = allIn > 0 ? ((state.calcInputs.noi || 0) / allIn) * 100 : 0;
      const refBasis = ask || avm || compMed || assd;
      const disc = refBasis > 0 ? (((state.calcInputs.offer - refBasis) / refBasis) * 100) : 0;
      const cushion = state.calcInputs.offer - debt.total;
      const levItems = buildLeverageItems();

      return `
        <div class="wb-sec">
          <h4>Price Anchor Ruler</h4>
          ${anchors.map((a) => `
            <div class="ruler-row">
              <span style="color:var(--text-secondary);">${a.lbl}</span>
              <div class="ruler-track"><div class="ruler-fill" style="width:${Math.max(4, Math.round((a.val / maxVal) * 100))}%;background:${a.col};"></div></div>
              <span class="num" style="text-align:right;font-weight:600;">${fmtUsd(a.val)}</span>
            </div>
          `).join("")}
        </div>

        <div class="wb-sec">
          <h4>Interactive Offer Basis Calculator</h4>
          <div class="calc-grid">
            <div>
              <div class="kpi-lbl">Target Offer ($)</div>
              <input class="field-input num" id="calc-offer" type="number" step="25000" value="${state.calcInputs.offer}" style="margin-top:3px;" />
            </div>
            <div>
              <div class="kpi-lbl">Rehab CapEx ($)</div>
              <input class="field-input num" id="calc-capex" type="number" step="25000" value="${state.calcInputs.capex}" style="margin-top:3px;" />
            </div>
            <div>
              <div class="kpi-lbl">Stab. NOI ($)</div>
              <input class="field-input num" id="calc-noi" type="number" step="10000" value="${state.calcInputs.noi}" style="margin-top:3px;" />
            </div>
          </div>
          <div class="calc-out-grid" id="calc-outputs">
            <div class="kpi-tile">
              <div class="kpi-lbl">All-In Basis</div>
              <div class="kpi-val num">${fmtUsd(allIn)}</div>
              <div class="kpi-sub">${disc >= 0 ? "+" : ""}${disc.toFixed(0)}% vs ${ask ? "Ask" : "Ref"}</div>
            </div>
            <div class="kpi-tile">
              <div class="kpi-lbl">Yield on Cost</div>
              <div class="kpi-val num" style="color:${yoc >= 9 ? "var(--sem-bull-fg)" : "var(--sem-distress-fg)"};">${yoc.toFixed(1)}%</div>
              <div class="kpi-sub">NOI / All-In</div>
            </div>
            <div class="kpi-tile">
              <div class="kpi-lbl">Debt Cushion</div>
              <div class="kpi-val num" style="color:${debt.total > 0 && cushion < 0 ? "var(--sem-bear-fg)" : "var(--sem-bull-fg)"};">${debt.total > 0 ? (cushion >= 0 ? "+" : "") + fmtUsd(cushion) : "No Debt"}</div>
              <div class="kpi-sub">${debt.total > 0 && cushion < 0 ? "⚠ Below Payoff!" : "Above Payoff"}</div>
            </div>
          </div>
        </div>

        <div class="wb-sec">
          <h4>Negotiation Leverage Checklist</h4>
          ${levItems.map((it) => `
            <label style="display:flex;align-items:flex-start;gap:7px;padding:4px 0;font-size:11.5px;cursor:pointer;">
              <input type="checkbox" data-lev-id="${esc(it.id)}" ${state.leverageChecked.has(it.id) ? "checked" : ""} />
              <span>${esc(it.label)}</span>
            </label>
          `).join("")}
        </div>

        <div class="wb-sec">
          <h4>
            <span>Arms-Length Sales Comps (${ap.comps.length})</span>
            <button class="chip active-filter" id="wb-plot-comps">Plot on Map</button>
          </h4>
          ${ap.comps.length ? ap.comps.map((c, idx) => {
            const ac = c.lot_sqft ? Number(c.lot_sqft) / 43560 : null;
            const ppa = ac && ac > 0.05 && c.last_sale_price ? Number(c.last_sale_price) / ac : null;
            const locBadge = c.same_neighborhood ? ` <span class="pill bull" style="font-size:9px;padding:1px 5px;">LOCAL</span>` : "";
            const scBadge = c.comp_score != null ? ` · ${Math.round(c.comp_score)}% match` : "";
            return `
              <div class="wb-row" style="cursor:pointer;" data-comp-lon="${c.longitude ?? ""}" data-comp-lat="${c.latitude ?? ""}" data-comp-cid="${esc(c.canonical_id)}">
                <div style="display:flex;justify-content:space-between;gap:6px;align-items:center;">
                  <span><b>#${idx + 1} ${esc(c.situs_address || c.parcel_id)}</b>${locBadge}</span>
                  <b class="num" style="color:var(--map-comp);">${fmtUsdFull(c.last_sale_price)}</b>
                </div>
                <div class="num" style="font-size:10.5px;color:var(--text-secondary);">
                  ${c.distance_miles}mi · ${esc(c.last_sale_date || "")}${ac ? " · " + ac.toFixed(2) + "ac" : ""}${ppa ? " (" + fmtUsd(ppa) + "/ac)" : ""}${c.year_built ? " · " + c.year_built : ""}${c.zoning_code ? " · " + esc(c.zoning_code) : ""}${scBadge}
                </div>
              </div>
            `;
          }).join("") : `<div style="font-size:11.5px;color:var(--text-muted);">No single-parcel arms-length sales comps within 2.5 miles in last 3 years.</div>`}
        </div>
      `;
    }

    if (state.wbTab === "owner") {
      const n = ap.ownerNet || {};
      const c = n.cluster;
      const tierPill = c ? `<span class="pill ${c.cluster_kind === "institutional_syndicator" ? "planned" : c.cluster_kind === "regional_operator" ? "accent" : "bull"}">${esc((c.cluster_kind || "").replace(/_/g, " "))}</span>` : "";

      const distRows = [
        ...(n.tax_delinquency || []).map((td) => `<div class="wb-row" style="border-left:2px solid var(--sem-bear);padding-left:8px;"><b style="color:var(--sem-bear-fg);">${td.status === "tax_foreclosure" ? "TAX FORECLOSURE" : "TAX DELINQUENT"}</b> · <b class="num">${fmtUsdFull(td.amount_due)}</b> (${td.tax_year || "Active"})<div style="font-size:10.5px;color:var(--text-muted);">${esc(td.site_address || "")} · ${esc(td.source_id)}</div></div>`),
        ...(n.sba_loans || []).map((l) => `<div class="wb-row" style="${l.is_chargeoff ? "border-left:2px solid var(--sem-bear);padding-left:8px;" : ""}"><b>SBA ${esc(l.program.toUpperCase())}</b> · <b class="num">${fmtUsdFull(l.gross_approval_usd)}</b> (${esc(l.approval_date || "—")}) · <b>${esc(l.loan_status || "—")}</b>${l.is_chargeoff ? ` <span class="pill bear">CHARGE-OFF</span>` : ""}<div style="font-size:10.5px;color:var(--text-muted);">${esc(l.borrower_name)} · ${esc(l.bank_or_cdc_name || "")}</div></div>`),
        ...(n.cmbs_loans || []).map((cm) => `<div class="wb-row"><b>CMBS Loan</b> · <b class="num">${fmtUsdFull(cm.evidence_json?.loan_balance)}</b> · Mat ${esc(cm.maturity_date || "—")}${cm.evidence_json?.is_specially_serviced ? ` <span class="pill bear">SPECIALLY SERVICED</span>` : ""}</div>`),
      ].join("");

      const outreachRows = [
        ...(n.sec_form_d || []).map((f) => `<div class="wb-row"><b>SEC Form D</b> · <b class="num">${fmtUsdFull(f.total_sold_usd || f.total_offering_usd)}</b> (${esc(f.filing_date || "—")}) · ${esc(f.industry_group || "")}${f.phone ? ` · <span class="num" style="color:var(--accent);">${esc(f.phone)}</span>` : ""}</div>`),
        ...(n.nc_licenses || []).slice(0, 5).map((lc) => `<div class="wb-row"><b>${esc(lc.source_id)}</b> · ${esc(lc.license_type || "")}${lc.raw_attributes?.owner_affil ? ` · Affil: <b>${esc(lc.raw_attributes.owner_affil)}</b>` : ""}${lc.raw_attributes?.phone ? ` · <span class="num" style="color:var(--accent);">${esc(lc.raw_attributes.phone)}</span>` : ""}<div style="font-size:10.5px;color:var(--text-muted);">${esc(lc.dba_name || lc.business_name)} · ${esc(lc.street_address || "")}</div></div>`),
      ].join("");

      const sisEnts = (n.sister_entities || []).filter((s) => !n.entity || s.entity_id !== n.entity.entity_id);
      const sisParcels = n.sister_parcels || [];

      return `
        ${c ? `
          <div class="wb-sec" style="border-color:var(--accent-border);">
            <h4>
              <span>Owner Cluster &amp; Seller Motivation</span>
              ${tierPill}
            </h4>
            <div style="display:flex;justify-content:space-between;align-items:baseline;">
              <b style="font-size:13px;">${esc(c.cluster_label)}</b>
              <span class="num" style="font-size:13px;font-weight:700;color:${c.motivation_score >= 30 ? "var(--sem-distress-fg)" : "var(--text-secondary)"};">${Math.round(c.motivation_score)}/100</span>
            </div>
            <div class="mot-bar"><div class="mot-fill" style="width:${Math.min(100, Math.max(4, c.motivation_score))}%;"></div></div>
            <div class="num" style="font-size:11px;color:var(--text-secondary);">
              <b>${c.entity_count}</b> entities · <b>${c.parcel_count}</b> parcels${c.carwash_count ? ` (${c.carwash_count} washes)` : ""} · <b>${fmtUsd(c.total_assessed_usd)}</b> assessed
              ${c.estimated_principal_age ? ` · Age <b>~${c.estimated_principal_age}</b>` : ""}
              ${(c.sales_last_24m || c.acquisitions_last_24m) ? `<br/>24m Velocity: <b>${c.sales_last_24m}</b> sold / <b>${c.acquisitions_last_24m}</b> acquired` : ""}
            </div>
            ${(c.motivation_drivers || []).length ? `<div style="margin-top:6px;display:flex;flex-direction:column;gap:3px;font-size:11px;color:var(--sem-distress-fg);">${c.motivation_drivers.map((dr) => `<div>• ${esc(dr)}</div>`).join("")}</div>` : ""}
            ${sisParcels.length ? `<button class="btn-primary" id="wb-plot-portfolio" style="width:100%;margin-top:8px;">✦ Plot Sister Portfolio on Map (${sisParcels.length} parcels)</button>` : ""}
          </div>` : ""}

        <div class="wb-sec">
          <h4>Verified Decision-Makers / Principals (${(n.principals || []).length})</h4>
          ${(n.principals || []).length ? n.principals.map((pr) => `
            <div class="wb-row">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
                <b>${esc(pr.full_name)}${pr.estimated_age ? ` <span class="num" style="color:var(--accent);">~${pr.estimated_age}y</span>` : ""}</b>
                <div style="display:flex;gap:4px;align-items:center;">
                  <span class="pill ${pr.evidence_tier === "proven_record" ? "bull" : "accent"}">${esc(pr.rel_type)} ${Math.round((pr.confidence || 0) * 100)}%</span>
                  <button class="icon-btn" style="width:20px;height:20px;font-size:10px;color:var(--sem-bear-fg);" data-reject-edge="${esc(pr.edge_id)}" title="Reject wrong link">✕</button>
                </div>
              </div>
              <div style="font-size:11px;color:var(--text-secondary);margin-top:2px;">
                ${pr.occupation ? `<span style="color:var(--sem-distress-fg);">${esc(pr.occupation)}${pr.employer ? " @ " + esc(pr.employer) : ""}</span> · ` : ""}
                ${pr.political_giving_usd >= 500 ? `<span class="num" style="color:var(--sem-planned-fg);">${fmtUsdFull(pr.political_giving_usd)} FEC</span> · ` : ""}
                ${esc(pr.primary_city || "")}${pr.primary_state ? ", " + esc(pr.primary_state) : ""} ${pr.voter_status ? `(${esc(pr.voter_status)})` : ""}
              </div>
            </div>
          `).join("") : `<div style="font-size:11.5px;color:var(--text-muted);">No verified principal resolved yet at $0 public records.</div>`}
        </div>

        ${distRows ? `<div class="wb-sec" style="border-color:var(--sem-bear-bd);"><h4>Hard Distress &amp; Debt Payoff Floor</h4>${distRows}</div>` : ""}
        ${outreachRows ? `<div class="wb-sec"><h4>Syndication &amp; Direct Outreach Clues</h4>${outreachRows}</div>` : ""}

        ${sisEnts.length ? `
          <div class="wb-sec">
            <h4>Sister LLCs / Holding Entities (${sisEnts.length})</h4>
            ${sisEnts.slice(0, 10).map((s) => `
              <div class="wb-row" style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
                <div>
                  <b>${esc(s.entity_name)}</b>
                  <div class="num" style="font-size:10.5px;color:var(--text-muted);">${s.parcel_count} parcels · ${fmtUsd(s.total_assessed_usd)} · ${esc(s.membership_basis)}</div>
                </div>
                <button class="chip" style="border-color:var(--sem-bear-bd);color:var(--sem-bear-fg);" data-split-ent="${esc(s.entity_id)}">Split</button>
              </div>
            `).join("")}
          </div>` : ""}

        ${sisParcels.length ? `
          <div class="wb-sec">
            <h4>Other Portfolio Parcels (${sisParcels.length})</h4>
            ${sisParcels.map((sp) => `
              <div class="wb-row" style="cursor:pointer;" data-open-sis="${esc(sp.canonical_id)}">
                <div style="display:flex;justify-content:space-between;">
                  <span style="color:var(--accent);font-weight:600;">${esc(sp.situs_address || sp.canonical_id.slice(0, 8))}</span>
                  <span class="num">${fmtUsd(sp.assessed_total)}</span>
                </div>
                <div style="font-size:10.5px;color:var(--text-secondary);">
                  ${esc(sp.situs_city || "")}${sp.carwash_status ? ` · <span style="color:var(--sem-bull-fg);">wash:${esc(sp.carwash_status)}</span>` : ""}${sp.active_asking_price ? ` · <span style="color:var(--sem-distress-fg);">LISTED ${fmtUsd(sp.active_asking_price)}</span>` : ""}
                </div>
              </div>
            `).join("")}
          </div>` : ""}

        ${(n.weak_clues || []).length ? `
          <details class="wb-sec">
            <summary style="cursor:pointer;font-size:11px;color:var(--text-muted);">Investigative Weak Clues (${n.weak_clues.length} — Not Auto-Merged)</summary>
            <div style="margin-top:6px;font-size:11px;color:var(--text-secondary);">
              ${n.weak_clues.map((w) => `<div class="wb-row">${esc(w.other_entity_name || w.other_entity_id)} (${w.other_parcel_count || 0} lots · ${Math.round((w.confidence || 0) * 100)}%)</div>`).join("")}
            </div>
          </details>` : ""}
      `;
    }

    if (state.wbTab === "zoning") {
      const imp = ap.improvements;
      if (!imp) {
        loadWorkbenchImprovements();
        return `<div style="color:var(--accent);font-size:12px;padding:12px;">Analyzing Zoning × NC Building Codes ("What Can I Build?")…</div>`;
      }
      const pws = imp.improvement_pathways || [];
      return `
        <div class="wb-sec">
          <h4>
            <span>Zoning Classification</span>
            ${p.zoning_code ? `<button class="chip active-filter" id="wb-jump-udo">Search UDO: ${esc(p.zoning_code)} ↗</button>` : ""}
          </h4>
          <div style="font-size:13px;font-weight:700;">${esc(imp.zoning_classification || p.zoning_code || "Unmapped Zoning")}</div>
          ${p.split_zoned ? `<div class="pill distress" style="margin-top:5px;">Split-Zoned Parcel</div>` : ""}
        </div>
        <div class="wb-sec">
          <h4>Improvement Pathways &amp; NC Code Rules (${pws.length})</h4>
          ${pws.map((pw) => `
            <div class="wb-row">
              <div style="display:flex;justify-content:space-between;align-items:center;">
                <b>${esc(pw.label)}</b>
                <span class="pill ${pw.status === "LIKELY_ALLOWED" ? "bull" : pw.status === "RESTRICTED" ? "bear" : "distress"}">${esc(pw.status)}</span>
              </div>
              <div style="font-size:11px;color:var(--text-secondary);margin-top:3px;">${esc(pw.zoning_notes || "")}</div>
              ${(pw.building_code_requirements || []).slice(0, 3).map((r) => `<div style="font-size:10.5px;color:var(--accent);margin-top:3px;">§ ${esc(r.section_num)} (${esc(r.code_family)}): ${esc(r.heading || "")}</div>`).join("")}
            </div>
          `).join("")}
        </div>
      `;
    }

    // Tab 5: Deeds, Permits & Code Violations
    const chain = d.ownership_history || [];
    const perms = d.permits || [];
    const viols = d.violations || [];
    return `
      ${viols.length ? `
        <div class="wb-sec" style="border-color:var(--sem-bear-bd);">
          <h4>Code Enforcement &amp; Violations (${viols.length})</h4>
          ${viols.slice(0, 10).map((v) => `
            <div class="wb-row">
              <div style="display:flex;justify-content:space-between;">
                <b style="color:var(--sem-bear-fg);">${esc(v.violation_type || "Violation")} · ${esc(v.case_number || "")}</b>
                <span class="pill ${v.closed_date ? "" : "bear"}">${esc(v.status || (v.closed_date ? "Closed" : "Open"))}</span>
              </div>
              <div style="font-size:11px;color:var(--text-secondary);margin-top:2px;">
                Opened ${esc(v.opened_date || "—")}${v.closed_date ? " · Closed " + esc(v.closed_date) : ""} ${v.description ? "· " + esc(v.description.slice(0, 140)) : ""}
              </div>
            </div>
          `).join("")}
        </div>` : ""}
      <div class="wb-sec">
        <h4>Chronological Deed &amp; Ownership Chain (${chain.length})</h4>
        ${chain.length ? chain.slice(0, 15).map((tr) => `
          <div class="wb-row">
            <div style="display:flex;justify-content:space-between;">
              <b class="num">${esc(tr.sale_date || tr.recording_date || "—")}</b>
              <b class="num" style="color:var(--sem-bull-fg);">${tr.allocated_price ? fmtUsdFull(tr.allocated_price) : "$0 / Non-Arm"}</b>
            </div>
            <div style="font-size:11px;color:var(--text-secondary);margin-top:2px;">
              ${esc(tr.grantor_name || "Prior")} → <b style="color:var(--text-primary);">${esc(tr.grantee_name || "Buyer")}</b>
              ${tr.hold_years != null ? ` · <span class="num">Held ${tr.hold_years}y</span>` : ""}
              ${tr.price_change_pct != null ? ` · <span class="num" style="color:${tr.price_change_pct >= 0 ? "var(--sem-bull-fg)" : "var(--sem-bear-fg)"};">${tr.price_change_pct >= 0 ? "+" : ""}${tr.price_change_pct}%</span>` : ""}
            </div>
          </div>
        `).join("") : `<div style="font-size:11.5px;color:var(--text-muted);">No linked county deeds on record.</div>`}
      </div>
      <div class="wb-sec">
        <h4>Matched Building Permits (${perms.length})</h4>
        ${perms.length ? perms.slice(0, 12).map((pm) => `
          <div class="wb-row">
            <div style="display:flex;justify-content:space-between;">
              <b>${esc(pm.permit_type || "Permit")} ${esc(pm.permit_number || "")}</b>
              <span class="num">${pm.valuation ? fmtUsd(pm.valuation) : esc(pm.status || "")}</span>
            </div>
            <div style="font-size:11px;color:var(--text-secondary);margin-top:2px;">${esc((pm.description || "").slice(0, 150))}</div>
          </div>
        `).join("") : `<div style="font-size:11.5px;color:var(--text-muted);">No matched permits on record.</div>`}
      </div>
    `;
  }

  async function loadWorkbenchImprovements() {
    const cid = state.activeParcel?.dossier?.parcel?.canonical_id;
    if (!cid) return;
    const res = await fetch(`/api/parcels/${encodeURIComponent(cid)}/improvements`);
    if (res.ok && state.activeParcel?.dossier?.parcel?.canonical_id === cid) {
      state.activeParcel.improvements = await res.json();
      if (state.wbTab === "zoning") {
        $("wb-body").innerHTML = renderWbTabContent();
        bindWorkbenchBodyEvents();
      }
    }
  }

  async function triggerOnDemandAiReview() {
    const cid = state.activeParcel?.dossier?.parcel?.canonical_id;
    if (!cid) return;
    showToast("Dispatching 7 Tri-Lab Specialist Desks… (~15s)", "accent");
    $("radar-dot").classList.add("busy");
    try {
      const res = await fetch(`/api/ai/parcels/${encodeURIComponent(cid)}/review`, { method: "POST" });
      if (res.ok) {
        showToast("7-Desk Dual-Graph AI review complete!", "bull");
        await Promise.all([openParcelWorkbench(cid, "overview"), loadAiOverview(), refreshAiDealsLayer()]);
      } else {
        showToast("AI review failed", "bear");
      }
    } finally {
      $("radar-dot").classList.remove("busy");
    }
  }

  function copyLoiBrief() {
    const ap = state.activeParcel;
    if (!ap) return;
    const p = ap.dossier.parcel;
    const cl = ap.ownerNet?.cluster;
    const debt = computeDebtFloor(ap.ownerNet);
    const principals = (ap.ownerNet?.principals || []).map((pr) => `${pr.full_name}${pr.estimated_age ? " (~" + pr.estimated_age + "y)" : ""}${pr.occupation ? " - " + pr.occupation : ""}`).join("; ") || "TBD";
    const levers = buildLeverageItems().filter((i) => state.leverageChecked.has(i.id)).map((i) => `- ${i.label}`).join("\n");
    const txt = [
      `# pzil Offer & Outreach Brief — ${p.situs_address || p.parcel_id}, ${p.situs_city || ""} NC`,
      `- **Owner:** ${p.owner_name || "Unknown"} (${cl ? cl.cluster_kind + ", " + cl.entity_count + " entities / " + cl.parcel_count + " parcels, Motivation " + Math.round(cl.motivation_score) + "/100" : "Single Entity"})`,
      `- **Verified Principals:** ${principals}`,
      `- **Mailing Address:** ${p.mail_address || ""}, ${p.mail_city || ""} ${p.mail_state || ""} ${p.mail_zip5 || ""}`,
      `- **Valuation Anchors:** Assessed ${fmtUsdFull(p.assessed_total)} | AVM ${fmtUsdFull(ap.dossier.enrichment?.valuation_deal?.avm_value)} | Comp Median ${fmtUsdFull(computeCompMedian(ap.comps))} | Debt Floor ${fmtUsdFull(debt.total)} (${debt.summary})`,
      `- **Target Offer / CapEx / NOI:** Offer ${fmtUsdFull(state.calcInputs.offer)} | CapEx ${fmtUsdFull(state.calcInputs.capex)} | Stabilized NOI ${fmtUsdFull(state.calcInputs.noi)}`,
      `- **Traffic & Lot:** ${fmtNum(ap.dossier.enrichment?.traffic?.direct_vpd)} VPD | ${p.lot_acres || "?"} ac | Zoning ${p.zoning_code || "?"}`,
      `\n**Key Negotiation Levers:**\n${levers}`,
    ].join("\n");
    navigator.clipboard.writeText(txt).then(() => showToast("Copied Markdown LOI & Outreach Brief!", "bull"));
  }

  function bindWorkbenchEvents() {
    $("wb-close").onclick = closeWorkbench;
    $("wb-copy-link").onclick = () => {
      navigator.clipboard.writeText(window.location.href).then(() => showToast("Parcel deep link copied!", "bull"));
    };
    $("wb-run-ai").onclick = triggerOnDemandAiReview;
    $("wb-fit-3mi").onclick = () => fitTradeArea(3.2);
    $("wb-copy-brief").onclick = copyLoiBrief;

    document.querySelectorAll("#wb-tabs .wb-tab").forEach((b) => {
      b.onclick = () => {
        state.wbTab = b.dataset.tab;
        renderWorkbench();
      };
    });
    bindWorkbenchBodyEvents();
  }

  function bindWorkbenchBodyEvents() {
    const body = $("wb-body");
    if (!body) return;

    const inlineAi = $("wb-run-ai-inline");
    if (inlineAi) inlineAi.onclick = triggerOnDemandAiReview;

    body.querySelectorAll("[data-desk]").forEach((el) => {
      el.onclick = () => {
        state.activeParcel.selectedDeskCode = el.dataset.desk;
        body.innerHTML = renderWbTabContent();
        bindWorkbenchBodyEvents();
      };
    });

    const deal = state.activeParcel?.dossier?.ai_deal;
    if (deal) {
      if ($("wb-deal-approve")) $("wb-deal-approve").onclick = () => decideDeal(deal.id, "approved", null);
      if ($("wb-deal-watch")) $("wb-deal-watch").onclick = () => decideDeal(deal.id, "watching", null);
      if ($("wb-deal-pass")) $("wb-deal-pass").onclick = () => decideDeal(deal.id, "passed", "Passed from Deal Workbench");
    }

    // Live Offer Calculator inputs
    for (const [id, key] of [["calc-offer", "offer"], ["calc-capex", "capex"], ["calc-noi", "noi"]]) {
      const el = $(id);
      if (el) {
        el.oninput = () => {
          state.calcInputs[key] = Number(el.value || 0);
          body.innerHTML = renderWbTabContent();
          bindWorkbenchBodyEvents();
          const refocused = $(id);
          if (refocused) { refocused.focus(); refocused.setSelectionRange(refocused.value.length, refocused.value.length); }
        };
      }
    }

    body.querySelectorAll("[data-rent-beds]").forEach((btn) => {
      btn.onclick = async () => {
        const b = Number(btn.dataset.rentBeds);
        const cid = state.activeParcel?.dossier?.parcel?.canonical_id;
        if (!cid) return;
        btn.textContent = "…";
        try {
          const r = await fetch(`/api/parcels/${encodeURIComponent(cid)}/rent-estimate?beds=${b}`);
          if (r.ok) {
            state.activeParcel.rentEst = await r.json();
            body.innerHTML = renderWbTabContent();
            bindWorkbenchBodyEvents();
          }
        } catch (_) {}
      };
    });

    body.querySelectorAll("[data-lev-id]").forEach((cb) => {
      cb.onchange = () => {
        if (cb.checked) state.leverageChecked.add(cb.dataset.levId);
        else state.leverageChecked.delete(cb.dataset.levId);
      };
    });

    const plotCompsBtn = $("wb-plot-comps");
    if (plotCompsBtn) plotCompsBtn.onclick = () => { state.stageToggles.comps = true; renderDealStage(); fitTradeArea(2.8); };

    body.querySelectorAll("[data-comp-cid]").forEach((el) => {
      el.onclick = () => {
        if (el.dataset.compLon && el.dataset.compLat) flySmart(el.dataset.compLon, el.dataset.compLat, 16.5);
      };
    });

    const plotPortBtn = $("wb-plot-portfolio");
    if (plotPortBtn) plotPortBtn.onclick = fitOwnerPortfolio;

    body.querySelectorAll("[data-open-sis]").forEach((el) => {
      el.onclick = () => openParcelWorkbench(el.dataset.openSis, "owner");
    });

    body.querySelectorAll("[data-reject-edge]").forEach((btn) => {
      btn.onclick = async () => {
        await fetch("/api/identity/override", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: "reject_edge", edge_id: btn.dataset.rejectEdge, reason: "Rejected in Workbench" }),
        });
        showToast("Rejected incorrect link — graph updated", "bull");
        openParcelWorkbench(state.activeParcel.dossier.parcel.canonical_id, "owner");
      };
    });

    body.querySelectorAll("[data-split-ent]").forEach((btn) => {
      btn.onclick = async () => {
        await fetch("/api/identity/override", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: "split_entity", entity_id: btn.dataset.splitEnt, reason: "Split bad cluster merge in Workbench" }),
        });
        showToast("Split entity out of cluster", "bull");
        openParcelWorkbench(state.activeParcel.dossier.parcel.canonical_id, "owner");
      };
    });

    const jumpUdo = $("wb-jump-udo");
    if (jumpUdo) {
      jumpUdo.onclick = () => {
        switchMode("intel");
        switchIntelSub("codes");
        $("code-family").value = "udo_zoning";
        runCodeSearch(state.activeParcel.dossier.parcel.zoning_code || "");
      };
    }
  }

  function closeWorkbench() {
    state.workbenchOpen = false;
    document.body.classList.remove("workbench-open");
    syncMapPadding();
  }

  // === Calibration Modal ===
  async function openCalibrationModal() {
    $("modal-backdrop").classList.add("open");
    $("modal-card").innerHTML = `<div style="color:var(--accent);">Loading Phase 4 Desk Calibration &amp; Owner Pilot Scorecard…</div>`;
    const [learnRes, pilotRes] = await Promise.all([fetch("/api/ai/learning"), fetch("/api/identity/pilot-metrics?state_fips=37")]);
    const learn = learnRes.ok ? await learnRes.json() : {};
    const pilot = pilotRes.ok ? await pilotRes.json() : {};
    const ps = pilot.summary || {};
    const pg = pilot.gates || {};

    $("modal-card").innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
        <h3 style="margin:0;font-size:15px;">Dual-Graph Desk Calibration &amp; NC Owner Graph Pilot</h3>
        <button class="icon-btn" id="close-modal">✕</button>
      </div>
      <div class="kpi-strip" style="border-radius:10px;margin-bottom:10px;">
        <div class="kpi-tile"><div class="kpi-lbl">Entity→Person/Fac ID</div><div class="kpi-val num" style="color:var(--sem-bull-fg);">${pg.entity_to_person_id_pct ?? "—"}%</div><div class="kpi-sub">Target ≥ 45% ($0)</div></div>
        <div class="kpi-tile"><div class="kpi-lbl">Sister-LLC Discovery</div><div class="kpi-val num" style="color:var(--sem-bull-fg);">${pg.hidden_sister_portfolio_pct ?? "—"}%</div><div class="kpi-sub">${ps.corp_hidden_portfolio_discovered || 0} corp washes</div></div>
        <div class="kpi-tile"><div class="kpi-lbl">Age 65+ / SBA / Tax</div><div class="kpi-val num">${ps.succession_age_65plus || 0} / ${ps.sba_loan_matched || 0} / ${ps.tax_delinquent_cluster_matched || 0}</div><div class="kpi-sub">Live pricing levers</div></div>
      </div>
      <div class="wb-sec">
        <h4>Specialist Desk Provenance &amp; Calibration</h4>
        ${(learn.calibration || []).map((c) => `
          <div class="wb-row num" style="display:grid;grid-template-columns:175px 85px 75px 85px 1fr;gap:6px;">
            <b>${esc(c.desk_code)}</b>
            <span style="color:var(--accent);">${esc(c.lab_family)}</span>
            <span>${c.total_verdicts} runs</span>
            <span style="color:var(--sem-bull-fg);">${c.provenance_rate_pct}% prov</span>
            <span>wt <b>${c.suggested_weight}x</b></span>
          </div>
        `).join("")}
      </div>
    `;
    $("close-modal").onclick = () => $("modal-backdrop").classList.remove("open");
  }

  // === Navigation & Global Controls Wiring ===
  function switchMode(mode) {
    state.mode = mode;
    if (!state.railOpen) toggleRail(true);
    document.querySelectorAll(".mode-btn").forEach((b) => b.classList.toggle("active", b.dataset.mode === mode));
    document.querySelectorAll(".mode-pane").forEach((p) => p.classList.toggle("active", p.id === "pane-" + mode));
  }

  async function loadPublicIntel() {
    const out = $("public-intel-list");
    if (!out) return;
    if (!state.publicIntelCache) {
      const [piRes, mrRes] = await Promise.all([
        fetch("/api/public-sector-intel"),
        fetch("/api/macro-rates"),
      ]);
      if (piRes.ok) state.publicIntelCache = (await piRes.json()).items || [];
      if (mrRes.ok) state.macroRates = (await mrRes.json()).rates || {};
    }
    const r = state.macroRates || {};
    if ($("macro-rates-strip")) {
      const chips = [];
      if (r.DGS10) chips.push(`<span class="pill num">10Y ${r.DGS10.value.toFixed(2)}%</span>`);
      if (r.MORTGAGE30US) chips.push(`<span class="pill accent num">30Y Mtg ${r.MORTGAGE30US.value.toFixed(2)}%</span>`);
      if (r.SBA_504_20Y_EST) chips.push(`<span class="pill bull num">SBA 504 ~${r.SBA_504_20Y_EST.value.toFixed(2)}%</span>`);
      if (r.BANK_PRIME) chips.push(`<span class="pill num">Prime ${r.BANK_PRIME.value.toFixed(2)}%</span>`);
      $("macro-rates-strip").innerHTML = chips.join("");
    }
    const items = (state.publicIntelCache || []).filter(
      (x) => state.pubSectorFilter === "all" || x.re_sector === state.pubSectorFilter
    );
    if (!items.length) {
      out.innerHTML = `<div style="color:var(--text-muted);font-size:12px;">No public benchmarks in this sector yet.</div>`;
      return;
    }
    out.innerHTML = items.map((it) => {
      const tone = it.latest_tone_score;
      const toneCls = tone >= 10 ? "bull" : tone <= -25 ? "bear" : "accent";
      const sigs = it.sector_metrics_json || {};
      const quoteList = [
        ...(sigs.carolinas_sunbelt || []).slice(0, 1),
        ...(sigs.same_store_growth || []).slice(0, 1),
        ...(sigs.supply_or_competition || []).slice(0, 1),
        ...(sigs.cap_rate_or_rent_cov || []).slice(0, 1),
      ].slice(0, 3);
      return `
        <div class="entity-card" style="cursor:default;">
          <div class="ec-row1">
            <span class="ec-title"><b>${esc(it.ticker)}</b> · ${esc(it.company_name)}</span>
            <span class="pill ${toneCls} num">Tone ${tone != null ? (tone >= 0 ? "+" : "") + tone.toFixed(0) : "—"}</span>
          </div>
          <div class="ec-sub num">${it.filings_10k_count} 10-K · ${it.filings_10q_count} 10-Q · ${it.transcripts_count} Transcripts${it.guidance_raised_flag ? " · ↑ Guidance Raised" : ""}</div>
          ${quoteList.map((q) => `<div style="font-size:10.5px;color:var(--text-secondary);margin-top:4px;line-height:1.35;">“${esc(q)}”</div>`).join("")}
        </div>
      `;
    }).join("");
  }

  function switchIntelSub(sub) {
    state.intelSub = sub;
    $("btn-intel-copilot").classList.toggle("active-filter", sub === "copilot");
    if ($("btn-intel-public")) $("btn-intel-public").classList.toggle("active-filter", sub === "public");
    $("btn-intel-codes").classList.toggle("active-filter", sub === "codes");
    $("intel-copilot").style.display = sub === "copilot" ? "flex" : "none";
    if ($("intel-public")) $("intel-public").style.display = sub === "public" ? "flex" : "none";
    $("intel-codes").style.display = sub === "codes" ? "flex" : "none";
    if (sub === "public") loadPublicIntel();
  }

  function toggleRail(force) {
    state.railOpen = force !== undefined ? force : !state.railOpen;
    document.body.classList.toggle("rail-collapsed", !state.railOpen);
    $("btn-toggle-rail").classList.toggle("active", state.railOpen);
    syncMapPadding();
  }

  function closePopovers(exceptId = null) {
    for (const id of ["region-popover", "layers-popover", "lens-popover"]) {
      if (id !== exceptId) $(id).classList.remove("open");
    }
  }

  // Top Omnibox & Region Popover
  $("brand-btn").onclick = (e) => { e.stopPropagation(); closePopovers("region-popover"); $("region-popover").classList.toggle("open"); };
  $("btn-toggle-rail").onclick = () => toggleRail();

  document.querySelectorAll("[data-jump]").forEach((b) => {
    b.onclick = () => {
      const [lon, lat, z, lbl] = b.dataset.jump.split(",");
      $("active-region-lbl").textContent = lbl + " ▾";
      flySmart(Number(lon), Number(lat), Number(z));
      closePopovers();
    };
  });
  $("global-state").onchange = () => { refreshViewportLayers(); if (state.activeLens !== "none") setLens(state.activeLens); };

  // Universal Omnibox Smart Intent Router
  $("omni-input").addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    const raw = $("omni-input").value.trim();
    if (!raw) return;
    const low = raw.toLowerCase();
    if (low.startsWith("code:") || low.startsWith("/code ")) {
      switchMode("intel");
      switchIntelSub("codes");
      runCodeSearch(raw.replace(/^(\/code|code:)\s*/i, ""));
    } else if (raw.includes("?") || /^(what|who|which|show|find|list|how|compare|top|best)\b/i.test(low)) {
      switchMode("intel");
      switchIntelSub("copilot");
      sendCopilot(raw);
    } else if (/car\s*wash|autobell|zips|whistle|take\s*5/i.test(low)) {
      switchMode("explore");
      $("exp-q").value = raw;
      setExploreScope("carwashes");
    } else if (/mcdonald|burger|wendy|chick|wawa|sheetz|starbucks/i.test(low)) {
      switchMode("explore");
      $("exp-q").value = raw;
      setExploreScope("tenants");
    } else {
      switchMode("explore");
      $("exp-q").value = raw;
      setExploreScope("parcels");
    }
  });

  // Mode Bar & Sub-Tabs
  document.querySelectorAll(".mode-btn").forEach((b) => { b.onclick = () => switchMode(b.dataset.mode); });
  $("briefing-bar").onclick = () => $("briefing-bar").classList.toggle("expanded");
  $("btn-engine-menu").onclick = () => $("engine-menu").classList.toggle("open");
  $("btn-tune-box").onclick = () => { $("mandate-editor").classList.toggle("open"); $("engine-menu").classList.remove("open"); };
  $("btn-close-mandate").onclick = () => $("mandate-editor").classList.remove("open");
  $("me-code").onchange = fillMandateEditor;
  $("btn-calibration").onclick = () => { $("engine-menu").classList.remove("open"); openCalibrationModal(); };

  $("btn-run-radar").onclick = async () => {
    $("engine-menu").classList.remove("open");
    $("radar-dot").classList.add("busy");
    showToast("Running $0 Tier-1 NC Radar scan…", "accent");
    try {
      await fetch("/api/ai/radar/run", { method: "POST" });
      showToast("Tier-1 Radar scan complete!", "bull");
      await loadAiOverview();
    } finally { $("radar-dot").classList.remove("busy"); }
  };

  $("btn-run-cycle").onclick = async () => {
    $("engine-menu").classList.remove("open");
    $("radar-dot").classList.add("busy");
    showToast("Running 7-Desk Dual-Graph AI Cycle… (~40s)", "accent");
    try {
      await fetch("/api/ai/cycle/run?max_explorations=3", { method: "POST" });
      showToast("7-Desk AI Cycle complete!", "bull");
      await Promise.all([loadAiOverview(), refreshAiDealsLayer()]);
    } finally { $("radar-dot").classList.remove("busy"); }
  };

  $("btn-save-mandate").onclick = async () => {
    const code = $("me-code").value;
    const m = (state.aiOverview?.mandates || []).find((x) => x.code === code);
    const crit = { ...(m?.criteria || {}) };
    if ($("me-vpd").value) crit.min_vpd = Number($("me-vpd").value);
    if ($("me-maxprice").value) crit.max_price = Number($("me-maxprice").value);
    if ($("me-minacres").value) crit.min_lot_acres = Number($("me-minacres").value);
    if ($("me-maxacres").value) crit.max_lot_acres = Number($("me-maxacres").value);
    const cRaw = $("me-counties").value.trim();
    if (cRaw) crit.county_fips = cRaw.split(",").map((x) => x.trim().padStart(3, "0")).filter(Boolean);
    else delete crit.county_fips;
    await fetch("/api/ai/mandates", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code, name: m?.name || code, enabled: m ? m.enabled : true, criteria: crit }),
    });
    await fetch("/api/ai/radar/run", { method: "POST" });
    $("mandate-editor").classList.remove("open");
    showToast("Buy Box saved & Radar rescanned!", "bull");
    loadAiOverview();
  };

  document.querySelectorAll("#inbox-filter-row .chip").forEach((ch) => {
    ch.onclick = () => { state.inboxFilter = ch.dataset.inbox; renderRadarFeed(); };
  });

  // Explore wiring
  document.querySelectorAll("#explore-scopes .scope-pill").forEach((b) => { b.onclick = () => setExploreScope(b.dataset.scope); });
  $("btn-exp-go").onclick = runExploreSearch;
  $("exp-q").addEventListener("keydown", (e) => { if (e.key === "Enter") runExploreSearch(); });
  $("exp-county").onchange = runExploreSearch;
  $("exp-subfilter").onchange = runExploreSearch;
  $("exp-bbox").onchange = runExploreSearch;
  $("exp-absentee").onchange = runExploreSearch;

  // Intel wiring
  $("btn-intel-copilot").onclick = () => switchIntelSub("copilot");
  if ($("btn-intel-public")) $("btn-intel-public").onclick = () => switchIntelSub("public");
  $("btn-intel-codes").onclick = () => switchIntelSub("codes");
  document.querySelectorAll("#pub-sector-chips .chip").forEach((b) => {
    b.onclick = () => {
      state.pubSectorFilter = b.dataset.psec;
      document.querySelectorAll("#pub-sector-chips .chip").forEach((x) => x.classList.toggle("active-filter", x.dataset.psec === state.pubSectorFilter));
      loadPublicIntel();
    };
  });
  $("btn-copilot-send").onclick = () => sendCopilot();
  $("copilot-input").addEventListener("keydown", (e) => { if (e.key === "Enter") sendCopilot(); });
  $("btn-clear-copilot-scope").onclick = () => { state.copilotScoped = false; syncCopilotScopeUI(); };
  document.querySelectorAll("#copilot-starters .chip").forEach((b) => { b.onclick = () => sendCopilot(b.dataset.prompt); });
  $("btn-code-go").onclick = () => runCodeSearch();
  $("code-q").addEventListener("keydown", (e) => { if (e.key === "Enter") runCodeSearch(); });

  // Bottom Map Dock & Popovers
  $("base-dark").onclick = () => setBasemap("dark");
  if ($("base-streets")) $("base-streets").onclick = () => setBasemap("streets");
  $("base-sat").onclick = () => setBasemap("sat");
  $("btn-layers-pop").onclick = (e) => { e.stopPropagation(); closePopovers("layers-popover"); $("layers-popover").classList.toggle("open"); };
  $("btn-lens-pop").onclick = (e) => { e.stopPropagation(); closePopovers("lens-popover"); $("lens-popover").classList.toggle("open"); };
  $("btn-quick-deals").onclick = () => { $("lyr-ai-deals").checked = !$("lyr-ai-deals").checked; updateActiveLayerBadge(); refreshAiDealsLayer(); };
  $("parcel-color-mode").onchange = (e) => applyParcelColorMode(e.target.value);

  for (const id of ALL_LAYER_IDS) {
    if (!$(id)) continue;
    $(id).onchange = () => {
      if (id === "lyr-corp" && !$(id).checked) state.corpParentFilter = null;
      updateActiveLayerBadge();
      if (id === "lyr-ai-deals") refreshAiDealsLayer();
      else refreshViewportLayers();
    };
  }
  if ($("btn-clear-all-layers")) {
    $("btn-clear-all-layers").onclick = (e) => {
      e.stopPropagation();
      for (const id of ALL_LAYER_IDS) {
        if ($(id)) $(id).checked = false;
      }
      state.corpParentFilter = null;
      state.brandOverlayName = null;
      if (map.getSource("live_brand_exp")) map.getSource("live_brand_exp").setData(emptyFC());
      if (map.getSource("search_results")) map.getSource("search_results").setData(emptyFC());
      updateActiveLayerBadge();
      refreshAiDealsLayer();
      refreshViewportLayers();
      showToast("Cleared all map overlays", "accent");
    };
  }
  function renderListingSummaryBanner() {
    const el = $("listings-summary-bar");
    const s = state.listingsSummaryCache;
    if (!el || !s) return;
    const cur = $("exp-subfilter").value || "all";
    const curQ = state.listingQualityFilter || "all";
    const q = s.quality || {};
    const pills = [
      ["all", `All (${fmtNum(s.total)})`, "#e2e8f0"],
      ["commercial", `Commercial (${fmtNum(s.commercial)})`, "#f59e0b"],
      ["industrial", `Industrial (${fmtNum(s.industrial)})`, "#a855f7"],
      ["residential", `Residential (${fmtNum(s.residential)})`, "#2dd4bf"],
      ["multifamily", `MultiFam (${fmtNum(s.multifamily)})`, "#38bdf8"],
      ["land", `Land (${fmtNum(s.land)})`, "#eab308"],
    ];
    const qPills = [
      ["all", "All Grades", "#94a3b8"],
      ["top_tier", `🏆 Top-Tier A+/A (${fmtNum(q.top_tier)})`, "#34d399"],
      ["solid", `Solid B (${fmtNum(q.solid)})`, "#38bdf8"],
      ["mediocre", `Mediocre C/D (${fmtNum(q.mediocre)})`, "#fb7185"],
      ["passive_infra", `📡/🪧 Passive Infra (${fmtNum(q.passive_infra)})`, "#fbbf24"],
    ];
    el.innerHTML = `
      <div style="margin-bottom:8px;padding:6px 8px;background:rgba(15,23,42,0.55);border:1px solid var(--border-subtle);border-radius:8px;">
        <div class="chip-row" style="margin-bottom:5px;">
          ${pills.map(([k, lbl, col]) => `<button class="chip ${cur === k ? "active-filter" : ""}" data-lsum="${k}" style="border-color:${col}66;color:${cur === k ? "#fff" : col};">${lbl}</button>`).join("")}
        </div>
        <div class="chip-row">
          ${qPills.map(([k, lbl, col]) => `<button class="chip ${curQ === k ? "active-filter" : ""}" data-lq="${k}" style="border-color:${col}66;color:${curQ === k ? "#fff" : col};">${lbl}</button>`).join("")}
        </div>
      </div>
    `;
    el.querySelectorAll("button[data-lsum]").forEach((b) => {
      b.onclick = () => {
        const val = b.dataset.lsum;
        $("exp-subfilter").value = val;
        state.listingClassFilter = val;
        document.querySelectorAll("#listing-class-chips .chip").forEach((x) => x.classList.toggle("active-filter", x.dataset.lcls === val));
        if ($("lyr-listings")) $("lyr-listings").checked = true;
        updateActiveLayerBadge();
        refreshViewportLayers();
        runExploreSearch();
      };
    });
    el.querySelectorAll("button[data-lq]").forEach((b) => {
      b.onclick = () => {
        state.listingQualityFilter = b.dataset.lq;
        if ($("lyr-listings")) $("lyr-listings").checked = true;
        refreshViewportLayers();
        runExploreSearch();
      };
    });
  }

  document.querySelectorAll("#billboard-mode-chips .chip").forEach((b) => {
    b.onclick = () => {
      state.billboardModeFilter = b.dataset.bbm;
      document.querySelectorAll("#billboard-mode-chips .chip").forEach((x) => x.classList.toggle("active-filter", x.dataset.bbm === state.billboardModeFilter));
      if ($("lyr-billboards")) $("lyr-billboards").checked = true;
      updateActiveLayerBadge();
      refreshViewportLayers();
    };
  });
  document.querySelectorAll("#tower-mode-chips .chip").forEach((b) => {
    b.onclick = () => {
      state.towerModeFilter = b.dataset.ctm;
      document.querySelectorAll("#tower-mode-chips .chip").forEach((x) => x.classList.toggle("active-filter", x.dataset.ctm === state.towerModeFilter));
      if ($("lyr-cell-towers")) $("lyr-cell-towers").checked = true;
      updateActiveLayerBadge();
      refreshViewportLayers();
    };
  });

  document.querySelectorAll("#rental-type-chips .chip").forEach((b) => {
    b.onclick = () => {
      state.rentalTypeFilter = b.dataset.rtype;
      document.querySelectorAll("#rental-type-chips .chip").forEach((x) => x.classList.toggle("active-filter", x.dataset.rtype === state.rentalTypeFilter));
      if ($("lyr-rentals")) $("lyr-rentals").checked = true;
      updateActiveLayerBadge();
      refreshViewportLayers();
    };
  });

  document.querySelectorAll("#listing-class-chips .chip").forEach((b) => {
    b.onclick = () => {
      state.listingClassFilter = b.dataset.lcls;
      document.querySelectorAll("#listing-class-chips .chip").forEach((x) => x.classList.toggle("active-filter", x.dataset.lcls === state.listingClassFilter));
      if ($("lyr-listings")) $("lyr-listings").checked = true;
      updateActiveLayerBadge();
      refreshViewportLayers();
    };
  });
  document.querySelectorAll("#listing-type-chips .chip").forEach((b) => {
    b.onclick = () => {
      state.listingTypeFilter = b.dataset.ltyp;
      document.querySelectorAll("#listing-type-chips .chip").forEach((x) => x.classList.toggle("active-filter", x.dataset.ltyp === state.listingTypeFilter));
      if ($("lyr-listings")) $("lyr-listings").checked = true;
      updateActiveLayerBadge();
      refreshViewportLayers();
    };
  });
  document.querySelectorAll("#growth-pillar-chips .chip").forEach((b) => {
    b.onclick = () => {
      state.growthPillarFilter = b.dataset.gpill;
      document.querySelectorAll("#growth-pillar-chips .chip").forEach((x) => x.classList.toggle("active-filter", x.dataset.gpill === state.growthPillarFilter));
      if ($("lyr-growth-pipe")) $("lyr-growth-pipe").checked = true;
      updateActiveLayerBadge();
      refreshViewportLayers();
    };
  });
  document.querySelectorAll("#opp-sig-chips .chip").forEach((b) => {
    b.onclick = () => {
      state.oppSigFilter = b.dataset.osig;
      document.querySelectorAll("#opp-sig-chips .chip").forEach((x) => x.classList.toggle("active-filter", x.dataset.osig === state.oppSigFilter));
      if ($("lyr-opp-sig")) $("lyr-opp-sig").checked = true;
      updateActiveLayerBadge();
      refreshViewportLayers();
    };
  });
  document.querySelectorAll("#lbl-type-chips .chip").forEach((b) => {
    b.onclick = () => {
      state.labelTypeFilter = b.dataset.ltype;
      document.querySelectorAll("#lbl-type-chips .chip").forEach((x) => x.classList.toggle("active-filter", x.dataset.ltype === state.labelTypeFilter));
      if ($("lyr-parcel-labels")) $("lyr-parcel-labels").checked = true;
      updateActiveLayerBadge();
      refreshViewportLayers();
    };
  });
  document.querySelectorAll("#gov-level-chips .chip").forEach((b) => {
    b.onclick = () => {
      state.govLevelFilter = b.dataset.glev;
      document.querySelectorAll("#gov-level-chips .chip").forEach((x) => x.classList.toggle("active-filter", x.dataset.glev === state.govLevelFilter));
      if ($("lyr-gov")) $("lyr-gov").checked = true;
      updateActiveLayerBadge();
      refreshViewportLayers();
    };
  });
  document.querySelectorAll("#corp-cat-chips .chip").forEach((b) => {
    b.onclick = () => {
      state.corpCatFilter = b.dataset.ccat;
      state.corpParentFilter = null;
      document.querySelectorAll("#corp-cat-chips .chip").forEach((x) => x.classList.toggle("active-filter", x.dataset.ccat === state.corpCatFilter));
      if ($("lyr-corp")) $("lyr-corp").checked = true;
      updateActiveLayerBadge();
      refreshViewportLayers();
    };
  });
  document.querySelectorAll("#cw-status-chips .chip").forEach((b) => {
    b.onclick = () => {
      state.cwStatusFilter = b.dataset.cw;
      document.querySelectorAll("#cw-status-chips .chip").forEach((x) => x.classList.toggle("active-filter", x.dataset.cw === state.cwStatusFilter));
      refreshViewportLayers();
    };
  });
  document.querySelectorAll("#cw-format-chips .chip").forEach((b) => {
    b.onclick = () => {
      state.cwFormatFilter = b.dataset.cwfmt;
      document.querySelectorAll("#cw-format-chips .chip").forEach((x) => x.classList.toggle("active-filter", x.dataset.cwfmt === state.cwFormatFilter));
      refreshViewportLayers();
    };
  });
  document.querySelectorAll("#cw-vintage-chips .chip").forEach((b) => {
    b.onclick = () => {
      state.cwVintageFilter = b.dataset.cwvin;
      document.querySelectorAll("#cw-vintage-chips .chip").forEach((x) => x.classList.toggle("active-filter", x.dataset.cwvin === state.cwVintageFilter));
      refreshViewportLayers();
    };
  });
  $("map-tenant-q").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { $("lyr-tenants").checked = true; updateActiveLayerBadge(); refreshViewportLayers(); }
  });

  document.querySelectorAll("#lens-buttons .lens-btn").forEach((b) => { b.onclick = () => setLens(b.dataset.lens); });
  $("lens-opacity").oninput = (e) => {
    state.lensOpacity = Number(e.target.value) / 100;
    if (state.activeLens !== "none") {
      map.setPaintProperty("ov-county-fill", "fill-opacity", state.lensOpacity);
      map.setPaintProperty("ov-tract-fill", "fill-opacity", state.lensOpacity);
    }
  };
  $("lens-zoom-tip").onclick = () => { flySmart(-79.38, 35.52, 7.2); closePopovers(); };

  // Deal Stage Bar Controls
  $("stg-rings").onclick = () => { state.stageToggles.rings = !state.stageToggles.rings; renderDealStage(); };
  $("stg-comps").onclick = () => { state.stageToggles.comps = !state.stageToggles.comps; renderDealStage(); };
  $("stg-rivals").onclick = () => { state.stageToggles.rivals = !state.stageToggles.rivals; renderDealStage(); };
  $("stg-portfolio").onclick = () => {
    state.stageToggles.portfolio = !state.stageToggles.portfolio;
    if (state.stageToggles.portfolio) fitOwnerPortfolio();
    else renderDealStage();
  };
  $("stg-fit").onclick = () => fitTradeArea(3.2);
  $("stg-clear").onclick = clearDealStage;

  // Click outside popovers / modal closes them cleanly
  document.addEventListener("click", (e) => {
    if (!e.target.closest("#region-popover, #brand-btn, #layers-popover, #btn-layers-pop, #lens-popover, #btn-lens-pop")) {
      closePopovers();
    }
  });
  $("modal-backdrop").onclick = (e) => { if (e.target.id === "modal-backdrop") $("modal-backdrop").classList.remove("open"); };

  // Global Keyboard Shortcuts (⌘K, ⌘\, J/K, A/W/P, S, Esc)
  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      $("omni-input").focus();
      $("omni-input").select();
      return;
    }
    if ((e.metaKey || e.ctrlKey) && e.key === "\\") {
      e.preventDefault();
      toggleRail();
      return;
    }
    if (e.key === "Escape") {
      if ($("modal-backdrop").classList.contains("open")) $("modal-backdrop").classList.remove("open");
      else if (document.querySelector(".dock-popover.open, #region-popover.open")) closePopovers();
      else if (state.workbenchOpen) closeWorkbench();
      return;
    }
    if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) return;

    const k = e.key.toLowerCase();
    if (k === "s") {
      setBasemap(state.basemap === "dark" ? "sat" : "dark");
    } else if (state.mode === "radar" && (k === "j" || k === "k")) {
      const list = visibleDeals();
      if (!list.length) return;
      state.selectedDealIdx = k === "j" ? Math.min(list.length - 1, state.selectedDealIdx + 1) : Math.max(0, state.selectedDealIdx - 1);
      openParcelWorkbench(list[state.selectedDealIdx].canonical_id);
      renderRadarFeed();
    } else if (state.mode === "radar" && state.selectedDealIdx >= 0 && ["a", "w", "p"].includes(k)) {
      const list = visibleDeals();
      const deal = list[state.selectedDealIdx];
      if (!deal) return;
      if (k === "a") decideDeal(deal.id, "approved", null);
      else if (k === "w") decideDeal(deal.id, "watching", null);
      else if (k === "p") $(`pass-drawer-${deal.id}`)?.classList.add("open");
    }
  });
  window.openParcelWorkbench = openParcelWorkbench;
  window.openBrandDeepDive = openBrandDeepDive;
  window.setMode = setMode;
  window.setExploreScope = setExploreScope;
})();
