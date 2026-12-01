"""User settings: one documented schema over ~/.agent-relay/policy.json.

Every tunable value has a dotted key, a type, bounds and a plain description, so a person (dashboard,
CLI) or an AI (MCP tool `relay_config`) can read what a setting does and change it safely. Unknown keys
and out-of-range values are rejected with a message that says what would be accepted.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from .policy import DEFAULT_POLICY, load_policy
from .util import policy_path, read_json, write_json


def _s(key: str, typ: str, desc: str, desc_ko: str, *, lo: float | None = None, hi: float | None = None,
       enum: list[str] | None = None, unit: str | None = None, empty_ok: bool = False, human: bool = False,
       pattern: str | None = None) -> dict[str, Any]:
    group = key.split(".")[0]
    # What is shared with which agent, and the guard's own rules, are the user's call: an agent asking through
    # relay_config is refused, so a prompt-injected session cannot widen sharing or loosen the guard.
    return {"key": key, "group": group, "type": typ, "min": lo, "max": hi, "enum": enum, "unit": unit,
            "desc": desc, "desc_ko": desc_ko, "human_only": human or group in ("sharing", "security", "peers"),
            "empty_ok": empty_ok, "pattern": pattern}


# Model ids end up on a command line (claude --model) or in peer requests: letters, digits and . _ : / @ [ ] # -
MODEL_ID = r"[A-Za-z0-9][A-Za-z0-9._:/@\[\]#-]*"


MODEL = "Model id as listed by `agy models` (see relay_registry). "
SCHEMA: list[dict[str, Any]] = [
    # -- which peers exist at all
    _s("peers.enabled", "list", "Peers relay_ask may use. Remove one to refuse all delegation to it. A peer that is "
       "the calling agent itself (claude for Claude Code, gemini for Antigravity) is never offered to it.",
       "위임을 허용할 피어 목록. 빼면 그 피어로는 위임하지 않습니다. 지휘하는 에이전트 자신(Claude Code에는 claude, "
       "Antigravity에는 gemini)은 목록에 있어도 쓰지 않습니다.", enum=["gemini", "agy-claude", "opencode", "claude"]),
    _s("models.on_change", "enum",
       "What happens when new or changed models are detected. auto = the lead Claude reviews them at the next session "
       "start, re-routes levels to better models via relay_config and reports one line; ask = it only mentions the change "
       "and waits for you; off = silent.",
       "새 모델·변경 감지 시 동작. auto=다음 세션 시작 때 Claude가 검토해 더 나은 모델로 직접 갈아타고 한 줄 보고, "
       "ask=알리기만 하고 승인 대기, off=조용히.", enum=["auto", "ask", "off"]),
    # -- quota gates
    _s("gates.gemini_min_5h_pct", "int", "Refuse gemini jobs when the Gemini 5-hour quota left is below this.",
       "Gemini 5시간 한도 잔량이 이 값보다 적으면 gemini 위임을 거부합니다.", lo=0, hi=100, unit="%"),
    _s("gates.gemini_min_weekly_pct", "int", "Refuse gemini jobs when the Gemini weekly quota left is below this.",
       "Gemini 주간 한도 잔량이 이 값보다 적으면 거부합니다.", lo=0, hi=100, unit="%"),
    _s("gates.agy_claude_min_weekly_pct", "int",
       "Refuse agy-claude jobs when the Antigravity Claude weekly quota left is below this (keeps that pool for emergencies).",
       "Antigravity의 Claude 주간 잔량이 이 값보다 적으면 agy-claude 위임을 거부합니다(비상용 보존).", lo=0, hi=100, unit="%"),
    _s("gates.agy_claude_min_5h_pct", "int", "Refuse agy-claude jobs when its 5-hour quota left is below this.",
       "agy-claude 5시간 잔량이 이 값보다 적으면 거부합니다.", lo=0, hi=100, unit="%"),
    _s("antigravity.max_jobs_per_day", "int", "Daily cap on Antigravity jobs (gemini + agy-claude together).",
       "Antigravity 작업(gemini + agy-claude 합계) 하루 최대 건수.", lo=0, hi=500, unit="jobs"),
    _s("antigravity.quota_max_age_hours", "float",
       "Reuse a gemini quota reading this old before a job; older readings are refreshed (one `/quota` call, zero model tokens).",
       "gemini 위임 전 이 시간보다 오래된 한도 값이면 새로 읽습니다(모델 토큰 0).", lo=0.1, hi=48, unit="h"),
    _s("antigravity.claude_quota_max_age_hours", "float", "Same, for the agy-claude pool.",
       "agy-claude 한도 값의 재사용 시간.", lo=0.1, hi=48, unit="h"),
    _s("antigravity.models_max_age_days", "float", "How often the model list (`agy models`) is re-read.",
       "Antigravity 모델 목록을 다시 읽는 주기.", lo=1, hi=60, unit="days"),
    _s("claude.light", "str", "Claude Code model for level=light (alias like sonnet/opus or a full model id).",
       "claude 피어 light 레벨 모델(sonnet/opus 같은 별칭 또는 전체 모델 ID).", pattern=MODEL_ID),
    _s("claude.std", "str", "Claude Code model for level=std.", "claude 피어 std 레벨 모델.", pattern=MODEL_ID),
    _s("claude.deep", "str", "Claude Code model for level=deep.", "claude 피어 deep 레벨 모델.", pattern=MODEL_ID),
    _s("claude.effort.light", "enum", "Effort for level=light.", "light 레벨 effort.",
       enum=["low", "medium", "high", "xhigh", "max"]),
    _s("claude.effort.std", "enum", "Effort for level=std.", "std 레벨 effort.", enum=["low", "medium", "high", "xhigh", "max"]),
    _s("claude.effort.deep", "enum", "Effort for level=deep.", "deep 레벨 effort.", enum=["low", "medium", "high", "xhigh", "max"]),
    _s("claude.max_jobs_per_day", "int", "Daily cap on Claude Code peer jobs (they use your Claude plan).",
       "claude 피어 하루 최대 작업 수(Claude 요금제 한도를 씁니다).", lo=0, hi=500, unit="jobs"),
    # -- time limits
    _s("limits.idle_timeout_min", "float",
       "Cancel a job only when the peer shows NO activity (thought, tool call, text) for this long. Long busy jobs keep running.",
       "피어가 이 시간 동안 아무 활동(생각·도구·응답)도 없을 때만 작업을 취소합니다. 바쁘게 일하는 긴 작업은 계속 돕니다.",
       lo=1, hi=240, unit="min"),
    _s("limits.max_job_min", "float", "Hard cap on one job's total run time. 0 = no cap.",
       "작업 1건의 전체 실행 시간 상한. 0이면 무제한.", lo=0, hi=1440, unit="min"),
    _s("limits.max_prompt_chars", "int", "Reject prompts longer than this (pass file paths instead of contents).",
       "이보다 긴 위임 지시는 거부합니다(내용 대신 파일 경로를 넘기도록).", lo=1000, hi=200000, unit="chars"),
    _s("limits.max_return_chars", "int", "Longer peer replies are truncated for the lead; the full text is saved to a file.",
       "피어 응답이 이보다 길면 잘라서 전달하고 전문은 파일로 저장합니다.", lo=500, hi=100000, unit="chars"),
    _s("limits.session_idle_hours", "float", "A label's conversation is reused only if it was active within this time.",
       "같은 label 대화를 이어 쓰는 기준 시간. 넘으면 새 대화.", lo=0.5, hi=720, unit="h"),
    # -- models
    _s("gemini.light", "str", MODEL + "Used for level=light.", "gemini light 레벨 모델.", pattern=MODEL_ID),
    _s("gemini.std", "str", MODEL + "Used for level=std (default).", "gemini std(기본) 레벨 모델.", pattern=MODEL_ID),
    _s("gemini.deep", "str", MODEL + "Used for level=deep.", "gemini deep 레벨 모델.", pattern=MODEL_ID),
    _s("gemini.deep_fallback", "str", MODEL + "Used when the deep model is unavailable.", "deep 모델이 없을 때 대체 모델.", pattern=MODEL_ID),
    _s("agy-claude.light", "str", MODEL, "agy-claude light 레벨 모델.", pattern=MODEL_ID),
    _s("agy-claude.std", "str", MODEL, "agy-claude std 레벨 모델.", pattern=MODEL_ID),
    _s("agy-claude.deep", "str", MODEL, "agy-claude deep 레벨 모델.", pattern=MODEL_ID),
    _s("opencode.models", "list",
       "OpenCode models tried in order (provider/model). Only listed models are ever used; free ones must still be free in the registry.",
       "OpenCode 모델 시도 순서(provider/model). 목록에 있는 모델만 씁니다.", pattern=MODEL_ID),
    _s("opencode.level_models.deep", "list", "Models tried first for level=deep, before opencode.models.",
       "deep 레벨에서 먼저 시도할 모델.", pattern=MODEL_ID),
    _s("opencode.byok_providers", "list", "Providers that use your own API key (env <PROVIDER>_API_KEY) instead of free models.",
       "본인 API 키를 쓰는 공급자(환경변수 <PROVIDER>_API_KEY).", human=True),
    _s("opencode.blocked_substrings", "list", "Model ids containing any of these are never used (e.g. stealth models that train on input).",
       "이 문자열이 들어간 모델은 쓰지 않습니다(입력을 학습하는 스텔스 모델 등).", human=True),
    _s("opencode.variant.light", "str", "Reasoning effort variant for level=light.", "light 레벨 추론 강도."),
    _s("opencode.variant.std", "str", "Reasoning effort variant for level=std.", "std 레벨 추론 강도."),
    _s("opencode.variant.deep", "str", "Reasoning effort variant for level=deep.", "deep 레벨 추론 강도."),
    # -- safety
    _s("security.agy_edit_commands", "enum",
       "In edit jobs, what relay answers when Antigravity itself asks permission to run a command. "
       "'harness' = reject: only commands agy's own auto-run policy executes without asking go through (recommended). "
       "'allow' = approve everything agy asks for (scope is then enforced only for file-edit tools, not shell).",
       "편집 작업에서 Antigravity가 명령 실행 허락을 구할 때의 답. harness=거절(agy 자체 자동실행 정책이 통과시킨 명령만 실행, 권장), "
       "allow=전부 승인(셸 명령은 scope 밖도 쓸 수 있음).", enum=["harness", "allow"]),
    _s("security.opencode_edit_tests", "bool",
       "Let OpenCode edit jobs run test commands (pytest, npm test...). Tests execute code the peer may have just edited.",
       "OpenCode 편집 작업에서 테스트 명령 실행 허용. 테스트는 피어가 방금 고친 코드를 실행하므로 범위 밖에 영향을 줄 수 있습니다."),
    _s("security.protected_paths", "list",
       "Paths peers may never read or write (secrets, agent configs). {relay_home} = relay's data folder; ~ = your home.",
       "피어가 읽지도 쓰지도 못하는 경로(비밀값·에이전트 설정). {relay_home}=relay 데이터 폴더."),
    _s("security.peer_env", "list",
       "Extra environment variable names passed to peer processes. Everything else (API keys, tokens) is stripped.",
       "피어 프로세스에 추가로 넘길 환경변수 이름. 나머지(API 키·토큰)는 넘기지 않습니다."),
    # -- sharing between agents
    _s("sharing.instructions", "bool",
       "Keep one shared instruction file in sync across your agents (~/.agent-relay/shared/instructions.md). "
       "An edit in any agent's own file is carried to the others.",
       "에이전트들의 지침 파일을 하나의 공용 지침으로 맞춥니다. 어느 에이전트 파일을 고쳐도 나머지에 반영됩니다."),
    _s("sharing.instruction_targets", "list",
       "Agents whose instruction file is kept in sync. OpenCode free models may retain input, so add it only if "
       "your instructions hold nothing private.",
       "지침을 맞출 에이전트. OpenCode 무료 모델은 입력을 보관할 수 있으니 지침에 사적인 내용이 없을 때만 넣으세요.",
       enum=["claude", "antigravity", "opencode"]),
    _s("sharing.memory", "bool",
       "Shared memory: one folder of notes every lead agent can list, read and write (relay_memory). Its short "
       "index is shown at each session start.",
       "공용 메모리: 지휘하는 에이전트들이 함께 보고 쓰는 메모 폴더(relay_memory). 세션 시작 때 목록이 보입니다."),
    _s("sharing.memory_dir", "str",
       "Folder for shared memory. Empty = ~/.agent-relay/shared/memory. Point it at an existing notes folder to share that.",
       "공용 메모리 폴더. 비우면 ~/.agent-relay/shared/memory. 이미 쓰는 메모 폴더를 지정해도 됩니다.", empty_ok=True),
    _s("sharing.history", "bool",
       "At session start, list your recent conversations with the other agent in the same project "
       "(titles only; details on request via relay_history).",
       "세션 시작 때 같은 프로젝트에서 다른 에이전트와 나눈 최근 대화 제목을 보여 줍니다(내용은 relay_history로 요청 시)."),
    # -- housekeeping
    _s("retention.close_idle_days", "float", "Hide conversations idle this long from the list (nothing deleted). 0 = never.",
       "이 기간 쉰 대화를 목록에서 닫습니다(삭제 아님). 0=안 함.", lo=0, hi=365, unit="days"),
    _s("retention.delete_days", "float", "Delete conversations idle this long. 0 = never.",
       "이 기간 쉰 대화를 삭제합니다. 0=안 함.", lo=0, hi=3650, unit="days", human=True),
]
BY_KEY = {s["key"]: s for s in SCHEMA}


class SettingError(ValueError):
    pass


def _get(d: dict[str, Any], key: str) -> Any:
    cur: Any = d
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _coerce(spec: dict[str, Any], value: Any) -> Any:
    t, key = spec["type"], spec["key"]
    try:
        if t == "int":
            v: Any = int(float(value)) if not isinstance(value, bool) else int(value)
        elif t == "float":
            v = float(value)
        elif t == "bool":
            if isinstance(value, str):
                if value.strip().lower() not in ("true", "false", "1", "0", "on", "off"):
                    raise ValueError
                v = value.strip().lower() in ("true", "1", "on")
            else:
                v = bool(value)
        elif t == "list":
            if isinstance(value, str):
                value = json.loads(value) if value.strip().startswith("[") else [x.strip() for x in value.split(",")]
            if not isinstance(value, list):
                raise ValueError
            v = [str(x).strip() for x in value if str(x).strip()]
        else:
            v = str(value).strip()
            if not v and not spec.get("empty_ok"):
                raise ValueError
    except (ValueError, TypeError, json.JSONDecodeError):
        raise SettingError(f"{key}: expected {t}" + (" (JSON array or comma-separated)" if t == "list" else "")) from None
    if t in ("int", "float"):
        if spec["min"] is not None and v < spec["min"] or spec["max"] is not None and v > spec["max"]:
            raise SettingError(f"{key}: {v} is outside {spec['min']}..{spec['max']}")
    if spec.get("pattern"):
        bad = [x for x in (v if t == "list" else [v]) if x and not re.fullmatch(spec["pattern"], str(x))]
        if bad:
            raise SettingError(f"{key}: {bad} is not a valid model id (letters, digits and . _ : / @ [ ] # - only)")
    if spec["enum"]:
        bad = [x for x in (v if t == "list" else [v]) if x not in spec["enum"]]
        if bad:
            raise SettingError(f"{key}: {bad} not allowed; choose from {spec['enum']}")
    return v


def describe() -> dict[str, Any]:
    pol = load_policy()
    out = []
    for s in SCHEMA:
        out.append({**s, "value": _get(pol, s["key"]), "default": _get(DEFAULT_POLICY, s["key"])})
    return {"path": str(policy_path()), "settings": out}


def set_value(key: str, value: Any, by: str = "user") -> dict[str, Any]:
    spec = BY_KEY.get(key)
    if not spec:
        raise SettingError(f"unknown setting {key!r}. Known: {', '.join(BY_KEY)}")
    if by == "agent" and spec.get("human_only"):
        raise SettingError(f"{key} can only be changed by the user (dashboard settings or `relay config set`). "
                           "Tell the user what you would change and why.")
    v = _coerce(spec, value)
    merged = load_policy()
    user = read_json(policy_path(), {}) or {}
    parts = key.split(".")
    # Write the whole top-level group (merged view) so shallow merging in load_policy keeps nested values.
    group = copy.deepcopy(merged.get(parts[0]) or {})
    cur = group
    for p in parts[1:-1]:
        cur = cur.setdefault(p, {})
    cur[parts[-1]] = v
    user[parts[0]] = group
    write_json(policy_path(), user)
    return {"ok": True, "key": key, "value": v}


def reset(key: str, by: str = "user") -> dict[str, Any]:
    if key not in BY_KEY:
        raise SettingError(f"unknown setting {key!r}")
    return set_value(key, _get(DEFAULT_POLICY, key), by=by)


def as_text() -> str:
    """Compact listing for the CLI and for the AI tool."""
    d = describe()
    lines = [f"# {d['path']}"]
    for s in d["settings"]:
        mark = "" if s["value"] == s["default"] else f"  (default {json.dumps(s['default'], ensure_ascii=False)})"
        lines.append(f"{s['key']} = {json.dumps(s['value'], ensure_ascii=False)}{mark}\n    {s['desc']}")
    return "\n".join(lines)
