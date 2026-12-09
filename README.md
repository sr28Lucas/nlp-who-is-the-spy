# 誰是臥底 × AI 玩家互動遊戲（nlp-who-is-the-spy）

1151「自然語言處理實務」期末專題：一款支援**真人手機掃碼參戰**、**AI 策略推理與擬人化偽裝**、**零資料洩漏雙模式說謊探測器**與**賽後投影幕揭曉**的純 Python 互動網頁系統。

## 系統特色

- **純 Python 單體架構**：FastAPI + WebSocket + Jinja2 + Tailwind CSS + SQLite，零 Node.js 建置流程。
- **雙 LLM 後端即時切換**：支援 **Google Gemini API**（雲端主力）與 **Ollama**（本地離線備援，預設 `qwen3.5:9b`），可將玩家模型與探測器／分析模型分開指派以節省免費 API 額度。
- **零洩漏說謊探測器**：嚴格分離探測器特徵與 Ground Truth，提供 `SpeechOnlyDetector`（真人與 AI 共用基準）與 `ThinkingAuditDetector`（AI 思考鏈表裡落差）雙模式消融對照。
- **教室現場友善**：內建主控台救場控制、手機斷線自動重連、以及離線熱點備援。

## 快速開始（開發環境）

### 1. 環境需求
- Python 3.12+
- [uv](https://docs.astral.sh/uv/) 套件管理工具
- （選配）本機 [Ollama](https://ollama.com/)（預設使用 `qwen3.5:9b`）或 Google Gemini API Key

### 2. 安裝依賴與設定環境變數

```bash
# 同步 Python 虛擬環境與依賴
uv sync

# 複製環境變數範本並填入設定（.env 已加入 .gitignore，切勿提交金鑰）
cp .env.example .env
```

### 3. 執行測試

```bash
uv run pytest
```

### 4. 啟動伺服器

```bash
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

> **Windows 瀏覽器注意**：雖然伺服器監聽 `0.0.0.0:8000` 以接受區網手機連線，但**本機瀏覽器請開啟 `http://127.0.0.1:8000`**（不可直接連 `0.0.0.0:8000`）。啟動時系統會自動背景預熱 Ollama 模型（`num_ctx=4096`、`keep_alive=30m`）。

## 現場 Demo 一鍵啟動與反代（推薦）

直接雙擊專案根目錄的 [`start_demo.bat`](start_demo.bat)，或在 PowerShell 執行：

```powershell
# 模式 1：自動選最穩反代（優先免安裝 localhost.run SSH 隧道，失敗自動切換 Cloudflare）
.\scripts\start_demo.ps1 -Tunnel auto

# 模式 2：指定 Cloudflare Quick Tunnel（含自動 DNS 檢查與降級備援）
.\scripts\start_demo.ps1 -Tunnel cloudflare

# 模式 3：純本機 / 區網熱點模式（不開反代）
.\scripts\start_demo.ps1 -Tunnel none

# 模式 4：100% 離線備援模式（強制使用本地靜態資源 + Ollama）
.\scripts\start_demo.ps1 -Tunnel none -Offline

# 模式 5：改用 ngrok 反代（需先綁定 authtoken）
.\scripts\start_demo.ps1 -Tunnel ngrok
```

> 腳本會自動在 `PATH`、`tools/`、專案根目錄與上層資料夾尋找 `cloudflared-windows-amd64.exe` / `cloudflared.exe` / `ngrok.exe`（皆已加入 `.gitignore`，不會誤推上 GitHub）。

## 專案文件導覽

### 1. 規格與架構說明（報告撰寫、架構圖與 Q&A 查閱）
完整呈現功能規格、原設計對照、系統架構與 AI 實作細節，見 [`docs/規格與架構/`](docs/規格與架構/)：
- [01. 功能規格與原始設計對照](docs/規格與架構/01_功能規格與原設計對照.md)（含作業要求對照與「現成工具 vs 自行實作」邊界）
- [02. 系統架構與核心實作](docs/規格與架構/02_系統架構與核心實作.md)（架構圖、9 階段狀態機、REST/WS 協定與 SQLite 8 表）
- [03. AI 管線與零洩漏測謊設計](docs/規格與架構/03_AI管線與零洩漏測謊設計.md)（4 階段思考管線、額度分流與消融實驗實測數據）
- [04. 開發踩雷與 Q&A 防禦手冊](docs/規格與架構/04_開發踩雷與Q&A防禦手冊.md)（8 大踩雷解法與 5 分鐘問答高頻提問應對）

### 2. 技術深潛（完整底層規格、數學公式與實機驗收）
記錄全部工程實作細節、7 處 LLM 呼叫規格、15 場消融逐場數據與多比例實機測試報告，見 [`docs/技術深潛/`](docs/技術深潛/)：
- [01. LLM 推論路由、提示詞工程與擬人化管線完整規格](docs/技術深潛/01_LLM推論路由與提示詞工程完整規格.md)（雙後端節流備援、Ollama `$ref` 內聯與動態 `num_ctx`、三段策略按鈕與 7 處 LLM 呼叫表）
- [02. 零洩漏說謊探測器數學模型與消融實驗完整報告](docs/技術深潛/02_零洩漏測謊數學與消融實驗完整報告.md)（非線性公式推導、配對區塊設計、15 場逐場原始表與 3 張高解析圖表）
- [03. 即時系統併發、安全防護與多代理實機驗證報告](docs/技術深潛/03_即時系統併發安全與多代理實機驗證報告.md)（狀態鎖、WS 重連防反轉、SQLite 遷移與 6 視窗比例 Playwright＋Subagent 實戰驗收）

### 3. 使用指南（零基礎保母級教學）
給組員與現場主持人一步一步照著點就能上手，見 [`docs/使用指南/`](docs/使用指南/)：
- [01. 零基礎安裝與環境設定](docs/使用指南/01_零基礎安裝與環境設定.md)（`uv`、Gemini／Ollama 設定、反代下載與紅字急診室）
- [02. 一鍵啟動與課堂 6 分鐘 Demo 操作劇本](docs/使用指南/02_一鍵啟動與課堂Demo操作劇本.md)（5 模式說明、上台檢查表與現場救命按鈕）
- [03. 跑實驗數據與匯出報告資料](docs/使用指南/03_跑實驗數據與匯出報告資料.md)（匯出對局 JSON、執行批次消融實驗與看懂 CSV/JSON）

### 4. 完整開發紀錄（對話歷程 × Git 提交溯源）
彙整本專案全部 7 輪開發／審計對話、架構演進決策、實驗與實機驗證歷程及 21 筆 Git 提交清冊，見 [`docs/開發紀錄.md`](docs/開發紀錄.md)。

### 5. 歷史留存：早期初步規劃
開工初期的設計藍圖原貌保留於 [`docs/初步規劃/`](docs/初步規劃/)。
