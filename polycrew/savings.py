"""Estimate how much of the lead agent's quota a delegation actually saved.

Delegation never lowers TOTAL tokens (the peer reads the same material plus ~18k of its own system
prompt); it only moves load off Claude's quota. So the number that matters is Claude-side:

  avoided     = material the peer pulled into its context this turn (context growth minus the
                prompt and the reply) - what Claude would otherwise have read itself
  claude_cost = Claude writing the prompt (output tokens, weighted x5 like their price) + reading
                the reply + a fixed per-call overhead
  net         = avoided - claude_cost, then adjusted by how the result held up:
                ok -> as is, fixed -> half of `avoided` assumed re-read to verify/fix, redo or error -> -claude_cost

Token counts from text are estimates (UTF-8 bytes / 3.5: ~4 chars/token for English, ~1 for Korean).
Everything here is an estimate; the scorecard labels it as such.
"""

from __future__ import annotations

from typing import Any

OUTPUT_WEIGHT = 5
CALL_OVERHEAD = 400
FIXED_REREAD = 0.5
# Conservative first-turn context baselines (system prompt + tools). They only move DOWN, to the
# smallest first-turn context ever observed, so early savings are under- rather than over-stated.
DEFAULT_BASELINE = {"gemini": 20000, "agy-claude": 20000, "opencode": 18500, "claude": 14000}


def est_tokens(text: str) -> int:
    return int(len((text or "").encode("utf-8")) / 3.5) if text else 0


def cost(written: str, delivered: str) -> int:
    """Claude-side cost: only what Claude wrote (polycrew's own header/notes are free) plus what it read back."""
    return est_tokens(written) * OUTPUT_WEIGHT + est_tokens(delivered) + CALL_OVERHEAD


def estimate(sent: str, delivered: str, ctx_start: int, ctx_end: int, written: str | None = None) -> dict[str, int]:
    """`sent` is the full text the peer received (subtracted from its context growth); `written` is Claude's part."""
    p, r = est_tokens(sent), est_tokens(delivered)
    avoided = max(0, int(ctx_end) - int(ctx_start) - p - r) if ctx_end else 0
    c = cost(sent if written is None else written, delivered)
    return {"avoided": avoided, "claude_cost": c, "net": avoided - c}


def effective_net(avoided: int, cost: int, outcome: str | None, status: str = "done") -> int:
    if status == "error" or outcome == "redo":
        return -cost
    if outcome == "fixed":
        return int(avoided * (1 - FIXED_REREAD)) - cost
    return avoided - cost


def baseline(store: Any, peer: str) -> int:
    v = store.kv_get(f"ctx_baseline_{peer}")
    return int(v) if v else DEFAULT_BASELINE.get(peer, 20000)


def learn_baseline(store: Any, peer: str, first_turn_ctx_minus_io: int) -> None:
    if first_turn_ctx_minus_io > 1000 and first_turn_ctx_minus_io < baseline(store, peer):
        store.kv_set(f"ctx_baseline_{peer}", first_turn_ctx_minus_io)
