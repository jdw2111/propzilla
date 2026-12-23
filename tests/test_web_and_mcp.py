"""Tests for MCP stdio JSON-RPC protocol, auth cookie signing, and FastAPI health/K1 routes."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from pzil.mcp.server import PzilMcpServer
from pzil.web.app import app, get_settings
from pzil.web.auth import sign_token, verify_token


class _StubDB:
    """Minimal stub DB for offline MCP protocol unit tests."""

    def connection(self) -> Any:
        raise RuntimeError("DB not connected in offline test")


def test_auth_hmac_token_roundtrip_and_tamper_rejection() -> None:
    secret = "test-secret-key-0123456789"
    tok = sign_token({"email": "alice@example.com"}, secret, ttl_sec=60)
    assert verify_token(tok, secret)["email"] == "alice@example.com"  # type: ignore[index]
    assert verify_token(tok + "x", secret) is None
    assert verify_token(tok, "wrong-secret") is None


def test_mcp_stdio_initialize_list_and_k1_call() -> None:
    srv = PzilMcpServer(_StubDB())  # type: ignore[arg-type]

    init = srv.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init is not None
    assert init["result"]["serverInfo"]["name"] == "pzil-nc-readonly"

    listed = srv.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert listed is not None
    names = {t["name"] for t in listed["result"]["tools"]}
    assert {"search_parcels", "get_parcel_dossier", "find_comps", "evaluate_rule_atlas", "screen_k1_teardown", "resolve_owner_portfolio", "get_data_freshness"} <= names

    called = srv.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "screen_k1_teardown",
                "arguments": {
                    "lot_sqft": 10000,
                    "asking_or_basis_usd": 300000,
                    "est_arv_usd": 1550000,
                    "target_new_sqft": 3200,
                },
            },
        }
    )
    assert called is not None
    assert "pursue_diligence" in called["result"]["content"][0]["text"]


def test_fastapi_health_and_k1_endpoint() -> None:
    from pzil.config import Settings

    app.dependency_overrides[get_settings] = lambda: Settings(PZIL_DEV_NO_AUTH=True)
    try:
        client = TestClient(app)
        assert client.get("/api/health").json() == {"status": "ok", "service": "pzil"}
        resp = client.post(
            "/api/k1/screen",
            json={
                "lot_sqft": 10000,
                "asking_or_basis_usd": 300000,
                "est_arv_usd": 1550000,
                "target_new_sqft": 3200,
            },
        )
        assert resp.status_code == 200
        assert resp.json()["verdict"] == "pursue_diligence"
    finally:
        app.dependency_overrides.clear()


def test_fastapi_bearer_token_and_unauthorized_gate() -> None:
    from pzil.config import Settings

    app.dependency_overrides[get_settings] = lambda: Settings(
        PZIL_DEV_NO_AUTH=False,
        PZIL_SESSION_SECRET="s3cr3t",
        PZIL_WEB_TOKEN="tok-123",
    )
    try:
        client = TestClient(app)
        assert client.post("/api/k1/screen", json={}).status_code == 401
        ok = client.post(
            "/api/k1/screen",
            headers={"Authorization": "Bearer tok-123"},
            json={"lot_sqft": 10000, "asking_or_basis_usd": 300000, "est_arv_usd": 1550000, "target_new_sqft": 3200},
        )
        assert ok.status_code == 200
    finally:
        app.dependency_overrides.clear()
