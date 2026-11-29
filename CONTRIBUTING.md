# 參與貢獻指南（Contributing to AI Multimachine）

感謝你對 **AI Multimachine (`amm`)** 的關注與貢獻！無論是回報跨平台問題、補充實測過的 AI CLI Adapter（如 Grok Build、OpenCode 等），或是改善跨主機派工流程，我們都非常歡迎。

---

## 1. 開發環境設定（Development Setup）

本專案核心要求 **Python 3.10+**，並維持零外部必填相依套件（僅選配 `PyYAML` 與開發測試工具 `pytest`、`ruff`）。

```bash
python3 -m venv .venv
source .venv/bin/activate  # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -e .
pip install pytest ruff
```

---

## 2. 提交 Pull Request 前的必跑檢查

在開啟 Pull Request 之前，請務必於專案根目錄執行以下三項檢查並確保全數通過：

1. **單元與整合測試（Unit & Integration Tests）**
   ```bash
   pytest -q
   ```
2. **程式碼風格與靜態檢查（Linter）**
   ```bash
   ruff check .
   ```
3. **隱私與機密掃描（Privacy & Secret Scan）**
   ```bash
   python3 scripts/privacy_scan.py
   ```
   > **注意**：提交的程式碼、測試與文件中，嚴禁包含任何真實私有主機名稱、內網／Tailscale IP（如 `100.x.x.x`）、電子郵件地址或任何明文 API Key / Token。

---

## 3. 新增或修改 AI Adapter 的原則

- **跨平台相容**：所有本機程序啟動皆須相容 POSIX（`start_new_session=True`）與 Windows（`CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS`）。
- **精確 PID 追蹤**：禁止使用 `pgrep -f` 迴圈等待背景程序。
- **可自訂指令與參數**：Adapter 應支援從 `amm.yaml` 的 `command` 與 `args` 覆寫預設 CLI 呼叫方式。
- **隨附測試**：新增功能或修正 Bug 時，請在 `tests/test_amm.py` 補上對應的自動化測試。
