# AI Multimachine (`amm`)

**跨多台主機的 AI 總指揮：一個 leader，多個不同 AI 工人，任務互相支援**

[English README](README.en.md) | [總指揮規範 (LEADER.md)](docs/LEADER.md) | [工人規範 (WORKER.md)](docs/WORKER.md) | [工單範本 (TICKET-TEMPLATE.md)](docs/TICKET-TEMPLATE.md)

AI Multimachine（`amm`）是一套以 Python 核心打造的跨平台、跨主機多 AI 協作與派工工具。你可以讓任一主力 AI（Claude Code、Codex、Gemini CLI、Grok Build）擔任**總指揮（Leader）**，透過本機背景程序或 OpenSSH 調度多台不同主機上的 AI **工人（Worker）**，並內建**本機模型審查閘門（Review Gate）**、**額度耗盡自動改派（`-r2` Failover）**與**停滯警報（Stall Alert）**。

---

## 與一般 Multi-Agent 工具的差異

| 關鍵能力 | 一般 Multi-Agent 工具 | AI Multimachine (`amm`) |
| :--- | :--- | :--- |
| **跨多台主機（Multi-Machine）** | 多半僅限單機內部程序或單一雲端沙箱 | 原生支援 `local` 與 `ssh://<host>`，可從 Windows 桌機調度多台 Linux 伺服器與 GPU 工作站 |
| **總指揮驗收閘門（Leader Review Gate）** | 子代理人跑完即視為完成，錯誤易向下游疊加 | 工人不可自己核准自己；本機模型自檢（`self_checked`）後佇列自動鎖定，須經 Leader 實測並執行 `amm review --approve` 才放行下一張 |
| **額度耗盡改派（Quota Failover）** | 單一模型額度用完或 429 即整條流程中斷 | 自動偵測 `out of credits` / `429`，以 `amm failover` 產生 `<ticket>-r2-<worker>.md` 交由下一順位 AI 工人無縫接續 |
| **停滯警報（Stall Alert）** | 背景空等，遇到互動提示或網路卡死時毫無知覺 | `amm watch` 持續監看 log 增長與「待決定／待授權」關鍵字，停滯逾時立即透過 Telegram 或 Webhook 發送通知 |
| **正式站修改規則（Production Safety）** | 缺乏部署環境規範，容易直接熱改正式站造成跑版 | 制度化強制「先改部署來源、備份放網站外、CSS/JS 更新 `?v=`、具備一鍵回復」與使用者視角驗收 |
| **結構化工單存檔（Ticket Archiving）** | 對話結束即散失於上下文視窗中 | 每張任務與驗收紀錄皆存檔於 `tickets/` 與 `.amm/`，PID 精確追蹤（禁用 `pgrep -f` 死迴圈），斷線重連不丟失 |

---

## 支援的 AI 代理人與模型

規則只寫一次（[docs/LEADER.md](docs/LEADER.md) 與 [docs/WORKER.md](docs/WORKER.md)），Leader 與 Worker 可自由替換混搭；其他未列出的 CLI 工具亦可在 `amm.yaml` 用兩行 `command` / `args` 設定加入。

| AI 代理人／模型／平台流程 | 可擔任角色／範圍 | Leader 入口檔 | 內建 Adapter | 支援狀態 |
| :--- | :--- | :--- | :--- | :--- |
| **Claude Code** | Leader / Worker | `skills/ai-multimachine/SKILL.md` | `claude` | 已實測（冒煙） |
| **Codex CLI** | Leader / Worker | `skills/ai-multimachine/SKILL.md` + `AGENTS.md` | `codex` | 已實測（冒煙） |
| **Gemini CLI / Antigravity** | Leader / Worker | `GEMINI.md` | `gemini` | 已實測（冒煙） |
| **Grok Build / OpenCode** | Leader / Worker | `AGENTS.md` | `grok` | 未實測，歡迎回報 |
| **OpenAI 相容介面**（Ollama、vLLM、llama.cpp、xAI API） | Worker（含沙箱與審查閘門） | — | `openai-compatible` | 待驗證 |
| **Linux 本機與 SSH 遠端流程** | `local` / `ssh://<host>` 派工、監看與 Failover | — | — | 已實測（冒煙） |
| **Windows 本機流程** | `local` 背景程序派工、監看與狀態追蹤 | — | — | 已實測（冒煙） |

---

## 快速開始（Quick Start）

`amm` 僅使用 Python 3.10+ 標準函式庫即可運作（選配 `PyYAML`），在 Windows、Linux 與 macOS 皆是一等公民。

### 1. 安裝

#### Windows（PowerShell + OpenSSH）

確認 Windows 已啟用內建 OpenSSH Client（可在 PowerShell 執行 `ssh -V` 檢查）：

```powershell
git clone https://github.com/365freegotw-tech/multi-agent-multimachine.git
cd multi-agent-multimachine
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
```

#### Linux ／ macOS

```bash
git clone https://github.com/365freegotw-tech/multi-agent-multimachine.git
cd multi-agent-multimachine
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

### 2. 主打範例：Windows 桌機當 Leader，加一台 Linux 主機當工人

假設你在 **Windows 桌機**使用 Claude Code（或 Codex / Gemini CLI）擔任總指揮，並透過 SSH 調度區域網路或遠端的 **Linux 主機**（例如在 `~/.ssh/config` 設定好免密金鑰登入的 `Host linux-worker` 與 `Host gpu-box`）：

**步驟一：在 Windows 專案目錄初始化 Leader 入口檔與設定**

```powershell
amm init --leader claude
# 若用 Codex 當總指揮：amm init --leader codex
# 若用 Gemini 當總指揮：amm init --leader gemini
# 若用 Grok 當總指揮：  amm init --leader grok
```

**步驟二：編輯 `amm.yaml` 配置本機與遠端 Linux 工人**

```yaml
leader: {name: lead, agent: claude}
workers:
  - {name: C1, agent: codex, host: local}
  - {name: C2, agent: codex, host: "ssh://linux-worker", workdir: "/srv/work/project"}
  - {name: G,  agent: gemini, host: "ssh://linux-worker", workdir: "/srv/work/project"}
  - {name: S,  agent: openai-compatible, host: "ssh://gpu-box", base_url: "http://127.0.0.1:11434/v1", model: "qwen3"}
failover: [C1, C2, G, S]
notify: {telegram: {token_env: AMM_TG_TOKEN, chat_env: AMM_TG_CHAT}}
```

**步驟三：派單前先 Ping 所有工人、派發工單並監看**

```powershell
# 1. 派單前先實測所有工人可用性與額度（不憑記憶猜測）
amm ping

# 2. 依 docs/TICKET-TEMPLATE.md 建立工單後，跨機派給 Linux 主機上的 C2
amm dispatch tickets/001-build-api.md --to C2

# 3. 監看執行狀態（超過 20 分鐘無新 log、額度用完或出現「待決定／待授權」即發送通知）
amm watch 001-build-api-C2 --stall-min 20

# 4. 或以確切 PID 等待完成（絕不使用 pgrep -f 迴圈）
amm wait 001-build-api-C2

# 5. 若 C2 額度用完，一鍵產生 001-build-api-r2-G.md 並改派給下一順位工人 G
amm failover 001-build-api-C2
```

**步驟四：本機模型工人（`S`）的總指揮審查閘門**

```powershell
# 派發小工單給本機模型工人 S（佇列同時只允許一張，完成自檢後狀態為 self_checked）
amm dispatch tickets/002-unit-test.json --to S --task-id 002-unit-test
amm wait 002-unit-test-S

# Leader 親自實測後核准（或 --reject 退回 / --cancel 暫停），解鎖下一張工單
amm review 002-unit-test --approve --notes "親自執行 pytest 通過，輸出符合規格"
```

---

## 安全說明（Security）

- **敏感 Token 一律使用環境變數**：`amm.yaml` 嚴禁硬編碼任何 API Key 或 Telegram Bot Token（若在設定檔寫入明文 `token`，設定驗證器會直接拒絕載入）。請透過環境變數設定，例如：
  - `AMM_TG_TOKEN` / `AMM_TG_CHAT`（Telegram 通知）
  - `OPENAI_API_KEY` / `XAI_API_KEY`（OpenAI 相容或 xAI API）
- **SSH 連線一律使用金鑰認證**：遠端派工預設啟用 `BatchMode=yes`，請在 `~/.ssh/config` 設定好 SSH Key 與主機別名，勿在工單或設定檔中寫入密碼與內網敏感資訊。
- **本機模型沙箱隔離**：`openai-compatible` 工人預設限制在指定的 `workdir` 內讀寫並限制最大工具呼叫次數（`max_tool_calls`）與輸出長度（`max_output_chars`）。
- 若發現安全性漏洞，請參閱 [SECURITY.md](SECURITY.md) 透過 GitHub Security Advisories 私密回報。

---

## 問題回報與參與貢獻（Issues & Contributing）

- **回報問題（Bug Report）**：若遇到任何跨平台、SSH 或各家 AI CLI 相容問題，請至 GitHub Issues 建立回報（請依 [Bug Report 範本](.github/ISSUE_TEMPLATE/bug_report.md) 附上作業系統、Leader 與工人種類、`amm` 版本及 log 片段）。
- **參與開發（Contributing）**：歡迎提交 Pull Request 新增更多 AI Adapter 或改善跨平台體驗！提交前請先閱讀 [CONTRIBUTING.md](CONTRIBUTING.md)，並確認通過 `pytest`、`ruff check` 與 `python3 scripts/privacy_scan.py`。

---

## 作者與授權（Author & License）

- **作者（Author）**：**keelungIT**
- **官方網站**：[https://keelungit.com/ai-multimachine/](https://keelungit.com/ai-multimachine/)
- **授權條款（License）**：[MIT License](LICENSE)
