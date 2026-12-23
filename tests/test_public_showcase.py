"""Tests for public read-only showcase mode and voter/FEC PII redaction."""

from __future__ import annotations

from fastapi.testclient import TestClient

from pzil.config import Settings
from pzil.web.app import _sanitize_public_owner_network, _sanitize_public_pilot_metrics, app, get_settings


def test_public_showcase_serves_ui_and_blocks_admin_mutations() -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(
        PZIL_PUBLIC_SHOWCASE=True,
        PZIL_DEV_NO_AUTH=False,
        PZIL_SESSION_SECRET="test-secret-key-32-chars-minimum",
    )
    try:
        client = TestClient(app)
        r_idx = client.get("/")
        assert r_idx.status_code == 200
        assert "pzil" in r_idx.text

        r_sess = client.get("/api/session")
        assert r_sess.status_code == 200
        body = r_sess.json()
        assert body["public_showcase"] is True
        assert body["authenticated"] is False
        assert body["read_only"] is True

        # Mutating / LLM endpoints must still return 401 in public showcase mode
        assert client.post("/api/ai/copilot", json={"question": "test"}).status_code == 401
        assert client.post("/api/ai/radar/run").status_code == 401
        assert client.post("/api/identity/override", json={"action": "confirm"}).status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_sanitize_public_owner_network_strips_voter_and_fec_pii() -> None:
    raw = {
        "found": True,
        "summary": {
            "owner_name": "SAMPLE HOLDINGS LLC",
            "estimated_principal_age": 72,
            "has_inactive_voter_flag": True,
            "fec_donor_matched": True,
            "principal_occupation": "PHYSICIAN",
            "portfolio_parcels": 4,
        },
        "cluster": {
            "cluster_label": "SAMPLE HOLDINGS LLC",
            "parcel_count": 4,
            "estimated_principal_age": 72,
            "has_inactive_voter_flag": True,
            "top_principal_occupation": "PHYSICIAN",
            "top_principal_employer": "ACME HEALTH",
            "principal_giving_usd": 5000.0,
            "motivation_drivers": ["Active listing price cut", "Principal age 65+ succession", "FEC donor"],
        },
        "principals": [
            {
                "name": "JANE DOE",
                "role": "Manager",
                "birth_year": 1954,
                "voter_status": "ACTIVE",
                "occupation": "PHYSICIAN",
                "employer": "ACME HEALTH",
            },
        ],
        "edges": [
            {"edge_type": "sos_officer", "source_id": "nc_sos"},
            {"edge_type": "voter_match", "source_id": "nc_voter_raw"},
            {"edge_type": "fec_donor", "source_id": "fec_donors"},
        ],
        "weak_clues": [
            {"clue_type": "shared_mail_addr", "source_id": "nc_parcels"},
            {"clue_type": "voter_name_match", "source_id": "nc_voter_raw"},
        ],
    }
    clean = _sanitize_public_owner_network(raw)
    assert clean["public_showcase_redacted"] is True
    for key in ("estimated_principal_age", "has_inactive_voter_flag", "fec_donor_matched", "principal_occupation"):
        assert key not in clean["summary"]
    for key in ("estimated_principal_age", "has_inactive_voter_flag", "top_principal_occupation", "top_principal_employer", "principal_giving_usd"):
        assert key not in clean["cluster"]
    assert clean["cluster"]["motivation_drivers"] == ["Active listing price cut"]
    assert clean["summary"]["portfolio_parcels"] == 4
    for key in ("birth_year", "voter_status", "occupation", "employer"):
        assert key not in clean["principals"][0]
    assert len(clean["edges"]) == 1
    assert clean["edges"][0]["source_id"] == "nc_sos"
    assert len(clean["weak_clues"]) == 1
    assert clean["weak_clues"][0]["source_id"] == "nc_parcels"


def test_sanitize_public_pilot_metrics_strips_age_and_fec() -> None:
    raw = {
        "state_fips": "37",
        "summary": {
            "total_carwashes": 1714,
            "principal_age_known": 342,
            "succession_age_65plus": 170,
            "principal_occupation_known": 19,
            "fec_donor_matched": 12,
        },
    }
    clean = _sanitize_public_pilot_metrics(raw)
    assert clean["public_showcase_redacted"] is True
    assert clean["summary"]["total_carwashes"] == 1714
    for k in ("principal_age_known", "succession_age_65plus", "principal_occupation_known", "fec_donor_matched"):
        assert k not in clean["summary"]
