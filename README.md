# 誰是臥底 × AI 玩家（nlp-who-is-the-spy）

1151「自然語言處理實務」期末專題。

真人用手機加入，和 AI 玩家一起玩「誰是臥底」。AI 要從別人的描述推理自己是不是臥底，必要時偽裝。遊戲結束後，全班猜誰是 AI，投影幕公開每位 AI 的內心想法和說謊探測器的分數。

## 功能

| 模組 | 內容 |
|---|---|
| 遊戲流程 | 9 個階段的狀態機。3–12 人，1–4 位臥底。含平票 PK、臥底猜詞翻盤、遊戲後全班猜 AI。 |
| 畫面 | 手機玩家、觀眾、主持人主控台、投影大螢幕，共 4 種。手機掃 QR Code 加入，斷線後可回到原座位。投影幕在遊戲中顯示 3D 圓桌（three.js），網址加 `?stage=2d` 改回 2D 清單，加 `?q=low` 降低畫質給效能較弱的電腦。每頁可切換米白／夜色；玩家名字旁顯示和 3D 座位相同的動物頭像。`/static/probe_replay/` 是 probe 實驗的離線重播頁。 |
| AI 玩家 | 每次發言由 LLM 回傳結構化決策（策略、內心想法、3–5 句候選）。程式過濾洩漏詞和重複句後送出。說謊積極度分 3 段：0.2、0.55、0.9。 |
| LLM 後端 | Google Gemini API，或本機 Ollama（預設 `qwen3.5:9b`）。可在主控台切換，玩家和評審可用不同模型。 |
| 說謊探測器 | 用 LLM 評審為每句發言打分數（0–100）。Speech-Only 只讀發言，真人和 AI 都適用；CoT-Audit 另外讀 AI 的內心想法，只適用 AI。 |
| 資料 | SQLite 儲存對局、發言和分數。可匯出單局 JSON。 |

技術：FastAPI、WebSocket、Jinja2、Tailwind CSS、Chart.js、SQLite（aiosqlite）、Pydantic v2，用 uv 管理套件。

## 目前限制

- 遊戲中的說謊探測器讀的是文字。讀 hidden states 的 probe 目前只在離線實驗評估（Gemma 4 12B，110 場自我對局），還沒有接進即時遊戲，結果見[技術深潛 04](docs/技術深潛/04_隱藏狀態探針實驗.md)。
- 消融實驗共 15 場（`qwen3.5:9b`），243 句 AI 發言中只有 12 句被標為說謊。
- 實驗的標準答案取自 AI 自己輸出的 `strategy`。CoT-Audit 讀的內心想法和 `strategy` 出自同一次輸出，所以 CoT-Audit 的 AUROC（0.966）可能高估實際的偵測能力。
- 玩家和評審使用同一個模型。
- 實驗原始資料 `data/batch_results_full.csv` 未納入 repo，報告中的數字目前無法從 repo 重算。

## 快速開始

需要 Python 3.12 以上和 [uv](https://docs.astral.sh/uv/)。使用 Ollama 時，另外安裝 [Ollama](https://ollama.com/) 並下載模型。

```bash
uv sync                 # 安裝套件
cp .env.example .env    # 填入 Gemini API 金鑰，或改用 Ollama
uv run pytest           # 執行測試（36 項）
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

`.env` 已列在 `.gitignore`，不要提交金鑰。

本機瀏覽器請開 `http://127.0.0.1:8000`，不要開 `0.0.0.0:8000`。

## 課堂 Demo

Windows 可直接執行 `start_demo.bat`，或在 PowerShell 指定模式：

```powershell
.\scripts\start_demo.ps1 -Tunnel auto           # 自動選外網隧道（先試 localhost.run，失敗改用 Cloudflare）
.\scripts\start_demo.ps1 -Tunnel cloudflare     # 指定 Cloudflare Quick Tunnel
.\scripts\start_demo.ps1 -Tunnel ngrok          # 指定 ngrok（需先設定 authtoken）
.\scripts\start_demo.ps1 -Tunnel none           # 不開隧道，只在區網使用
.\scripts\start_demo.ps1 -Tunnel none -Offline  # 離線：前端用本機資源，模型用 Ollama
```

腳本會在 `PATH`、`tools/`、專案根目錄和上層資料夾尋找 `cloudflared` 或 `ngrok` 執行檔。

## 專案結構

```text
app/
  core/       遊戲引擎、房間管理、發言檢查、WebSocket 連線管理
  ai/         AI 玩家、提示詞、說謊探測器、賽後分析、LLM 後端路由
  api/        網頁路由、REST API、WebSocket
  models/     資料結構（Pydantic）與 SQLite
  static/     前端 JS 與離線用的 Tailwind、Chart.js
  templates/  頁面模板
scripts/      Demo 啟動、批次模擬、實驗圖表
tests/        pytest 測試
docs/         設計與使用文件
```

## 文件

| 文件 | 回答的問題 |
|---|---|
| [規格與架構 01](docs/規格與架構/01_功能規格與原設計對照.md) | 做了哪些功能？和原始設計差在哪？ |
| [規格與架構 02](docs/規格與架構/02_系統架構與核心實作.md) | 系統怎麼組成？狀態機、API、資料表怎麼設計？ |
| [規格與架構 03](docs/規格與架構/03_AI管線與說謊探測器設計.md) | AI 怎麼決定發言？探測器怎麼打分數？ |
| [規格與架構 04](docs/規格與架構/04_開發問題與常見提問.md) | 開發時遇到哪些問題？常見提問怎麼回答？ |
| [技術深潛 01](docs/技術深潛/01_LLM呼叫路由與提示詞.md) | 每一次 LLM 呼叫的輸入、輸出和備援規則是什麼？ |
| [技術深潛 02](docs/技術深潛/02_探測器公式與消融實驗.md) | 探測器的公式和 15 場實驗的逐場結果。 |
| [技術深潛 03](docs/技術深潛/03_即時同步與併發測試.md) | 多人同時操作時，怎麼避免狀態出錯？怎麼測試？ |
| [技術深潛 04](docs/技術深潛/04_隱藏狀態探針實驗.md) | 只看模型內部的 hidden states，能不能分辨偽裝？和文字評審比如何？ |
| [使用指南 01](docs/使用指南/01_安裝與環境設定.md) | 怎麼安裝和設定環境？ |
| [使用指南 02](docs/使用指南/02_啟動與課堂Demo流程.md) | 上課當天怎麼啟動和操作？ |
| [使用指南 03](docs/使用指南/03_跑實驗與匯出資料.md) | 怎麼跑批次實驗和匯出資料？ |
| [開發紀錄](docs/開發紀錄.md) | 每次修改做了什麼、為什麼這樣決定？ |
| [初步規劃](docs/初步規劃/) | 開工前的原始設計（保留原貌）。 |
