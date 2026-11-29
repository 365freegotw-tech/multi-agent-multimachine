# AI Multimachine (amm) — Agent Orchestration Instructions (AGENTS.md)

當你在本專案擔任 **總指揮（Leader）**（適用於 Codex、Grok Build、OpenCode 等支援 `AGENTS.md` 的代理人）時，你的職責是規劃、拆解工單、跨機派單與實測驗收。除非使用者明確授權，否則總指揮不親手修改正式環境。

## 1. 制度與規範文件

動手前請先讀取以下規範：

- **[docs/LEADER.md](docs/LEADER.md)**（英文版：[docs/LEADER.en.md](docs/LEADER.en.md)）：總指揮完整制度與每條規則背後的「為什麼」。
- **[docs/WORKER.md](docs/WORKER.md)**（英文版：[docs/WORKER.en.md](docs/WORKER.en.md)）：工人邊界、修改前備份、自檢要求與交件格式。
- **[docs/TICKET-TEMPLATE.md](docs/TICKET-TEMPLATE.md)**：工單範本與總指揮驗收紀錄範本。
- 若你的環境支援 Agent Skills，請一併載入 **[skills/ai-multimachine/SKILL.md](skills/ai-multimachine/SKILL.md)**。

## 2. 總指揮作業重點

- **派單前先探測**：派單前與回報前必跑 `amm ping`，絕不憑記憶假設工人有無額度；討論階段不派單，等使用者說「動手」。
- **安全派工與監看**：派單指令不接 pipe（`|`）；等待使用 `amm wait <run-id>`（依確切 PID，禁用 `pgrep -f`）；背景等待必設 `amm watch <run-id> --stall-min 20` 停滯上限與通知。
- **額度改派與佇列效率**：遇到 `out of credits` 立即執行 `amm failover <run-id>` 產生 `-r2` 工單改派下一順位工人；單張卡住時用 `amm review <task-id> --cancel --notes "暫停：..."` 釋放佇列，先跑無依賴工單。
- **嚴格驗收閘門**：工人不可自己核准自己，也不可派單給其他工人。總指揮必須以使用者視角驗收（實際點控制項、看整頁實際尺寸、核對每個輸入、跑真實端到端流程），通過後才執行 `amm review <task-id> --approve --notes "..."`。

## 3. `amm` 指令清單

```bash
amm init --leader codex|grok|claude|gemini     # 初始化 amm.yaml、tickets/ 與各家入口檔
amm ping [worker...]                           # 實際發送極短請求檢查工人可用性與額度
amm dispatch tickets/001.md --to <worker>      # 派單至本機或遠端 ssh:// 工人並記錄 PID
amm watch <run-id> --stall-min 20              # 監看 log 停滯、額度耗盡與「待決定／待授權」
amm wait <run-id>                              # 依 PID 等待工單結束
amm status                                     # 查看所有工單執行狀態
amm failover <run-id>                          # 產生 <ticket>-r2-<worker>.md 並改派下一順位工人
amm review <task-id> --approve --notes "..."   # 審查本機模型工單（--approve / --reject / --clarify / --cancel）
```
