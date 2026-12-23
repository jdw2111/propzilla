"""Telegram Deal Approval & Alert Bridge for pzil (clean-room ARTEX/BFC chatbridge).

Sends concise NC property deal cards & competitive car wash threat alerts to the
operator's Telegram chat with deep links to `<PZIL_PUBLIC_BASE_URL>/?parcel=<canonical_id>`
and inline Approve / Watch / Pass buttons.

Safety: uses dedicated `PZIL_TELEGRAM_BOT_TOKEN` & `PZIL_TELEGRAM_CHAT_ID` so it
NEVER conflicts with Bud Fox Capital's Telegram bot polling loop.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from pzil.ai.engine import record_deal_decision
from pzil.config import Settings
from pzil.db import Database

log = logging.getLogger("pzil.ai.telegram")


class PzilTelegramBridge:
    def __init__(self, settings: Settings, db: Database) -> None:
        if not settings.telegram_bot_token:
            raise ValueError("PZIL_TELEGRAM_BOT_TOKEN is not configured in .env")
        self._base = f"https://api.telegram.org/bot{settings.telegram_bot_token}"
        self._chat_id = settings.telegram_chat_id.strip()
        self._public_url = settings.public_base_url.rstrip("/")
        self._db = db
        self._offset = 0

    def _post(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(f"{self._base}/{method}", json=payload)
            resp.raise_for_status()
            return resp.json()

    def push_pending_deals(self) -> int:
        """Pushes any unsent pending `ai.deal_approvals` cards to the configured Telegram chat."""
        if not self._chat_id:
            return 0
        sent = 0
        with self._db.connection() as conn:
            rows = conn.execute(
                """
                SELECT
                    a.id, a.canonical_id::text AS canonical_id, a.action_type, a.headline,
                    a.consensus_score::float8 AS score, a.desks_aligned, a.offer_guidance,
                    a.bear_summary, p.situs_address, p.situs_city, pi.direct_vpd
                FROM ai.deal_approvals AS a
                LEFT JOIN core.parcels AS p ON p.canonical_id = a.canonical_id
                LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = a.canonical_id
                WHERE a.decision = 'pending'
                  AND a.telegram_sent_at IS NULL
                  AND a.expires_at > now()
                ORDER BY a.consensus_score DESC, a.id ASC
                LIMIT 10
                """
            ).fetchall()

        for r in rows:
            aid = int(r["id"])
            deep_link = f"{self._public_url}/?parcel={r['canonical_id']}"
            text = (
                f"pzil NC AI Deal #{aid} [{r['action_type']}]\n"
                f"{r['headline']}\n"
                f"Location: {r['situs_address'] or 'Parcel'}, {r['situs_city'] or 'NC'}"
                + (f" ({int(r['direct_vpd']):,} VPD)" if r.get("direct_vpd") else "")
                + f"\nConsensus: {r['desks_aligned']} (score {r['score']:+.2f})\n"
                + (f"Offer/Basis: {r['offer_guidance']}\n" if r.get("offer_guidance") else "")
                + (f"Bear Risk: {str(r['bear_summary'])[:180]}\n" if r.get("bear_summary") else "")
                + f"Map & Dossier: {deep_link}"
            )
            self._post(
                "sendMessage",
                {
                    "chat_id": self._chat_id,
                    "text": text,
                    "disable_web_page_preview": True,
                    "reply_markup": {
                        "inline_keyboard": [
                            [
                                {"text": "Approve", "callback_data": f"pzil_approve:{aid}"},
                                {"text": "Watch", "callback_data": f"pzil_watch:{aid}"},
                                {"text": "Pass", "callback_data": f"pzil_pass:{aid}"},
                            ]
                        ]
                    },
                },
            )
            with self._db.connection() as conn:
                conn.execute("UPDATE ai.deal_approvals SET telegram_sent_at = now() WHERE id = %s", (aid,))
                conn.commit()
            sent += 1
        return sent

    def send_briefing(self, summary_md: str) -> bool:
        if not self._chat_id:
            return False
        self._post(
            "sendMessage",
            {"chat_id": self._chat_id, "text": summary_md[:3900], "disable_web_page_preview": True},
        )
        return True

    def poll_once(self) -> int:
        """Handles incoming Approve/Watch/Pass button clicks and /briefing, /deals commands."""
        res = self._post("getUpdates", {"offset": self._offset, "timeout": 15, "allowed_updates": ["message", "callback_query"]})
        updates = res.get("result") or []
        for upd in updates:
            self._offset = max(self._offset, int(upd["update_id"]) + 1)
            if "callback_query" in upd:
                self._handle_callback(upd["callback_query"])
            elif "message" in upd:
                self._handle_message(upd["message"])
        return len(updates)

    def _handle_callback(self, cb: dict[str, Any]) -> None:
        cb_id = cb["id"]
        data = str(cb.get("data") or "")
        msg = cb.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id", ""))
        if self._chat_id and chat_id != self._chat_id:
            self._post("answerCallbackQuery", {"callback_query_id": cb_id, "text": "Unauthorized chat."})
            return
        if ":" not in data:
            return
        action, raw_id = data.split(":", 1)
        if not raw_id.isdigit():
            return
        mapping = {"pzil_approve": "approved", "pzil_watch": "watching", "pzil_pass": "passed"}
        dec = mapping.get(action)
        if not dec:
            return
        aid = int(raw_id)
        out = record_deal_decision(
            self._db,
            aid,
            decision=dec,
            reason=f"Decided via Telegram ({dec})",
            decided_via=f"telegram:{chat_id}",
        )
        txt = f"Deal #{aid} -> {dec.upper()}" if out else f"Deal #{aid} not found."
        self._post("answerCallbackQuery", {"callback_query_id": cb_id, "text": txt})
        if msg.get("message_id"):
            self._post("editMessageReplyMarkup", {"chat_id": chat_id, "message_id": msg["message_id"], "reply_markup": {"inline_keyboard": []}})
            self._post("sendMessage", {"chat_id": chat_id, "text": txt})

    def _handle_message(self, msg: dict[str, Any]) -> None:
        chat_id = str((msg.get("chat") or {}).get("id", ""))
        text = str(msg.get("text") or "").strip()
        if text.startswith("/whoami"):
            self._post("sendMessage", {"chat_id": chat_id, "text": f"Your Telegram chat_id: {chat_id}"})
            return
        if self._chat_id and chat_id != self._chat_id:
            return
        if text.startswith("/deals"):
            with self._db.connection() as conn:
                rows = conn.execute(
                    "SELECT id, action_type, headline, consensus_score::float8 AS score, desks_aligned FROM ai.deal_approvals WHERE decision = 'pending' ORDER BY consensus_score DESC LIMIT 8"
                ).fetchall()
            reply = (
                "\n".join(f"#{r['id']} [{r['action_type']}] {r['headline']} ({r['desks_aligned']}, {r['score']:+.2f})" for r in rows)
                if rows
                else "No pending NC deals in the inbox right now."
            )
            self._post("sendMessage", {"chat_id": chat_id, "text": reply[:3900]})

    def run_forever(self, poll_sec: int = 10) -> None:
        log.info("Starting pzil Telegram bridge...")
        while True:
            try:
                self.push_pending_deals()
                self.poll_once()
            except KeyboardInterrupt:
                break
            except Exception:
                log.exception("Telegram bridge tick failed")
                time.sleep(poll_sec)
