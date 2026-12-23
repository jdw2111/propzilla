## Summary
- What does this PR add or fix? (e.g., New State Pack `states/fl/`, new YAML buy-box strategy, connector, or bug fix)

## AI Assistance Disclosure
- [ ] Human-authored / AI-assisted (describe tools used & confirm human review of every line)

## Checklist
- [ ] `pytest -q` passes locally with zero failures
- [ ] Respects composite state-partitioned keys `(state_fips, county_fips, parcel_id)`
- [ ] Zero voter-registration PII, personal residential phone/DOB, or CAPTCHA-bypassing scrapers added
- [ ] Core free features degrade gracefully when optional paid API keys are unset
