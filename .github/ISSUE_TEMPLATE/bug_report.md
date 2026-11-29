---
name: Bug Report（問題回報）
about: 回報 AI Multimachine (amm) 的跨平台、SSH 派工或各家 AI CLI 相容問題
title: "[Bug] 簡述問題現象"
labels: bug
assignees: ''
---

## 1. 環境資訊（Environment）

- **作業系統（OS）**：（例如：Windows 11 23H2 PowerShell 7 / Ubuntu 24.04 / macOS 15）
- **Leader 種類**：（例如：`claude` / `codex` / `gemini` / `grok`）
- **工人（Worker）種類與連線方式**：（例如：`codex @ ssh://linux-worker` / `openai-compatible (Ollama) @ local`）
- **`amm` 版本與 Python 版本**：（請附上 commit hash 或版號，以及 `python --version`）

## 2. 重現步驟（Steps to Reproduce）

1. 設定的 `amm.yaml` 結構（**請先移除任何敏感路徑或私人主機名稱**）：
   ```yaml
   leader: {name: lead, agent: claude}
   workers:
     - {name: C1, agent: codex, host: local}
   ```
2. 執行的指令：
   ```bash
   amm dispatch tickets/001.md --to C1
   ```
3. 發生的錯誤現象：

## 3. 預期行為（Expected Behavior）

簡述預期應該發生的正常結果。

## 4. Log 片段與錯誤輸出（Log Snippets）

請附上終端機錯誤輸出、`.amm/runs/<run-id>.json` 或工人 log 檔（`<worker>-<ticket>.log`）的關鍵片段（**請確認已去除個資與 Token**）：

```text
請貼上 log 片段...
```
