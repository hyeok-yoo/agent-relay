<p align="center">
  <img src="docs/banner.png" alt="Polycrew: run Claude Code, Antigravity and OpenCode as one team, on the subscriptions you already have" width="100%">
</p>

<p align="center"><b>English</b> · <a href="README.ko.md">한국어</a></p>

<h3 align="center">Run Claude Code, Antigravity and OpenCode as one team, on the subscriptions you already have.</h3>

<p align="center">
They share instructions and memory, hand work to each other, and switch to new models on their own.<br>
Polycrew is an MCP server. Whichever agent you lead with can get second opinions from other model families<br>
and hand off big reads and chores, with no API keys. It also records whether each hand-off actually saved tokens.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-4c4c4c?style=for-the-badge" alt="Windows, macOS, Linux">
  <img src="https://img.shields.io/badge/MCP-server-111111?style=for-the-badge" alt="MCP server">
  <img src="https://img.shields.io/badge/Claude%20Code-lead%20or%20peer-D97757?style=for-the-badge" alt="Claude Code: lead or peer">
  <img src="https://img.shields.io/badge/Antigravity-lead%20or%20peer-4285F4?style=for-the-badge" alt="Antigravity: lead or peer">
  <img src="https://img.shields.io/badge/OpenCode-peer-128a6b?style=for-the-badge" alt="OpenCode: peer">
  <br>
  <a href="https://github.com/hyeok-yoo/polycrew/actions/workflows/test.yml"><img src="https://img.shields.io/github/actions/workflow/status/hyeok-yoo/polycrew/test.yml?branch=main&style=for-the-badge&label=tests" alt="Tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-PolyForm%20NC%201.0-2ea44f?style=for-the-badge" alt="License: PolyForm Noncommercial 1.0.0"></a>
  <a href="https://glama.ai/mcp/servers/hyeok-yoo/polycrew"><img src="https://glama.ai/mcp/servers/hyeok-yoo/polycrew/badges/score.svg" alt="Polycrew MCP server on Glama" height="28"></a>
  <a href="https://github.com/hyeok-yoo/polycrew/stargazers"><img src="https://img.shields.io/github/stars/hyeok-yoo/polycrew?style=for-the-badge&color=f5c518" alt="Stars"></a>
  <a href="https://github.com/sponsors/hyeok-yoo"><img src="https://img.shields.io/badge/sponsor-%E2%9D%A4-ea4aaa?style=for-the-badge&logo=githubsponsors&logoColor=white" alt="Sponsor"></a>
</p>

<p align="center">
  <a href="#why">Why</a> ·
  <a href="#features">Features</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#examples">Examples</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#faq">FAQ</a> ·
  <a href="#support">Support</a>
</p>

<p align="center">
  <img src="docs/demo/demo.gif" alt="Dashboard: live peer activity, delegation savings, and Claude re-routing to a new model (sample data)" width="100%">
</p>

## Why

I use Claude Code all day, and two things kept bothering me.

The first is blind spots. When Claude reviews a plan or a diff it wrote itself, it tends to miss the same things it missed while writing it. A model from another company, trained differently, misses different things. Gemini in Antigravity is a good second reader, and it sees long files whole.

The second is quota. A lot of mine went to work that didn't need Claude: reading a 3,000-line log, writing boilerplate tests. Antigravity and OpenCode can do that on their own quotas.

Wiring them in was easy. Two problems remained.

1. Every hand-off has a fixed cost: the peer re-reads context, a new conversation takes about a minute, and Claude still has to write the request and check the answer. Some hand-offs cost more than they save, and I had no way to tell which.
2. Peer model names were hard-coded, so each new model meant editing config by hand.

| | Plain delegation | Polycrew |
|---|---|---|
| New model ships | Edit config by hand | Detected for free, Claude re-routes and tells you |
| Reviewing Claude's own work | Claude checks itself | A different model family reviews the plan or diff; Claude verifies each point |
| Did the hand-off pay off? | Unknown | Tokens saved vs. spent per job, rated `ok` / `fixed` / `redo` |
| Peer quota running low | Find out when it errors | Refused before sending, with the reason |
| Long job | Killed by a fixed timeout | Stopped only after a stretch with no activity |
| What is the peer doing? | Wait and hope | Thoughts, files, commands and plan, live |

From my own use so far: 16 delegations. 15 were rated: 12 used as-is, 3 needed fixes, none redone. The 8 Gemini reviews each read about 129k tokens of files so Claude didn't have to, at about 4.5k tokens of Claude's effort each. In one of those reviews, Gemini found 14 real defects in a diff Claude had written, including stale closures and async init races, and nearly all of them were adopted. It also gets things wrong: one review flagged a decoding bug that wasn't there, and another missed a variant of an issue. That's why Claude verifies every point and rates the result instead of applying it blindly. All of these are Polycrew's own records from one person's use, not a benchmark.

## Features

- **One set of instructions for every agent.** Write your rules once. Polycrew keeps Claude Code's `CLAUDE.md`, Antigravity's rules and OpenCode's `AGENTS.md` in sync, and an edit made in any of them reaches the others. Agent-specific parts go in `<!-- only: claude -->` blocks. Two different edits at once are flagged, never overwritten. Off until you turn it on.
- **Shared memory and history.** Notes about you and your projects live in one folder that every agent reads and writes through `crew_memory`, with edit checks so two agents can't overwrite each other. At session start each agent also sees what you recently did with the other one in the same project, and can read those conversations with `crew_history`. Both are off until you turn them on.
- **Lead with Claude Code or with Antigravity.** Each gets the other as a peer: Antigravity can ask Claude Code for a review or a careful fix (run headless on your Claude plan), and Claude Code can ask Gemini. OpenCode's free models take chores for either. An agent is never offered itself as a peer.
- **Second opinions from another model family.** Claude sends its plan or diff to Gemini (or another peer) for an independent review, checks each finding against the code, and keeps what holds up. The ratings show over time where the second opinion is worth asking for.
- **Model tracking and self re-routing.** A collector diffs `agy models`, `opencode models` and public scores about every 20 hours, without spending model tokens. At the next session start, Claude reviews the change and moves `light` / `std` / `deep` to a better model with `crew_config`. You choose `auto`, `ask` or `off`.
- **Delegation accounting.** Each job records the tokens it avoided against the tokens it cost. Claude rates the result, and task types that lose are flagged so Claude stops delegating them.
- **Quota gates.** Delegation is refused below your thresholds for Antigravity's 5-hour and weekly pools, or past a daily cap. It stops automatically on account-suspension errors.
- **Live view.** A local dashboard shows each job's thoughts, tool calls, files, commands, plan and reply as they stream in, plus quotas and savings. It's in English and Korean.
- **Persistent peer conversations.** The same `label` continues the same conversation, so follow-ups don't resend context.
- **Scoped edit jobs.** `edit=true` needs a `scope` inside the working folder. Those paths are locked against the lead's own edits until the job ends.
- **Settings for people and for AI.** Every tunable is one documented, validated key. Ask Claude, use the dashboard, or use the CLI.
- **Guardrails.**
  - Read-only jobs can't write or run interpreters.
  - Peers can't touch secrets or agent configs.
  - Peer processes don't inherit your API keys.
  - The local daemon proves itself before a client sends its token.

## Quick start

You need Python 3.11+ and at least two of `claude`, `agy` and `opencode` on `PATH`. Antigravity with OpenCode's free models is enough. Nothing to pip-install.

```bash
git clone https://github.com/hyeok-yoo/polycrew
cd polycrew
python3 polycrew_entry.py install      # Windows: python polycrew_entry.py install
python3 polycrew_entry.py doctor
```

`doctor` should look like this:

```
[OK] agy on PATH
[OK] opencode on PATH
[OK] Claude MCP polycrew
[OK] Claude guard hook
[OK] Python 3.12 (darwin, arm64)
[OK] Antigravity guard hook (~/.gemini/config/hooks.json)
```

Open the dashboard with `python3 polycrew_entry.py dashboard`. On first visit a setup screen asks which peers Polycrew may use and what your agents may share; nothing is shared until you tick it (`setup` asks the same questions in a terminal). Then start a new Claude Code or Antigravity session and give it a big job.

- **Undo:** `install` backs up every config file it touches and refuses to edit one it cannot parse. `install --remove` undoes it.
- **Background start:** `autostart` starts the daemon at login (Windows Startup, macOS LaunchAgent, Linux XDG).
- **Shortcut:** `shortcut` adds a dashboard launcher.
- **Shared instructions:** `sync init --from claude` builds the shared file from your current `CLAUDE.md`, then `config set sharing.instructions true` turns syncing on. Each file is backed up before Polycrew first writes it. OpenCode is left out by default because free models may keep what they're sent.
- **Shared memory and history:** `config set sharing.memory true` and `config set sharing.history true`. `sharing.memory_dir` can point at a notes folder you already keep.

## Examples

**Offload a big read.** In Claude Code:

> Have Gemini read logs/ and tell me why the nightly job failed.

Claude calls `crew_ask(peer="gemini", category="read", ...)`. Gemini reads the files on its own quota and Claude gets the findings. The job's estimated saving shows in the dashboard. Claude rates the answer afterwards.

**Set a rule in plain words.**

> Only delegate to Gemini while it has more than 30% of its 5-hour quota left, and give jobs 20 minutes of silence before stopping them.

Claude runs these two commands:

```
crew_config set gates.gemini_min_5h_pct 30
crew_config set limits.idle_timeout_min 20
```

Out-of-range values are refused, and the error says what is accepted.

**A new model lands.** The next session starts with one line:

```
[polycrew] 1 model change(s) detected. Before other delegation work, call crew_registry ...
```

Claude compares the new model's public score and family with the current routing, applies `crew_config set gemini.std <new id>` if it's better, and reports the change in one line.

## How it works

```mermaid
flowchart LR
  C["Lead: Claude Code or Antigravity"] -->|"MCP tools"| D["Polycrew daemon, 127.0.0.1"]
  D -->|"claude -p, headless"| CP["Claude Code as a peer"]
  D -->|"ACP over stdio"| A["agy acp (Antigravity)"]
  D -->|"local HTTP"| O["opencode serve"]
  A -->|"thoughts, tools, text"| D
  O -->|"thoughts, tools, text"| D
  D --> UI["Dashboard"]
  K["Collector, every ~20h, 0 tokens"] -->|"model lists, quotas, scores"| D
  D -->|"changes at session start"| C
  C -->|"crew_config"| D
  H["PreToolUse guard hook"] -.->|"checks every peer tool call"| A
```

- **Peers run their official runtimes.** Antigravity runs through `agy acp` (Agent Client Protocol) and OpenCode through `opencode serve`. No credentials are extracted or reused.
- **Guard hook.** A `PreToolUse` hook checks every peer tool call. Read-only jobs may only read. Edit jobs may write only inside `scope`. Protected paths are refused either way.
- **Edit jobs and commands.** In edit jobs, commands that Antigravity itself asks permission for are rejected by default (`security.agy_edit_commands = harness`). Only commands agy's own policy runs without asking go through.
- **Local storage.** Everything lives in `~/.polycrew`: SQLite, logs and `policy.json`. Secrets are stored owner-only and redacted from stored results.

### MCP tools

| Tool | Purpose |
|---|---|
| `crew_ask` | Send a task to `gemini`, `claude`, `opencode` or `agy-claude` at a level |
| `crew_wait` | Get a job's result |
| `crew_rate` | Record how the result held up (feeds routing) |
| `crew_status` | Jobs, quotas, scorecard, savings |
| `crew_registry` | Detected model changes plus what's needed to decide |
| `crew_config` | Read or change settings |
| `crew_sync` | Shared-instruction status, sync, or pick a side after a conflict |
| `crew_memory` | List, read, search, write or delete shared notes |
| `crew_history` | Recent conversations with the other agent, or read one |

## FAQ

**Is this allowed by Antigravity's terms?**
Yes, as of the terms revised in December 2026, which explicitly allow running the unmodified harness through ACP and calling it as a subagent. Polycrew doesn't use Antigravity credentials outside the official runtime, doesn't act as a raw model proxy, and doesn't share entitlements between users. Check the current terms yourself.

**Why not just use Claude Code's own subagents?**
They spend your Claude quota. This sends the work to other quotas, and keeps a record of when that was worth it.

**Does my code leave my machine?**
Only through the peers you already use (Antigravity, OpenCode), under their own terms. Polycrew itself talks only to `127.0.0.1`. The optional Artificial Analysis score lookup sends no code, only an API request for public model scores. Shared instructions, memory and history reach only the agents you turn them on for; once an agent reads them, that agent's provider terms apply. An agent can't widen sharing by itself: `sharing.*` and `security.*` settings change only from the dashboard or the CLI.

**I only use Antigravity (and maybe OpenCode). Is this for me?**
Yes. `install` registers Polycrew in Antigravity too, so Antigravity leads: it hands chores to OpenCode's free models, and to Claude Code if you have it. Shared instructions, model tracking, quota gates and the dashboard work the same way.

**macOS?**
CI runs the suite on macOS arm64 and Intel, Windows and Linux. My daily use is on Windows. If `doctor` reports something odd on a Mac, please open an issue.

**Is it a sandbox?**
No. The guard is a guardrail against a semi-trusted peer that may be prompt-injected by what it reads. Run untrusted code in a VM.

**I installed it when it was called agent-relay.**
Pull, then run `install` again from the new `polycrew_entry.py`. It moves `~/.agent-relay` to `~/.polycrew`, replaces the old `relay` MCP entries and hooks, and the MCP tools are now named `crew_*` (`crew_ask`, `crew_memory`...). Restart Claude Code and Antigravity afterwards.

## Support

If Polycrew saves you quota, a star helps other people find it.

- [Sponsor on GitHub](https://github.com/sponsors/hyeok-yoo). Sponsors at $10/month are listed here.
- [Open an issue](https://github.com/hyeok-yoo/polycrew/issues) for bugs, questions, or a commercial license.

## License

[PolyForm Noncommercial 1.0.0](LICENSE). Free for personal use, research, hobby projects and noncommercial organizations, and you may modify and share it under the same terms. Commercial use isn't covered: selling it, bundling it into a paid product or service, or using it inside a for-profit company. Open an issue to ask about that. This makes the project *source-available*, not OSI open source.

---

<p align="center">
Made by <a href="https://github.com/hyeok-yoo">Hyeok Yoo</a> · Not affiliated with or endorsed by Google, Anthropic, OpenCode or Artificial Analysis.<br>
Model scores come from the <a href="https://artificialanalysis.ai">Artificial Analysis</a> API with your own free key. The demo and banner use sample data.
</p>
