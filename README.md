# agent-relay

**Your delegated agents switch to new models when they ship, without anyone editing a config.**

![agent-relay dashboard: live peer activity, delegation savings, and Claude re-routing to a new model (sample data)](docs/demo/demo.gif)

agent-relay lets Claude Code hand work to Antigravity (`agy`) and OpenCode. It also keeps track of which models those tools offer and decides when to use them. A background collector notices new, removed or re-scored models at zero token cost. At the next session start the lead Claude reviews the change against public benchmark scores and its own record of how each model actually did, and re-routes each level to the better model if one exists. It then tells you in one line what changed.

Most delegation tools hard-code model names, so they go stale the week a new model lands. Here the only thing Claude picks is a *level* (`light` / `std` / `deep`). Which model serves each level is data that gets updated on its own.

## How model tracking works

```
collector (every ~20h, 0 model tokens)        lead Claude (next session start)
  agy models / opencode models ──┐              ┌─ relay_registry: current routing, new models,
  agy /quota                     ├─ changes ──► │  public scores, per-model scorecard
  Artificial Analysis scores ────┘   table      ├─ decides: move std to the new model? keep?
                                                ├─ relay_config set gemini.std <new id>
                                                └─ one line to you: "gemini std → X (higher score, same family)"
```

- **Detection** is plain code, not a model. It diffs model lists and scores and stores the differences.
- **Decision** is made by the lead Claude, following written rules (`how_to_decide`): the new model must be available, at least as strong on public scores or the same family's successor, and not contradicted by the scorecard. Free models that may train on your input are never added without your OK.
- **Feedback.** After each delegated result, Claude rates it `ok` / `fixed` / `redo`. That scorecard is what later routing decisions rely on, along with the public scores.
- **Your call.** `models.on_change` is `auto` (Claude re-routes and reports), `ask` (Claude only mentions the change) or `off`.

## What else it does

- **Delegation that accounts for its own cost.** Each call has a fixed price: the peer re-reads context, you review the result. relay estimates tokens saved against tokens spent per job, shows the net, and tells Claude to stop delegating task types that lose.
- **Persistent peer conversations.** Using the same `label` continues the same conversation.
- **Quota gates.** Delegation is refused when an Antigravity pool drops below a threshold or the daily job cap is reached. It stops automatically on account-suspension errors.
- **Liveness, not wall clock.** A job is stopped only after a stretch with no peer activity (default 10 min), or when it hits an optional hard cap. Long jobs that keep working are left to finish.
- **Live view like a real harness.** The dashboard streams each job's thoughts, tool calls, files touched, commands, plan and reply as they happen.
- **Scoped edit jobs.** `edit=true` requires a `scope` inside the working folder. Those paths are locked against the lead's own edits until the job ends.

## Settings, for people and for AI

Every tunable value is one documented, validated key: gates, caps, timeouts, the model per level, and safety. You can change them in three ways:

- **Ask Claude:** "only delegate to Gemini while it has more than 30% of its 5-hour quota left". Claude calls `relay_config` with `set gates.gemini_min_5h_pct 30`.
- **Dashboard:** the ⚙ panel. Each field shows its meaning, unit, default and a reset button.
- **CLI:**
  ```powershell
  python relay_entry.py config
  ```
  ```powershell
  python relay_entry.py config set limits.idle_timeout_min 20
  ```

Values that are out of range or unknown are rejected with a message saying what is accepted.

## Safety model

These are guardrails for a semi-trusted peer that may be prompt-injected by files or pages it reads. They are not an OS sandbox.

- **Read-only jobs** can use file tools and simple read commands only. Pipes, redirects, `--pre`, `--output` and interpreters are refused.
- **Edit jobs** may write only inside `scope`. Antigravity's own permission requests for commands are rejected by default (`security.agy_edit_commands = harness`), so only what agy's own auto-run policy executes goes through. OpenCode test commands are opt-in.
- **Protected paths** (relay's data folder, `~/.claude`, `~/.ssh`, `~/.gemini`, opencode config and others) cannot be read or written by peers.
- **Peer processes get a minimal environment.** Your API keys and tokens are not inherited.
- **The local daemon:**
  - binds to `127.0.0.1` with exclusive port use and checks the Host header;
  - needs a per-install token, and clients send it only after the daemon proves it knows the token (HMAC challenge);
  - uses no CORS and a strict CSP.
- **Secrets** are stored with owner-only permissions and redacted from stored results.

## Requirements

- Windows 10/11 or macOS (Apple Silicon or Intel). Linux works too.
- Python 3.11+, standard library only: nothing to build or pip-install.
- Claude Code
- Antigravity CLI `agy` and/or `opencode` on `PATH`

CI runs the test suite on Windows, macOS arm64, macOS Intel and Linux. Daily use so far is on Windows. On macOS the full Claude Code + Antigravity loop has been checked less; please open an issue if `doctor` reports something odd.

## Install

```bash
git clone https://github.com/hyeok-yoo/agent-relay
cd agent-relay
python3 relay_entry.py install     # Windows: python relay_entry.py install
python3 relay_entry.py doctor
python3 relay_entry.py dashboard
```

- `install` registers the MCP server and hooks for Claude Code and Antigravity. It backs up each config file first and refuses to touch one it cannot parse. `install --remove` undoes it.
- `doctor` checks the setup, including Python version, platform and where Antigravity keeps its config.
- The daemon starts on demand. `autostart` starts it in the background at login:
  - Windows: a Startup-folder entry
  - macOS: a LaunchAgent
  - Linux: an XDG autostart entry
- `shortcut` adds a dashboard launcher:
  - Windows: desktop and Start-menu icons
  - macOS: an app in `~/Applications`
  - Linux: a `.desktop` file

The dashboard opens with a one-time sign-in code that is valid for 2 minutes, so the daemon token never appears in a URL or a process list.

## MCP tools

| Tool | Purpose |
|---|---|
| `relay_ask` | Send a task to `gemini`, `opencode` or `agy-claude` at a level |
| `relay_wait` | Get a job's result |
| `relay_rate` | Record how the result held up (feeds routing) |
| `relay_status` | Jobs, quotas, scorecard, savings |
| `relay_registry` | Detected model changes plus what's needed to decide |
| `relay_config` | Read or change settings |

## Terms of service

agent-relay runs the unmodified Antigravity harness through ACP (Agent Client Protocol) and uses it as a subagent. The Antigravity terms revised in December 2026 explicitly allow this. agent-relay does not:

- use Antigravity credentials outside the official runtime;
- act as a raw model proxy;
- share entitlements between users.

Check the current terms yourself.

agent-relay is an independent project, not affiliated with or endorsed by Google, Anthropic, OpenCode or Artificial Analysis. Product names are used only to say what it works with. Public model scores come from the [Artificial Analysis](https://artificialanalysis.ai) API and are fetched with your own free key (`relay_entry.py secret aa`); without a key, that part is skipped.

## Status

Built for daily use on one machine. The dashboard is in English or Korean (it follows your browser; toggle in the header). Issues are welcome.

The demo above uses sample data from `tests/preview_dashboard.py`; `docs/demo/record.mjs` re-records it.

## License

[PolyForm Noncommercial 1.0.0](LICENSE) © Hyeok Yoo

**Free for:**
- personal use, research and hobby projects;
- noncommercial organizations: charities, schools, public research, government.

You may modify and share it under the same terms.

**Not covered:** commercial use. That includes:
- selling it;
- bundling it into a paid product or service;
- using it inside a for-profit company.

To ask about a separate license for commercial use, open an issue. This license makes the project *source-available*, not OSI open source.
