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
# 模式 1：自動啟動 Cloudflare Quick Tunnel + 伺服器（自動把公開 HTTPS 網址寫進 QR Code）
.\scripts\start_demo.ps1 -Tunnel cloudflare

# 模式 2：純本機 / 區網熱點模式（不開反代）
.\scripts\start_demo.ps1 -Tunnel none

# 模式 3：100% 離線備援模式（強制使用本地靜態資源 + Ollama）
.\scripts\start_demo.ps1 -Tunnel none -Offline

# 模式 4：改用 ngrok 反代
.\scripts\start_demo.ps1 -Tunnel ngrok
```

> 腳本會自動在 `PATH`、`tools/`、專案根目錄與上層資料夾尋找 `cloudflared-windows-amd64.exe` / `cloudflared.exe` / `ngrok.exe`（皆已加入 `.gitignore`，不會誤推上 GitHub）。

## 專案文件

完整架構、狀態機、AI 探測器與開發排程請見 [`docs/初步規劃/`](docs/初步規劃/)：
- [01. 系統架構與技術棧](docs/初步規劃/01_architecture_and_tech_stack.md)
- [02. 遊戲流程與有限狀態機](docs/初步規劃/02_game_rules_and_state_machine.md)
- [03. AI 玩家管線與說謊探測器](docs/初步規劃/03_ai_agent_and_lie_detector.md)
- [04. 前端介面、API 協定與排程](docs/初步規劃/04_ui_ux_api_and_project_plan.md)
