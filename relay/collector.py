"""Zero-token model registry: what exists, what is free, what effort levels exist, public scores.

Runs at most once per 20h (daemon background) or on demand. Differences against the previous run
are stored as `changes`; Claude only spends tokens on them when the user next works with it.
Public scores come from the Artificial Analysis API when ~/.agent-relay/secrets/aa.key exists (free key).
"""

from __future__ import annotations

import json
import time
import urllib.request
from typing import Any

from . import acp, opencode
from .store import Store
from .util import data_dir

AA_URL = "https://artificialanalysis.ai/api/v2/data/llms/models"
SCORE_DELTA = 2.0  # index points that count as a meaningful move


def _aa_scores() -> dict[str, dict[str, Any]]:
    key_file = data_dir() / "secrets" / "aa.key"
    if not key_file.exists():
        key_file = data_dir() / "aa-api-key"  # pre-0.2 location
    if not key_file.exists():
        return {}
    key = key_file.read_text(encoding="utf-8").strip()
    req = urllib.request.Request(AA_URL, headers={"x-api-key": key, "User-Agent": "agent-relay"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for m in data.get("data") or []:
        name = str(m.get("name") or m.get("slug") or "")
        ev = m.get("evaluations") or {}
        idx = ev.get("artificial_analysis_intelligence_index")
        coding = ev.get("artificial_analysis_coding_index")
        if name and (idx is not None or coding is not None):
            out[name] = {"intelligence": idx, "coding": coding,
                         "creator": (m.get("model_creator") or {}).get("name")}
    return out


def _diff_lists(store: Store, kind: str, old: list[str] | None, new: list[str]) -> None:
    if old is None:
        return
    added, removed = sorted(set(new) - set(old)), sorted(set(old) - set(new))
    if added:
        store.add_change(kind, "added: " + ", ".join(added))
    if removed:
        store.add_change(kind, "removed: " + ", ".join(removed))


def _agy_models(store: Store, force: bool) -> list[str]:
    from .policy import load_policy
    days = float(load_policy()["antigravity"]["models_max_age_days"])
    if store.kv_get("agy_suspended") or (not force and store.kv_get("agy_models", max_age=days * 86400)):
        return []
    try:
        return acp.list_models()
    except acp.AgySuspended as exc:
        store.kv_set("agy_suspended", {"at": time.time(), "message": str(exc)})
        return []


def collect(store: Store, force: bool = False) -> dict[str, Any]:
    last = store.kv_get("collected_at")
    if not force and last and time.time() - float(last) < 20 * 3600:
        return {"skipped": True, "last": last}
    summary: dict[str, Any] = {}

    agy_models = _agy_models(store, force)
    if agy_models:
        _diff_lists(store, "agy_models", store.kv_get("agy_models"), agy_models)
        store.kv_set("agy_models", agy_models)
        summary["agy_models"] = len(agy_models)

    oc = opencode.list_models()
    if oc:
        free = {k: v for k, v in oc.items() if v.get("free")}
        old = store.kv_get("opencode_models")
        _diff_lists(store, "opencode_free", sorted(k for k, v in (old or {}).items() if v.get("free")) if old else None,
                    sorted(free))
        if old:
            for k, v in free.items():
                ov = (old.get(k) or {}).get("variants")
                if ov is not None and ov != v.get("variants"):
                    store.add_change("opencode_variants", f"{k}: {ov} -> {v.get('variants')}")
        store.kv_set("opencode_models", oc)
        summary["opencode_free"] = len(free)

    scores = _aa_scores()
    if scores:
        old = store.kv_get("scores") or {}
        for name, s in scores.items():
            o = old.get(name)
            if o is None and old:
                store.add_change("scores", f"new scored model: {name} intelligence={s.get('intelligence')} coding={s.get('coding')}")
            elif o:
                for metric in ("intelligence", "coding"):
                    a, b = o.get(metric), s.get(metric)
                    if a is not None and b is not None and abs(float(b) - float(a)) >= SCORE_DELTA:
                        store.add_change("scores", f"{name} {metric}: {a} -> {b}")
        store.kv_set("scores", scores)
        summary["scores"] = len(scores)

    store.kv_set("collected_at", time.time())
    summary["pending_changes"] = len(store.pending_changes())
    return summary
