# AI Multimachine (`amm`)

**一個 AI 不夠用？讓多個 AI 分工，你只收一次成果。**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE) [![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](pyproject.toml) [![Release](https://img.shields.io/github/v/release/365freegotw-tech/multi-agent-multimachine)](https://github.com/365freegotw-tech/multi-agent-multimachine/releases/latest) [![Platforms](https://img.shields.io/badge/Platforms-Windows%20%7C%20Linux%20%7C%20macOS-555.svg)](#手動安裝)

[English](README.en.md) · [官網](https://keelungit.com/ai-multimachine/) · [回報問題](https://github.com/365freegotw-tech/multi-agent-multimachine/issues)

你是 **Boss（主人）**：只要對 **AI leader** 交代一次，它就能把工作分給各台電腦上的**常駐 AI 助手（AI agent）**，實際檢查後再向你交件。常駐 AI 助手可以是 Claude、Codex、Gemini，也可以是裝在自己電腦上的**地端開源 AI**。一台電腦就能開始，有多台電腦時再用 SSH 分工。

## 為什麼要用它

| 以前 | 現在 |
| --- | --- |
| 幾件事輪流交給同一個 AI，逐件等。 | 互不影響的工作分給不同常駐 AI 助手，同時進行。 |
| 一個 AI 的量用完，要等或換視窗重講。 | AI leader 依設定換另一位接手，保留原工作說明；接手前仍需確認已有檔案可取得。 |
| 在多個 AI 視窗轉貼需求、追進度、自己逐份檢查。 | 只交代 AI leader 一次；它實際檢查、不合格先退回，再彙整成果。 |
| 自己調配各家 AI 的可用量，簡單工作也消耗雲端額度。 | AI leader 分配合適的常駐 AI 助手；簡單工作可交給地端開源 AI。 |
| 切到另一台電腦、搬檔案、找工具。 | 讓有資源的機器直接做事；全程用本機 AI 處理時，資料可留在自己的機器。 |

以下「同一工具多分身」指同一帳號、同一台電腦的情境；各工具能力可能不同。

| 比較項目 | 只用一個 AI | 同一工具多分身 | AI Multimachine |
| --- | --- | --- | --- |
| 可用量 | 一個帳號的可用量 | 共用同一帳號的可用量 | 各常駐 AI 助手可用自己的帳號與可用量 |
| 跨機器 | 在目前視窗操作 | 在同一台電腦運作 | 可分到已設定的多台電腦 |
| 混用不同 AI | 只用目前選的 AI | 依工具提供的選項 | 可混搭不同廠牌與地端開源 AI |
| 用量耗盡 | 自己等待或換 AI | 共用帳號者可能一起受影響 | AI leader 依設定選下一位，保留工作說明 |
| 完成檢查 | 由你檢查 | 依工具安排，最後由你確認 | AI leader 實際檢查後回報 Boss |

## 運作方式

```mermaid
flowchart TD
    B["Boss（主人）<br/>交代目標、看最後成果"] --> L["AI leader<br/>規劃、分配、實際檢查"]
    L --> A["常駐 AI 助手 A<br/>自己的電腦"]
    L --> C["常駐 AI 助手 B<br/>網站主機"]
    L --> D["常駐 AI 助手 C<br/>運算工作站"]
    A --> L
    C --> L
    D --> L
    L --> B
```

### 一天的實際樣子

早上，Boss 一次交代修程式、改網頁、整理資料三件互不影響的事。AI leader 寫下工作清單，分給不同機器上的常駐 AI 助手。途中一位的用量耗盡，AI leader 依規則改派；接手者先看原說明與可取得的成果。每位交件後，AI leader 實際檢查，不合格先退回，最後一次向 Boss 回報成果與未解事項。

## 安裝

### 交給你的 AI 安裝

把這段話貼給能操作電腦的 Claude、Codex 或 Gemini：

```text
請到 https://github.com/365freegotw-tech/multi-agent-multimachine 照 README 安裝 AI Multimachine，並設定你自己當 AI leader。請確認各台機器、AI 帳號、接手順序和連線，試跑後回報結果；跨機接手前先確認下一位能取得已有檔案。
```

工具不會自動搬檔案，也不會增加帳號原有的可用量或訂閱權益。地端開源 AI 需自備電腦與用電；若要交給雲端 AI 檢查資料，請先決定可分享的範圍。

### 手動安裝

準備 Git、Python 3.10+ 與要使用的 AI CLI。核心使用 Python 標準函式庫；PyYAML 為選配。Windows 跨機使用前，先以 `ssh -V` 確認 OpenSSH Client 可用。

**Windows（PowerShell）**

```powershell
git clone https://github.com/365freegotw-tech/multi-agent-multimachine.git
cd multi-agent-multimachine
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
```

**Linux／macOS**

```bash
git clone https://github.com/365freegotw-tech/multi-agent-multimachine.git
cd multi-agent-multimachine
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

在要分工的專案目錄初始化 AI leader；`claude` 可換成 `codex`、`gemini` 或 `grok`：

```bash
amm init --leader claude
```

接著編輯產生的 `amm.yaml`。以下主機別名與目錄只是範例；SSH 遠端先設定金鑰認證，並確認接手者能取得工作檔案。

```yaml
leader: {name: lead, agent: claude}
workers:
  - {name: C1, agent: codex, host: local}
  - {name: C2, agent: codex, host: "ssh://example-host", workdir: "/workspace/project"}
  - {name: S, agent: openai-compatible, host: local, workdir: "/workspace/local-ai", base_url: "http://localhost:8080/v1", model: "your-model"}
failover: [C1, C2, S]
```

```bash
amm ping
```

`amm ping` 會實際探測可用性。確認後，依[工單範本](docs/TICKET-TEMPLATE.md)建立工作，再用 `amm dispatch tickets/example.md --to C1` 派發。`amm watch <run-id> --stall-min 20` 偵測停滯、用量耗盡與待決定訊息並通知；監看程式**不會直接改派**。AI leader 確認後執行 `amm failover <run-id>`，產生接續工單並派給下一位。通知管道與進階設定請見 [AI leader 規範](docs/LEADER.md)。

### 連接 OpenAI 相容遠端端點

`agent: openai-compatible` 除了本機推論服務，也可連接需要 Bearer 金鑰驗證的遠端 OpenAI 相容端點。金鑰必須放在環境變數，在 `amm.yaml` 中只填變數名稱 `api_key_env`（設定檔內禁止直接寫入明文 `api_key` 或 `token`）：

```yaml
leader: {name: lead, agent: claude}
workers:
  - {name: remote, agent: openai-compatible, host: local, base_url: "https://api.example.com/v1", model: "your-model", api_key_env: "AMM_OPENAI_API_KEY"}
failover: []
```

在執行 `amm` 前設定環境變數（Linux／macOS 用 `export AMM_OPENAI_API_KEY="<你的金鑰>"`，Windows PowerShell 用 `$env:AMM_OPENAI_API_KEY = "<你的金鑰>"`），接著測試與派工：

```bash
amm ping remote
amm dispatch tickets/example.md --to remote --task-id t1 --task-type summarize
```

- `amm ping` 與 `amm dispatch` 會自動帶上 `Authorization: Bearer <環境變數值>` 標頭。
- 派工可用 `--task-type`（或在 JSON／Markdown 工單填 `task_type`）傳遞 `X-Task-Type` 標頭，方便遠端閘道統計任務分類；`amm ping` 固定送出 `X-Task-Type: other`。
- `openai-compatible` 呼叫 `/chat/completions` 時使用 SSE 串流（`stream: true`）接收並組裝結果，也相容一般 JSON 回應；純文字任務可在 JSON 工單加上 `"tools": false` 以省略工具定義。

## 支援的 AI

| AI 種類 | 可負責什麼 | 目前狀態 |
| --- | --- | --- |
| Claude Code | AI leader／常駐 AI 助手 | 基本流程已測通 |
| Codex | AI leader／常駐 AI 助手 | 基本流程已測通 |
| Gemini／Antigravity | AI leader／常駐 AI 助手 | 基本流程已測通 |
| Grok Build／OpenCode | AI leader／常駐 AI 助手 | 尚未實測，歡迎回報 |
| 地端開源 AI 與遠端端點（OpenAI 相容 API，例如 llama.cpp、Bearer 驗證端點） | 常駐 AI 助手；先自行檢查，再由 AI leader 檢查 | 已實測（Linux） |
| Windows 與遠端主機上的地端 AI | 常駐 AI 助手 | 歡迎回報 |

## 安全設計

- 常駐 AI 助手不能自己核准自己。地端開源 AI 自檢通過後停在 `self_checked`，由 AI leader 實測並執行 `amm review <task-id> --approve --notes "實測結果"` 才能放行下一件工作。
- 地端開源 AI 的檔案工具預設只能在指定的 `workdir` 讀寫。`run_command` 與自檢命令也受 Linux Landlock 限制，不能寫到指定目錄外；Landlock 不可用時拒絕執行命令。目前這種命令隔離需要 Linux。
- 設定檔中的憑證須用環境變數；SSH 遠端派工使用金鑰認證與 `BatchMode=yes`。安全問題請依 [SECURITY.md](SECURITY.md) 私密回報。

## 常見問題

**已經有 AI 聊天機器人，為什麼還要裝？** 只有一件事要問時，原本的聊天工具就方便。有多件工作、多個 AI 帳號或多台電腦時，AI leader 可分派、檢查後統一回報。

**Boss、AI leader、常駐 AI 助手各做什麼？** Boss 交代目標並確認最後成果；AI leader 規劃、分配、實際檢查；常駐 AI 助手執行、自檢並交件。

**地端開源 AI 可以加入嗎？** 可以。它適合規格清楚的工作；自檢後仍要由 AI leader 實際檢查。全程在自己的機器上處理時，資料可留在本機。

**一個 AI 的量用完會怎樣？** `amm watch` 可偵測並通知；AI leader 依設定執行改派。原工作說明會保留，已有檔案須事先安排讓接手者取得。

**要幾台電腦？AI leader 一定用 Claude 嗎？** 一台就能開始；AI leader 可用 Claude、Codex 或 Gemini。Grok 尚未實測。

**免費嗎？** AI Multimachine 以 MIT 授權免費開源。雲端 AI 的訂閱或使用費另計；地端開源 AI 仍需電腦與用電。

## 貢獻與回報問題

遇到問題請開 [GitHub Issue](https://github.com/365freegotw-tech/multi-agent-multimachine/issues)，附作業系統、AI leader 與常駐 AI 助手種類、`amm --version` 及相關錯誤訊息。歡迎改善文件或提交 Pull Request；先看 [CONTRIBUTING.md](CONTRIBUTING.md)，並執行 `pytest`、`ruff check`、`python3 scripts/privacy_scan.py`。

## License

由 [keelungIT](https://keelungit.com/ai-multimachine/) 以 [MIT License](LICENSE) 公開。版本紀錄見 [CHANGELOG.md](CHANGELOG.md)。
