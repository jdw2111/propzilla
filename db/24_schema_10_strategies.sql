-- =============================================================================
-- pzil — Schema 24: 10-Strategy NC Playbook (Fix & Flip, Large Building CRE,
--                   Multifamily Value-Add, Distressed Special Situations)
--                   + Industrial/Retail REIT & Homebuilder Public Sectors
-- =============================================================================

-- 1. Expand public_sector_intel allowed sectors for Industrial/Retail CRE REITs & Homebuilders
ALTER TABLE enrichment.public_sector_intel DROP CONSTRAINT IF EXISTS public_sector_intel_re_sector_check;
ALTER TABLE enrichment.public_sector_intel ADD CONSTRAINT public_sector_intel_re_sector_check CHECK (
    re_sector IN (
        'car_wash_operator',
        'car_wash_net_lease_reit',
        'self_storage_reit',
        'sfr_landlord_reit',
        'multifamily_reit',
        'industrial_cre_reit',
        'retail_nnn_reit',
        'homebuilder'
    )
);

-- 2. Widen ai.market_events event_type check for Strategies 7-10
ALTER TABLE ai.market_events DROP CONSTRAINT IF EXISTS market_events_event_type_check;
ALTER TABLE ai.market_events ADD CONSTRAINT market_events_event_type_check CHECK (
    event_type IN (
        'dark_carwash_high_vpd', 'planned_carwash_permit', 'active_carwash_listed',
        'active_carwash_long_hold', 'carwash_pad_listed', 'qsr_nnn_opportunity',
        'new_listing_below_avm', 'listing_price_drop', 'nearby_rezoning_catalyst',
        'ownership_distress_signal', 'manual_deep_dive',
        'dark_self_serve_target', 'self_storage_independent_target',
        'section8_high_yield_listing', 'tax_credit_stacked_listing',
        'path_of_growth_stip_land',
        'fix_and_flip_spread', 'large_building_cre_rental',
        'multifamily_value_add_target', 'distressed_special_situation'
    )
);

-- 3. Seed Strategies 7-10 into ai.mandates (bringing pzil to a full 10-Strategy Playbook!)
INSERT INTO ai.mandates (code, name, description, enabled, min_consensus_score, min_desks_reporting, require_bear_critic, criteria)
VALUES
    (
        'fix_and_flip',
        'Residential Fix & Flip / Teardown (70%-Rule MAO)',
        'Below-AVM, pre-1985, stale/price-cut, or code-violation NC homes with >=$45k projected net flip profit & 70%-rule MAO spread',
        true,
        0.32, 5, true,
        '{"min_avm_discount_pct": 18, "rehab_psf_cosmetic": 45, "rehab_psf_heavy": 75, "carry_sell_pct": 11, "min_net_profit_usd": 40000, "public_benchmarks": ["DHI","LEN","PHM","INVH"]}'::jsonb
    ),
    (
        'large_building_cre_rental',
        'Large Building CRE / Industrial / Flex Rentals (>=10k sf)',
        'Large NC industrial, warehouse, flex, retail & commercial buildings (>=10k sf active or >=15k sf long-hold off-market) underwritten on $/sf vs replacement cost, NNN cap rate & live SBA 504 DSCR',
        true,
        0.34, 5, true,
        '{"min_building_sqft": 10000, "replacement_cost_psf": 155, "min_est_cap_rate_pct": 7.0, "public_benchmarks": ["PLD","EGP","STAG","FR","O","KIM"]}'::jsonb
    ),
    (
        'multifamily_value_add',
        'Multifamily Value-Add (5-100 Units & BTR)',
        'NC multifamily listings & aging 1960-1999 apartments with below-market rents vs ZIP ZORI/SAFMR in high-growth counties',
        true,
        0.34, 5, true,
        '{"min_gross_yield_pct": 9.0, "public_benchmarks": ["MAA","CPT","AMH","INVH"]}'::jsonb
    ),
    (
        'distressed_off_market',
        'Distressed Special Situations (Tax Foreclosure / Violations / SBA)',
        'Off-market NC parcels combining active tax foreclosures, code violations/demolition orders, SBA charge-offs & succession-age owners',
        true,
        0.30, 5, true,
        '{"require_distress_stack": true, "min_motivation_score": 55, "public_benchmarks": ["O","NNN","EPRT"]}'::jsonb
    )
ON CONFLICT (code) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    criteria = EXCLUDED.criteria,
    updated_at = now();
