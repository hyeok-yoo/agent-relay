<p align="center">
  <img src="docs/banner.png" alt="Polycrew: Claude Code, Antigravity, OpenCode를 지금 쓰는 구독 그대로 한 팀으로" width="100%">
</p>

<p align="center"><a href="README.md">English</a> · <b>한국어</b></p>

<h3 align="center">Claude Code, Antigravity, OpenCode를 한 팀으로.<br>API 키 없이, 지금 쓰는 구독 그대로.</h3>

<p align="center">
지침과 메모리를 함께 쓰고, 일을 서로 넘기고, 새 모델이 나오면 알아서 갈아탑니다.<br>
Polycrew는 MCP 서버입니다. 어느 에이전트로 지휘하든 다른 회사 모델에게 두 번째 의견을 묻고,<br>
큰 파일 읽기와 잡일을 넘길 수 있습니다. 맡길 때마다 실제로 토큰을 아꼈는지도 기록합니다.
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
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-PolyForm%20NC%201.0-2ea44f?style=for-the-badge" alt="License"></a>
  <a href="https://glama.ai/mcp/servers/hyeok-yoo/polycrew"><img src="https://glama.ai/mcp/servers/hyeok-yoo/polycrew/badges/score.svg" alt="Polycrew MCP server on Glama" height="28"></a>
  <a href="https://github.com/hyeok-yoo/polycrew/stargazers"><img src="https://img.shields.io/github/stars/hyeok-yoo/polycrew?style=for-the-badge&color=f5c518" alt="Stars"></a>
  <a href="https://github.com/sponsors/hyeok-yoo"><img src="https://img.shields.io/badge/sponsor-%E2%9D%A4-ea4aaa?style=for-the-badge&logo=githubsponsors&logoColor=white" alt="Sponsor"></a>
</p>

<p align="center">
  <a href="#만든-이유">만든 이유</a> ·
  <a href="#기능">기능</a> ·
  <a href="#설치">설치</a> ·
  <a href="#쓰는-예">쓰는 예</a> ·
  <a href="#구조">구조</a> ·
  <a href="#자주-묻는-것">자주 묻는 것</a> ·
  <a href="#후원">후원</a>
</p>

<p align="center">
  <img src="docs/demo/demo.gif" alt="대시보드 데모(예시 데이터)" width="100%">
</p>

## 만든 이유

Claude Code를 하루 종일 쓰면서 계속 걸리는 게 두 가지 있었습니다.

하나는 사각지대입니다. Claude가 자기가 짠 계획이나 코드를 다시 검토하면, 짤 때 놓친 걸 검토할 때도 비슷하게 놓칩니다. 다른 회사에서 다르게 학습한 모델은 다른 걸 놓칩니다. Antigravity의 Gemini는 긴 파일을 통째로 읽어서 두 번째 검토자로 쓰기 좋았습니다.

다른 하나는 한도입니다. 3천 줄짜리 로그 읽기, 뻔한 테스트 코드 같은 일에 Claude 한도가 많이 샜습니다. 이런 건 Antigravity나 OpenCode가 각자 한도로 해도 됩니다.

연결 자체는 금방 했는데, 쓰다 보니 두 가지가 걸렸습니다.

1. 맡기는 데도 비용이 듭니다. 상대가 맥락을 다시 읽고, 새 대화방을 여는 데 1분쯤 걸리고, Claude는 지시를 쓰고 결과를 확인해야 합니다. 어떤 위임은 아끼는 것보다 쓰는 게 많았는데, 그게 어느 건지 알 방법이 없었습니다.
2. 모델 이름을 설정에 박아 두니 새 모델이 나올 때마다 손으로 고쳐야 했습니다.

| | 그냥 위임 | Polycrew |
|---|---|---|
| 새 모델 출시 | 설정을 손으로 수정 | 토큰 없이 감지, Claude가 갈아타고 알려 줌 |
| Claude가 짠 걸 검토 | Claude가 자기 걸 다시 봄 | 다른 회사 모델이 계획·diff를 검토, Claude가 지적마다 확인 |
| 위임이 이득이었나 | 모름 | 작업마다 아낀 토큰과 든 토큰, `ok`/`fixed`/`redo` 평가 |
| 상대 한도 부족 | 오류가 나야 앎 | 보내기 전에 이유와 함께 거절 |
| 오래 걸리는 작업 | 고정 시간에 강제 종료 | 활동이 한동안 없을 때만 중단 |
| 상대가 뭘 하는지 | 기다리는 수밖에 | 생각·파일·명령·계획을 실시간으로 |

제가 지금까지 쓴 기록은 위임 16건입니다. 그중 15건을 평가했는데, 그대로 쓴 게 12건, 고쳐서 쓴 게 3건, 다시 시킨 건 없었습니다. Gemini 리뷰 8건은 건당 파일 약 12.9만 토큰을 대신 읽었고, Claude가 쓴 건 건당 약 4.5천 토큰이었습니다. 그중 한 리뷰에서는 Claude가 짠 diff에서 Gemini가 실제 결함 14개를 찾았고(오래된 클로저, 비동기 초기화 경쟁 상태 등) 거의 다 반영했습니다. 물론 틀릴 때도 있습니다. 없는 디코딩 버그를 지적한 적도 있고, 같은 문제의 변형을 놓친 적도 있습니다. 그래서 그대로 적용하지 않고 Claude가 지적마다 확인한 뒤 평가합니다. 모두 한 사람이 쓴 기록을 Polycrew가 집계한 값이라 벤치마크는 아닙니다.

## 기능

- **모든 에이전트가 같은 지침을 씁니다.** 규칙은 한 번만 쓰면 됩니다. Claude Code의 `CLAUDE.md`, Antigravity 규칙, OpenCode의 `AGENTS.md`를 Polycrew가 하나로 맞추고, 어느 파일을 고쳐도 나머지에 반영합니다. 에이전트마다 다른 부분은 `<!-- only: claude -->` 블록에 넣습니다. 두 곳을 동시에 다르게 고치면 덮어쓰지 않고 알려 줍니다. 직접 켜기 전에는 꺼져 있습니다.
- **메모리와 대화 기록도 함께 씁니다.** 사용자와 프로젝트에 관한 메모를 한 폴더에 두고, 모든 에이전트가 `crew_memory`로 읽고 씁니다. 두 에이전트가 서로의 수정을 덮어쓰지 않게 확인합니다. 세션을 시작하면 같은 프로젝트에서 다른 에이전트와 최근에 나눈 대화 목록이 보이고, `crew_history`로 그 대화를 읽을 수 있습니다. 둘 다 직접 켜기 전에는 꺼져 있습니다.
- **Claude Code로도, Antigravity로도 지휘합니다.** 서로가 서로의 피어입니다. Antigravity는 Claude Code에게 리뷰나 꼼꼼한 수정을 맡기고(Claude 요금제로 백그라운드 실행), Claude Code는 Gemini에게 묻습니다. OpenCode 무료 모델은 양쪽의 잡일을 받습니다. 자기 자신은 피어 목록에 뜨지 않습니다.
- **다른 회사 모델의 두 번째 의견.** Claude가 자기 계획이나 diff를 Gemini 같은 피어에게 독립 검토로 보내고, 지적을 코드와 맞춰 본 뒤 맞는 것만 반영합니다. 평가가 쌓이면 어떤 일에 두 번째 의견이 값을 하는지 보입니다.
- **모델 추적과 자동 교체.** 약 20시간마다 `agy models`, `opencode models`, 공개 점수를 비교합니다. 모델 토큰은 쓰지 않습니다. 다음 세션이 시작될 때 Claude가 바뀐 점을 보고, 더 나은 모델이 있으면 `crew_config`로 `light`/`std`/`deep` 배정을 옮깁니다. `auto`·`ask`·`off` 중에서 고를 수 있습니다.
- **위임 손익 기록.** 작업마다 아낀 토큰과 든 토큰을 남깁니다. Claude가 결과를 평가하고, 손해 보는 유형의 작업은 더 맡기지 말라고 알려 줍니다.
- **한도 기준.** Antigravity의 5시간·주간 잔량이 정한 값보다 적거나 하루 상한을 넘으면 위임을 거절합니다. 계정 정지 오류가 나면 바로 멈춥니다.
- **실시간 대시보드.** 작업별 생각·도구 호출·파일·명령·계획·응답과 한도, 손익을 보여 줍니다. 영어와 한국어로 쓸 수 있습니다.
- **이어지는 대화.** 같은 `label`을 쓰면 같은 대화가 이어져서 맥락을 다시 보내지 않아도 됩니다.
- **범위가 정해진 편집 작업.** `edit=true`에는 작업 폴더 안의 `scope`가 꼭 필요합니다. 작업이 끝날 때까지 그 경로는 Claude도 못 건드리게 잠깁니다.
- **사람도 AI도 바꿀 수 있는 설정.** 조정할 수 있는 값은 모두 설명과 검증이 붙은 키 하나씩입니다. Claude에게 말하거나, 대시보드나 CLI로 바꿉니다.
- **안전장치.**
  - 읽기 전용 작업은 쓰기와 인터프리터 실행이 막혀 있습니다.
  - 비밀값과 에이전트 설정 폴더에는 접근하지 못합니다.
  - 피어 프로세스에는 API 키가 넘어가지 않습니다.
  - 로컬 데몬은 토큰을 받기 전에 자기가 진짜임을 증명합니다.

## 설치

Python 3.11 이상과 `claude`, `agy`, `opencode` 중 두 개 이상이 필요합니다. Antigravity와 OpenCode 무료 모델만 있어도 됩니다. pip로 따로 설치할 패키지는 없습니다.

```bash
git clone https://github.com/hyeok-yoo/polycrew
cd polycrew
python3 polycrew_entry.py install      # Windows: python polycrew_entry.py install
python3 polycrew_entry.py doctor
```

`doctor`에서 `[OK]`가 나오면 `python3 polycrew_entry.py dashboard`로 대시보드를 여십시오. 처음 열면 시작 설정 화면이 Polycrew가 쓸 피어와 에이전트끼리 무엇을 나눌지 묻습니다. 직접 체크하기 전에는 아무것도 공유하지 않습니다(터미널에서는 `setup`이 같은 질문을 합니다). 그다음 Claude Code나 Antigravity 세션을 새로 열고 큰 일을 시켜 보십시오.

- `install`은 건드리는 설정 파일을 모두 백업하고, 읽을 수 없는 파일은 손대지 않습니다. `install --remove`로 되돌립니다.
- `autostart`는 로그인할 때 데몬을 띄웁니다. Windows 시작프로그램, macOS LaunchAgent, Linux XDG를 씁니다.
- `shortcut`은 대시보드 바로가기를 만듭니다.
- 공용 지침: `sync init --from claude`로 지금의 `CLAUDE.md`에서 공용 지침을 만들고, `config set sharing.instructions true`로 켭니다. Polycrew가 처음 쓰는 파일은 먼저 백업합니다. OpenCode 무료 모델은 받은 내용을 보관할 수 있어서 기본으로 빠져 있습니다.
- 공용 메모리와 대화 기록: `config set sharing.memory true`, `config set sharing.history true`. `sharing.memory_dir`로 이미 쓰는 메모 폴더를 지정할 수 있습니다.

## 쓰는 예

**큰 파일 읽기 맡기기.** Claude Code에서:

> logs 폴더 Gemini한테 읽혀서 어젯밤 작업이 왜 실패했는지 알려 줘

Claude가 `crew_ask`로 넘깁니다. Gemini가 자기 한도로 읽고 결론만 돌려줍니다. 대시보드에 이 작업의 추정 절약량이 뜨고, Claude가 결과를 평가합니다.

**규칙을 말로 정하기.**

> Gemini 5시간 한도가 30% 넘게 남았을 때만 맡기고, 20분 동안 아무 반응 없을 때만 끊어

Claude가 아래 두 명령을 실행합니다.

```
crew_config set gates.gemini_min_5h_pct 30
crew_config set limits.idle_timeout_min 20
```

범위를 벗어난 값은 거절되고, 어떤 값이 되는지 함께 알려 줍니다.

**새 모델이 나왔을 때.** 다음 세션이 한 줄로 시작합니다. Claude가 새 모델의 점수와 계열을 지금 배정과 비교하고, 더 나으면 `crew_config set gemini.std <새 모델>`을 실행한 뒤 무엇을 바꿨는지 알려 줍니다.

## 구조

```mermaid
flowchart LR
  C["지휘: Claude Code 또는 Antigravity"] -->|"MCP 도구"| D["Polycrew 데몬, 127.0.0.1"]
  D -->|"claude -p, 백그라운드"| CP["피어로 쓰는 Claude Code"]
  D -->|"ACP over stdio"| A["agy acp (Antigravity)"]
  D -->|"로컬 HTTP"| O["opencode serve"]
  A -->|"생각, 도구, 응답"| D
  O -->|"생각, 도구, 응답"| D
  D --> UI["대시보드"]
  K["수집기, 약 20시간마다, 토큰 0"] -->|"모델 목록, 한도, 점수"| D
  D -->|"세션 시작 때 변경 알림"| C
  C -->|"crew_config"| D
  H["PreToolUse 가드 훅"] -.->|"피어 도구 호출마다 검사"| A
```

- **실행 방식.** 피어는 공식 실행 환경으로만 돕니다. Antigravity는 `agy acp`(Agent Client Protocol), OpenCode는 `opencode serve`입니다. 자격증명을 빼서 쓰지 않습니다.
- **가드 훅.** 피어가 도구를 부를 때마다 `PreToolUse` 훅이 검사합니다. 읽기 작업은 읽기만, 편집 작업은 `scope` 안에서만 쓸 수 있고, 보호 경로는 어느 쪽이든 거절합니다.
- **편집 작업의 명령 실행.** Antigravity가 스스로 허락을 구하는 명령은 기본값으로 거절합니다(`security.agy_edit_commands = harness`). agy 자체 정책이 묻지 않고 실행하는 명령만 통과합니다.
- **저장 위치.** 데이터는 전부 `~/.polycrew`에 있습니다(SQLite, 로그, `policy.json`). 비밀값은 소유자만 읽을 수 있게 저장하고, 저장되는 결과에서는 가립니다.

### MCP 도구

| 도구 | 하는 일 |
|---|---|
| `crew_ask` | `gemini`, `claude`, `opencode`, `agy-claude`에게 레벨을 정해 일을 맡김 |
| `crew_wait` | 작업 결과 받기 |
| `crew_rate` | 결과가 쓸 만했는지 기록(배정 판단에 쓰임) |
| `crew_status` | 작업, 한도, 성적표, 절약량 |
| `crew_registry` | 감지된 모델 변경과 판단에 필요한 정보 |
| `crew_config` | 설정 읽기·바꾸기 |
| `crew_sync` | 공용 지침 상태 확인, 맞추기, 충돌 시 유지할 쪽 선택 |
| `crew_memory` | 공용 메모 목록·읽기·검색·쓰기·삭제 |
| `crew_history` | 다른 에이전트와의 최근 대화 목록, 대화 읽기 |

## 자주 묻는 것

**Antigravity(와 OpenCode)만 쓰는데 써도 되나요?**
됩니다. `install`이 Antigravity에도 Polycrew를 등록하므로 Antigravity가 지휘합니다. 잡일은 OpenCode 무료 모델에, Claude Code가 있으면 Claude에게도 넘깁니다. 공용 지침, 모델 추적, 한도 차단, 대시보드는 똑같이 동작합니다.

**Antigravity 약관상 괜찮나요?**
네. 2026년 12월에 바뀐 약관은 수정하지 않은 하네스를 ACP로 감싸 쓰거나 다른 에이전트의 하위 에이전트로 부르는 걸 명시적으로 허용합니다. Polycrew는 공식 실행 환경 밖에서 자격증명을 쓰지 않고, 모델만 중계하는 프록시로 쓰지 않으며, 이용권을 여러 사람이 나눠 쓰지 않습니다. 약관은 바뀔 수 있으니 직접 한번 확인해 주십시오.

**Claude Code 서브에이전트로 하면 되지 않나요?**
서브에이전트는 Claude 한도를 씁니다. 이건 일을 다른 한도로 넘기고, 넘긴 게 이득이었는지 기록합니다.

**코드가 밖으로 나가나요?**
이미 쓰고 계신 피어(Antigravity, OpenCode)를 통해서만, 그쪽 약관대로 나갑니다. Polycrew 자체는 `127.0.0.1`하고만 통신합니다. 선택 기능인 Artificial Analysis 점수 조회는 코드 없이 공개 점수만 받아 옵니다. 공용 지침·메모리·대화 기록은 켜 둔 에이전트에게만 가고, 에이전트가 읽은 뒤에는 그 회사 약관을 따릅니다. 공유 범위는 에이전트가 스스로 넓힐 수 없습니다. `sharing.*`, `security.*` 설정은 대시보드나 명령줄에서만 바뀝니다.

**맥에서 되나요?**
CI에서 macOS(arm64·인텔), Windows, Linux로 테스트를 돌립니다. 저는 매일 Windows에서 씁니다. 맥에서 `doctor` 결과가 이상하면 이슈로 알려 주십시오.

**샌드박스인가요?**
아닙니다. 읽은 내용 때문에 프롬프트 인젝션을 당할 수 있는, 반쯤 믿는 상대를 막는 가드입니다. 믿을 수 없는 코드는 VM에서 돌리십시오.

**agent-relay라는 이름일 때 설치했습니다.**
최신 코드를 받고 새 `polycrew_entry.py`로 `install`을 다시 실행하세요. `~/.agent-relay`가 `~/.polycrew`로 옮겨지고, 예전 `relay` MCP 등록과 훅이 바뀌며, MCP 도구 이름은 `crew_*`(`crew_ask`, `crew_memory` 등)가 됩니다. 그다음 Claude Code와 Antigravity를 다시 시작하세요.

## 후원

한도를 아끼는 데 도움이 됐다면 별 하나 눌러 주십시오. 다른 사람이 찾기 쉬워집니다.

- [GitHub Sponsors로 후원](https://github.com/sponsors/hyeok-yoo): 월 $10 후원자는 이 README에 이름을 올립니다.
- [이슈](https://github.com/hyeok-yoo/polycrew/issues): 버그, 질문, 상업용 라이선스 문의

## 라이선스

[PolyForm Noncommercial 1.0.0](LICENSE)

- 개인 용도, 연구, 취미 프로젝트, 비영리 단체는 무료로 쓰고 같은 조건으로 고쳐 배포할 수 있습니다.
- 다음과 같은 상업적 이용은 허용되지 않습니다.
  - 판매
  - 유료 제품·서비스에 포함
  - 영리 회사 안에서 사용
- 상업적으로 쓰려면 이슈로 문의해 주십시오.
- 그래서 OSI 오픈소스가 아니라 소스 공개(source-available) 프로젝트입니다.

---

<p align="center">
만든 사람 <a href="https://github.com/hyeok-yoo">Hyeok Yoo</a> · Google, Anthropic, OpenCode, Artificial Analysis와 관계없는 개인 프로젝트입니다.<br>
모델 점수는 본인 무료 키로 <a href="https://artificialanalysis.ai">Artificial Analysis</a> API에서 받아 옵니다. 데모와 배너는 예시 데이터입니다.
</p>
