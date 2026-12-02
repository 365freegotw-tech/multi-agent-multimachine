# 安全性政策（Security Policy）

## 支援版本（Supported Versions）

目前最新主分支（`main`）與 `0.2.x` 版本持續接受安全性更新與修補。

| 版本 | 支援狀態 |
| :--- | :--- |
| `0.2.x` | 支援中 |
| `0.1.x` | 僅重大安全性修補 |

---

## 漏洞回報管道（Reporting a Vulnerability）

若你在 AI Multimachine（`amm`）中發現任何潛在的安全性問題（例如：本機模型沙箱目錄逃逸、遠端 SSH 命令注入、設定檔機密過濾繞過等）：

1. **請勿在公開的 GitHub Issues 中張貼漏洞細節。**
2. **請統一透過本儲存庫的 [GitHub Security Advisories](../../security/advisories/new)（Report a vulnerability）私密提交回報。**

### 回報內容建議包含

- 受影響的模組與檔案路徑（例如 `amm/process.py` 或 `amm/openai_worker.py`）。
- 最小可重現步驟（Proof of Concept）。
- 潛在影響範圍與建議修補方向。

我們在收到 GitHub Security Advisory 後會儘速確認並於私密分支完成修補與驗證，待修補發布後再公開致謝與揭露說明。
