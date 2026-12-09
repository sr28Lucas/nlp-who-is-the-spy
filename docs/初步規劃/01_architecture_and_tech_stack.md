# 01. 系統架構與完整技術棧規劃（誰是臥底 AI 互動遊戲）

## 專案總覽與課程對齊

本專案為「1151 自然語言處理實務」期末專題，目標是在 **6 天內（2026/12/08 – 2026/12/14）** 完成一套可供課堂現場 Demo 的「真人與 AI 混合遊玩《誰是臥底》」互動網頁系統，並同步產出可供簡報與書面報告使用的實驗數據。

### 評分權重對應策略

| 評分項目 | 比重 | 本系統架構對應重點 |
| :--- | :---: | :--- |
| 選題與動機 | 10% | 結合「真人＋AI 混合互動」與「思考鏈說謊偵測」，突破純 AI 對戰框架 |
| 應用完成度與 Demo | 25% | 4 真人＋2 AI 手機掃碼即玩、投影幕即時揭曉、離線備援與中控救場機制 |
| 系統架構與部署流程 | 25% | 單體純 Python 零建置架構、`uv` 一鍵啟動、雙 LLM 後端切換與明確模組分層 |
| 遇到的問題與解決方式 | 15% | 詳實記錄「隱藏狀態探測器改採思考鏈落差探測器」、AI 擬人化延遲、違規詞攔截等工程取捨 |
| 口頭報告與問答 | 10% | 預留背景批次對戰腳本產出客觀數據，支援現場 Q&A 技術細節說明 |
| Word 文件 | 15% | 本系列規劃書即為架構章節與部署流程之直接底稿 |

---

## 完整技術棧選型（零 Node.js 純 Python 單體架構）

考量開發時程僅剩 6 天、團隊主力語言為 Python，且後續將移交給 **Antigravity** 進行程式碼實作，本專案採用**純 Python 單體架構（Monolith）**：由 FastAPI 同時負責 REST API、WebSocket 即時推播與 Jinja2 HTML 頁面渲染，前端採原生 HTML/JS 搭配 Tailwind CSS，徹底免除前後端分離的 CORS、Webpack/Vite 建置與雙埠口部署風險。

| 層級 | 選用技術 / 套件 | 用途與選型理由 |
| :--- | :--- | :--- |
| 程式語言與套件管理 | **Python 3.12+** + **`uv`** | 極速依賴解析與虛擬環境管理，單一 `uv run` 指令即可啟動，方便撰寫部署教學 |
| 後端 Web 框架 | **FastAPI** + **Uvicorn** | 原生支援 `async/await` 與 **WebSocket**，效能高且內建 Pydantic 資料驗證，特別適合即時多人遊戲狀態同步 |
| 模板引擎 | **Jinja2** | 與 FastAPI 無縫整合，直接渲染玩家端、觀眾端、主控台、投影端四套 HTML 頁面 |
| 前端樣式 | **Tailwind CSS**（Play CDN + 本地離線備援檔） | 無需 Node.js 編譯，Antigravity 產出類 Kahoot 現代化 RWD 手機介面品質極高；將離線版 CSS/JS 存於 `static/vendor/` 確保斷網可用 |
| 前端互動邏輯 | **原生 Vanilla JS (ES6 Modules)** | 零框架學習門檻、無 build step，透過原生 `WebSocket` API 與後端雙向通訊 |
| 資料視覺化（投影端） | **Chart.js**（本地 `static/vendor/chart.umd.min.js`） | 用於賽後投影幕繪製說謊探測器趨勢、全班猜 AI 命中率與投票分布 |
| QR Code 生成 | **`qrcode[pil]`**（Python 後端生成） | 後端直接輸出 Base64 PNG 或 SVG 給投影幕與主控台，完全不依賴外部網路 API |
| 資料庫 | **SQLite** + **`aiosqlite`** | 單一本地檔案 `data/game.db`，免架設 DB Server，用於保存完整對局紀錄、AI `thinking` 軌跡與賽後復盤 |
| 本地 LLM 推論 | **Ollama**（透過 `httpx` 或 `ollama` 套件呼叫） | 離線模式備援與本機測試首選（建議模型：`gemma3:4b`、`qwen2.5:7b` 或 `deepseek-r1:7b`） |
| 雲端 LLM 推論 | **Google Gemini API**（`google-genai` SDK） | 現場有網路時的主力推論引擎（如 `gemini-2.5-flash`），速度快、繁體中文自然且具免費額度 |
| 環境變數管理 | **`pydantic-settings`** + **`.env`** | 集中管理 API Key、Ollama URL、預設模型、離線模式開關與伺服器埠口 |
| 對外連線（現場 Demo） | **Cloudflare Tunnel (`cloudflared`)** 或 **ngrok** | 單一埠口（`8000`）直接映射成 HTTPS 網址供全班手機掃碼；教室無外網時自動降級為筆電/手機熱點區網 IP（`http://192.168.x.x:8000`） |

---

## 系統整體架構

系統核心分為五大模組，所有真人玩家與 AI 玩家共用同一套遊戲狀態機（Game Engine）與輸入事件介面，確保「AI 與真人對外表現完全一致」。

```mermaid
%%{init: {'flowchart': {'padding': 20, 'nodeSpacing': 32, 'rankSpacing': 42, 'htmlLabels': true}}}%%
graph TD
    subgraph Clients["前端四端介面"]
        direction LR
        P["玩家手機端<br/>/player"]
        S["觀眾手機端<br/>/spectator"]
        H["主控台<br/>/host"]
        J["投影大螢幕<br/>/projector"]
    end

    subgraph Server["FastAPI 單體伺服器 (:8000)"]
        WS["WebSocket<br/>Connection Manager"]
        API["REST API 與<br/>Jinja2 頁面路由"]
        FSM["遊戲核心引擎<br/>Game Engine & FSM"]
        DB["SQLite 持久化層<br/>aiosqlite"]
    end

    subgraph AI_Core["AI 代理與分析核心"]
        AGENT["AI 玩家管線<br/>Belief / Plan / Speak"]
        LD["說謊探測器<br/>LieDetectorInterface"]
        ANALYZER["賽後復盤分析器<br/>Post-Game Analyzer"]
        BATCH["無頭批次對戰<br/>batch_sim.py"]
    end

    subgraph LLM_Backends["LLM 後端抽象層"]
        direction LR
        GEMINI["Google Gemini API<br/>雲端主力"]
        OLLAMA["Ollama Local<br/>離線備援"]
    end

    P <--> WS
    S <--> WS
    H <--> WS
    J <--> WS
    Clients --> API
    WS <--> FSM
    API <--> FSM
    FSM --> DB
    FSM <--> AGENT
    AGENT --> LD
    FSM --> ANALYZER
    BATCH --> FSM
    AGENT --> LLM_Backends
    LD --> LLM_Backends
    ANALYZER --> LLM_Backends
    LLM_Backends --> GEMINI
    LLM_Backends --> OLLAMA
```

---

## 關鍵架構決策說明（可直接用於期末報告）

### 1. 說謊探測器架構取捨：從「隱藏狀態向量」轉向「思考鏈與發言落差探測」

原提案構想直接讀取模型內部 Hidden States 訓練線性探針（Linear Probe），但在實際工程評估中存在三大限制：
1. **API 與推論引擎限制**：商用免費 API（Gemini）與常見本地推理管理層（Ollama）出於封裝設計，均不暴露底層 Transformer 各層的隱藏向量矩陣。
2. **硬體與時程限制**：6 天開發週期內需完成多人即時網頁、AI 代理與批次評測，若另行維護 PyTorch/HuggingFace 推論伺服器並蒐集標註資料訓練 Probe，風險過高且無獨立 GPU 教室環境難以穩定 Demo。
3. **本專案解決方案（雙軌零洩漏介面設計）**：
   - 我們定義統一抽象介面 `BaseLieDetector`，正式版採**無資料洩漏的雙模式探測器**：
     - **外部語意模式（Speech-Only，適用真人與 AI）**：僅比對「真實詞彙 vs 公開發言」的事實矛盾度與跨輪語意漂移，讓真人與 AI 在同一基準下對照。
     - **思考鏈審計模式（CoT-Audit，AI 進階對照）**：由獨立 Judge LLM 比對 AI 私有 `thinking_summary` 文字與 `public_speech` 的語意落差，**嚴格不讀取** Ground Truth 標籤（`strategy`、`deception_intent`），杜絕評測資料洩漏。
   - 由於介面完全解耦，未來若組員或後續版本取得 GPU 環境與 PyTorch 模型，只需新增 `HiddenStateProbeDetector` 類別即可無縫抽換並作為第三組實驗對照，不影響遊戲主程式。

### 2. 現場網路與離線備援策略

課堂 Demo 最常見的失敗原因是「教室 Wi-Fi 不穩」或「免費 Tunnel 斷線」，本系統設計三層連線方案：

| 優先級 | 方案 | 適用情境 | 設定方式 |
| :---: | :--- | :--- | :--- |
| 1（推薦） | **Cloudflare Quick Tunnel** (`cloudflared tunnel --url http://localhost:8000`) | 教室有外網，同學用自己 4G/5G 掃碼 | 免費、免帳號、無 ngrok 免費版跳轉警告頁、WebSocket 穩定 |
| 2 | **ngrok** (`ngrok http 8000`) | 已有 ngrok 帳號 | 注意免費版首次連線會出現「Visit Site」警告頁，需提前告知同學點選 |
| 3（離線備援） | **筆電/手機開 Wi-Fi 熱點 + 區網 IP** + **Ollama 本地模型** | 教室完全斷網或 API 額度耗盡 | `.env` 切換 `LLM_PROVIDER=ollama`、`PUBLIC_BASE_URL=http://<區網IP>:8000`，所有靜態資源已本地化，100% 離線可玩 |

---

## 環境設定檔規格

### `.env.example`

```env
# === 伺服器與連線設定 ===
APP_HOST=0.0.0.0
APP_PORT=8000
# 對外公開網址（供生成 QR Code，留空則自動偵測本機區網 IP）
PUBLIC_BASE_URL=http://localhost:8000
# 離線模式開關（true 時強制使用本地靜態資源與 Ollama）
OFFLINE_MODE=false

# === LLM 後端選擇 ("gemini" 或 "ollama") ===
LLM_PROVIDER=gemini
# 探測器與賽後分析專用後端（可與玩家模型分開設定）
ANALYZER_PROVIDER=gemini

# === Google Gemini API 設定 ===
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-2.5-flash

# === Ollama 本地模型設定 ===
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODEL=gemma3:4b

# === 資料庫設定 ===
DATABASE_PATH=data/game.db

# === 遊戲預設參數 ===
DEFAULT_SPEAK_TIMEOUT_SEC=45
DEFAULT_VOTE_TIMEOUT_SEC=30
DEFAULT_AI_MIN_DELAY_SEC=3.5
DEFAULT_AI_MAX_DELAY_SEC=8.0
```

### `pyproject.toml` 核心依賴清單（供 `uv` 管理）

```toml
[project]
name = "nlp-who-is-the-spy"
version = "0.1.0"
description = "誰是臥底 AI 玩家互動遊戲與思考鏈說謊探測系統"
requires-python = ">=3.12"
dependencies = [
    "fastapi>=0.115.0",
    "uvicorn[standard]>=0.32.0",
    "jinja2>=3.1.4",
    "pydantic>=2.9.0",
    "pydantic-settings>=2.6.0",
    "aiosqlite>=0.20.0",
    "httpx>=0.27.0",
    "google-genai>=1.0.0",
    "qrcode[pil]>=8.0",
    "python-multipart>=0.0.12",
]

[dependency-groups]
dev = [
    "pytest>=8.3.0",
    "pytest-asyncio>=0.24.0",
    "ruff>=0.7.0",
]
```
