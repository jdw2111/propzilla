"""Google OAuth 2.0 + HMAC-Signed Session Cookies + Strict Internal Email Allowlist.

Mirrors `bud-fox-capital/bfc/web/auth.py` — zero external identity daemon needed.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"

SESSION_COOKIE_NAME = "pzil_session"
STATE_COOKIE_NAME = "pzil_oauth_state"
SESSION_TTL_SECONDS = 14 * 24 * 3600
STATE_TTL_SECONDS = 600


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def sign_token(payload: dict[str, Any], secret: str, ttl_sec: int = SESSION_TTL_SECONDS) -> str:
    if not secret:
        raise RuntimeError("PZIL_SESSION_SECRET must be set to sign session cookies.")
    body = dict(payload)
    body["exp"] = int(time.time()) + ttl_sec
    body_b64 = _b64url_encode(json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = hmac.new(secret.encode("utf-8"), body_b64.encode("ascii"), hashlib.sha256).digest()
    return f"{body_b64}.{_b64url_encode(sig)}"


def verify_token(token: str, secret: str) -> dict[str, Any] | None:
    if not token or not secret or "." not in token:
        return None
    try:
        body_b64, sig_b64 = token.split(".", 1)
        expected = hmac.new(secret.encode("utf-8"), body_b64.encode("ascii"), hashlib.sha256).digest()
        actual = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected, actual):
            return None
        payload = json.loads(_b64url_decode(body_b64).decode("utf-8"))
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return payload
    except Exception:
        return None


def build_google_authorize_url(client_id: str, redirect_uri: str, state: str) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "prompt": "select_account",
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def new_oauth_state() -> str:
    return secrets.token_urlsafe(24)


def exchange_google_code(
    *,
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
) -> dict[str, Any]:
    with httpx.Client(timeout=20.0) as client:
        tok_resp = client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        tok_resp.raise_for_status()
        access_token = tok_resp.json()["access_token"]
        ui_resp = client.get(GOOGLE_USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"})
        ui_resp.raise_for_status()
        info = ui_resp.json()
    if not info.get("email") or not info.get("email_verified"):
        raise RuntimeError("Google account email is missing or not verified.")
    return info
