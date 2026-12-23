"""Unit tests for pzil's Autonomous Dual-Graph Property Intelligence Engine."""

from __future__ import annotations

from pzil.ai.coldgraph import GraphEdge, GraphNode, compute_hot_nodes, find_foldable_cold_blocks
from pzil.ai.llm_router import parse_json_object
from pzil.ai.provenance import verify_fact_provenance, wrap_untrusted_data


def test_coldgraph_keeps_active_deals_hot_and_folds_cold_branches() -> None:
    nodes = [
        GraphNode(1, "begin", "open"),
        GraphNode(2, "mandate", "open"),
        GraphNode(3, "intent", "done", cold_since_round=1),
        GraphNode(4, "fact", "confirmed", cold_since_round=1),
        GraphNode(5, "intent", "open"),  # live intent -> must stay HOT with ancestors
    ]
    edges = [
        GraphEdge(1, "spawns", 2),
        GraphEdge(2, "spawns", 3),
        GraphEdge(3, "yields", 4),
        GraphEdge(2, "spawns", 5),
    ]
    hot = compute_hot_nodes(nodes, edges)
    assert {1, 2, 5}.issubset(hot)
    assert 3 not in hot and 4 not in hot

    blocks = find_foldable_cold_blocks(nodes, edges, current_round=6, debounce_rounds=4)
    assert blocks == [[3, 4]]


def test_provenance_verifies_grounded_quotes_and_rejects_hallucinations() -> None:
    snap = {
        "parcel": {"situs_address": "136 NEW LEICESTER HWY", "assessed_total": 364800, "zoning_code": "HB"},
        "enrichment": {"traffic": {"direct_vpd": 28500}},
        "carwash_trade_area": {"active_within_3mi": 2, "planned_within_3mi": 0},
    }
    ok = verify_fact_provenance(
        [
            "direct_vpd: 28500",
            "assessed_total: $364,800",
            "active_within_3mi: 2",
        ],
        snap,
    )
    assert ok.verified is True
    assert ok.matched_quotes == 3

    bad = verify_fact_provenance(
        [
            "direct_vpd: 99999",
            "asking_price: $4,250,000",
        ],
        snap,
    )
    assert bad.verified is False
    assert bad.matched_quotes == 0


def test_nonce_framing_and_json_parser() -> None:
    wrapped, tok = wrap_untrusted_data("test_snap", '{"vpd": 25000}')
    assert f"<<<UNTRUSTED_DATA:test_snap:{tok}>>>" in wrapped
    assert parse_json_object('```json\n{"stance": 2, "confidence": 0.88}\n```') == {"stance": 2, "confidence": 0.88}
