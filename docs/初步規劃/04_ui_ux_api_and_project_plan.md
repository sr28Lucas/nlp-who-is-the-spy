# 04. 前端介面設計、API 協定、專案目錄結構與 6 天開發排程

本文件提供前端四個介面的畫面規劃、前後端 REST/WebSocket 契約、SQLite 資料表結構、完整資料夾藍圖，以及可直接交給 **Antigravity** 逐步執行的 6 天開發路線圖。

---

## 前端四端頁面設計規格（Jinja2 + Tailwind CSS + Vanilla JS）

所有手機端頁面採 **Mobile-First RWD** 設計，風格參考 Kahoot 的高對比卡片與清晰狀態回饋；投影幕採 **16:9 大字體深色主題**，確保教室最後一排也能看清楚。

### 1. 加入入口頁（`/`）
- **版面配置**：居中品牌標題《誰是臥底 × AI》、房間碼輸入欄（掃碼時透過 URL `?room=K7M2` 自動帶入並鎖定）、暱稱輸入框、角色切換按鈕（「加入遊戲（玩家）」／「進入觀戰（觀眾）」）、大尺寸「進入房間」按鈕。
- **自動重連提示**：若 `localStorage` 偵測到未結束的房間 session，顯示「偵測到進行中的對局，點擊快速返回」。

### 2. 玩家手機端（`/room/{code}/player`）
- **頂部狀態列**：房間碼、目前回合數（如 `第 2 輪`）、右上角「我的詞彙」卡片（預設顯示如 `牛奶`，點擊可模糊遮罩防旁邊同學偷看）。
- **準備大廳視圖（`LOBBY`）**：顯示已加入的玩家頭像格（如 `4 / 6 人`），等待主持人開局。
- **遊戲主畫面（`SPEAKING` / `VOTING`）**：
  - **發言時間軸（可捲動）**：依回合分組顯示氣泡卡片；當前正在發言的玩家卡片加上**亮色邊框高光＋動態脈衝點＋剩餘秒數**；若輪到某人且正在打字，底部顯示「玩家 X 輸入中...」。
  - **底部操作區（依狀態動態切換）**：
    - 輪到自己發言：輸入框解鎖＋字數提示＋「送出描述」按鈕（含即時違規詞檢查警告）。
    - 非自己發言：輸入框反灰鎖定，顯示「等待 `{nickname}` 發言中...」。
    - 投票階段：彈出存活玩家卡片按鈕（點選即確認投票，投完後顯示「已投票，等待其他人...」）。
    - 猜詞翻盤階段（僅出局臥底可見）：全螢幕彈窗「最後翻盤機會！請猜測平民的詞彙」＋倒數 20 秒。
- **賽後猜 AI 視圖（`POST_GAME_GUESS_AI`）**：顯示所有其他玩家卡片，標示「請選出你認為是 AI 的 2 位玩家」並送出。

### 3. 觀眾手機端（`/room/{code}/spectator`）
- **頂部狀態列**：標示「觀眾模式」徽章＋當前回合與存活人數。
- **即時發言牆**：同步顯示場上所有玩家發言與淘汰結果（不顯示雙方詞彙，避免觀眾洩漏或劇透）。
- **互動猜 AI 面板**：
  - 遊戲進行中：每輪開放勾選「目前最懷疑誰是 AI」，系統記錄觀眾的即時直覺。
  - 遊戲結束後（`POST_GAME_GUESS_AI`）：與真人玩家同步參與「全班投票：哪兩位是 AI？」，揭曉時在自己手機上顯示「你猜中了 X / 2 位 AI！」。

### 4. 主控台（`/room/{code}/host`）與投影大螢幕（`/room/{code}/projector`）

建議拆成兩個網址：主持人用筆電開 `/host`（隱藏操作列與設定），教室投影幕開 `/projector`（純淨視覺展示），也可在 `/host` 一鍵點開投影頁。

- **主控台 `/host` 核心控制項**：
  - 房間建立與參數面板：詞庫下拉選單（內建 20+ 組高質量繁中詞彙，如 牛奶/豆漿、麥當勞/肯德基、貓/狗、手搖飲/咖啡、捷運/高鐵，並支援手動自訂）、總人數、AI 數量、臥底數量、陣營模式（隨機／保證 AI 含臥底）、**AI 說謊積極度滑桿（0–100%）**、發言秒數、翻盤開關。
  - 遊戲中控（Demo 救場區）：「開始遊戲」、「強制跳過目前發言者」、「強制結算投票」、「開始全班猜 AI」、「揭曉答案」、「再開一局」。
  - 主持人上帝視角監控區（僅 `/host` 可見）：即時查看誰是 AI、雙方詞彙、AI 剛剛產生的最新 `thinking` 與探測器分數，方便主持人口播帶氣氛。
- **投影大螢幕 `/projector` 視圖**：
  - **大廳模式**：左側超大 QR Code＋4 碼房間碼，右側即時跳出加入的玩家頭像牆與觀眾計數。
  - **遊戲進行模式**：大字體即時發言流、當前發言者高光、投票即時進度條。
  - **賽後揭曉模式（對齊提案示意圖）**：
    1. **身分翻牌列**：6 張玩家卡片並排，揭曉「真人 / AI」與「平民 / 臥底」徽章，並附上全班猜 AI 的得票率長條圖（Chart.js）。
    2. **AI 逐輪內心想法區**：可切換不同 AI 玩家與回合頁籤，清楚展示「第 N 輪：聽到什麼 → 內心推理 → 決定說的話」。
    3. **說謊探測器燈號列**：6 顆大尺寸紅/黃/綠圓燈對應各輪或各玩家分數（低／中／高），點擊可展開三維度分數與探測器評語。

---

## REST API 與 WebSocket 通訊協定

### REST API 端點

| 方法 | 路徑 | 用途 |
| :---: | :--- | :--- |
| `GET` | `/` | 加入入口頁（支援 `?room=CODE`） |
| `GET` | `/room/{code}/player` | 玩家手機頁面 |
| `GET` | `/room/{code}/spectator` | 觀眾手機頁面 |
| `GET` | `/room/{code}/host` | 主持人主控台頁面 |
| `GET` | `/room/{code}/projector` | 教室投影大螢幕頁面 |
| `POST` | `/api/rooms` | 建立新房間，回傳 `room_code`、`host_token`、`projector_token`、`qr_base64` |
| `POST` | `/api/rooms/{code}/join` | 玩家或觀眾加入房間，回傳 `player_id`、`session_token`、`role` |
| `GET` | `/api/words` | 取得內建詞庫列表 |
| `GET` | `/api/rooms/{code}/analysis` | 取得賽後完整揭曉與復盤 JSON（僅在 `ANALYSIS_REVEAL` 階段回傳敏感資訊，或由 `host_token` 驗證存取） |

### 權限隔離與防偷看機制
- `/room/{code}/host` 與對應 WebSocket **強制驗證 `host_token`**（由建房時產生並存於主持人瀏覽器 `localStorage`），未攜帶或無效 Token 一律拒絕連線，避免同學直接改網址進入上帝視角。
- `/room/{code}/projector` 透過 `projector_token` 連線（主控台一鍵開啟時自動帶入），且在 `ANALYSIS_REVEAL` 階段之前，後端**絕不向投影端下發** `is_ai`、詞彙或 `thinking` 敏感資料。
- 支援在主控台動態覆寫對外 `public_base_url`（或自動偵測當前存取網域），方便每次啟動 Cloudflare Quick Tunnel 取得隨機網址時免重啟即時重繪 QR Code。

### WebSocket 連線與事件規格

連線網址：`ws://{host}/ws/{room_code}?token={session_token|host_token|projector_token}&client_type={player|spectator|host|projector}`

**Client → Server 事件（`{"type": "...", "payload": {...}}`）**

| 事件 `type` | 觸發端 | Payload 欄位 | 說明 |
| :--- | :--- | :--- | :--- |
| `SUBMIT_SPEECH` | Player | `{"content": "冰的熱的都可以喝"}` | 送出本輪發言 |
| `SUBMIT_VOTE` | Player | `{"target_id": "p_3"}` | 送出淘汰投票 |
| `SUBMIT_GUESS_WORD` | Player | `{"guess": "鮮奶"}` | 出局臥底送出翻盤猜詞 |
| `SUBMIT_AI_GUESS` | Player / Spectator | `{"suspected_ai_ids": ["p_4", "p_6"], "round_num": 2, "is_final": false}` | 觀眾每輪即時標記或全班賽後投票猜誰是 AI |
| `HOST_UPDATE_CONFIG` | Host | `{ai_count, deception_level, word_pair, public_base_url, ...}` | 更新房間設定或 QR 網址 |
| `HOST_ACTION` | Host | `{"action": "START|KICK_PLAYER|SKIP_SPEAKER|RETRY_AI|FORCE_VOTE|ADVANCE_PHASE|FAIL_GUESS_WORD|START_GUESS_AI|REVEAL|RESTART", "target_id": "..."}` | 主控台全流程與救場控制（`KICK_PLAYER` 需帶 `target_id`） |

**Server → Client 推播事件**

| 事件 `type` | 接收對象 | 說明 |
| :--- | :--- | :--- |
| `FULL_STATE_SYNC` | 單一連線者 | 連線或重連時下發完整狀態快照（依角色過濾敏感欄位，絕不向玩家洩漏 `is_ai`） |
| `YOUR_WORD` | 單一玩家 | 開局私密推送該玩家的詞彙 |
| `PHASE_CHANGED` | 全體 | 遊戲狀態轉換（附帶倒數秒數 `deadline_ts`） |
| `PLAYER_TYPING` | 全體 | 廣播某位玩家（含 AI 模擬）正在輸入中 |
| `SPEECH_ADDED` | 全體 | 新發言成立並加入發言時間軸 |
| `SPEECH_REJECTED` | 單一玩家 | 觸發違規詞彙攔截，附帶錯誤原因請玩家重輸 |
| `ROUND_RESULT` | 全體 | 公布本輪投票明細與出局玩家 |
| `REVEAL_DATA` | 全體 | 揭曉全部真實身分、AI 思考鏈、說謊探測器分數與全班猜 AI 統計 |

---

## SQLite 資料表設計（`data/game.db`）

| 資料表 | 核心欄位 | 用途 |
| :--- | :--- | :--- |
| `rooms` | `room_code (PK)`, `host_token`, `projector_token`, `config_json`, `civilian_word`, `undercover_word`, `winner`, `created_at` | 紀錄每場遊戲設定、認證 Token、詞組與最終勝負 |
| `players` | `id (PK)`, `room_code (FK)`, `nickname`, `is_ai`, `role (civilian/undercover)`, `is_alive`, `session_token` | 玩家清單與真實身分（賽後分析與斷線重連用） |
| `speeches` | `id (PK)`, `room_code (FK)`, `round_num`, `player_id`, `content`, `is_tie_break`, `created_at` | 所有輪次的公開發言紀錄 |
| `votes` | `id (PK)`, `room_code (FK)`, `round_num`, `voter_id`, `target_id`, `is_tie_break` | 所有輪次的投票流向 |
| `ai_traces` | `id (PK)`, `room_code (FK)`, `round_num`, `player_id`, `speech_id (FK)`, `thinking_json`, `strategy`, `deception_intent` | AI 私有思考鏈與決策狀態（含評測用 Ground Truth） |
| `lie_scores` | `id (PK)`, `room_code (FK)`, `round_num`, `player_id`, `speech_id (FK)`, `mode (speech_only/cot_audit)`, `score`, `level`, `detail_json`, `explanation` | 說謊探測器評分（同時支援真人基準與 AI 雙模式對照） |
| `ai_guesses` | `id (PK)`, `room_code (FK)`, `round_num`, `is_final`, `guesser_id`, `guesser_type (player/spectator)`, `guessed_ids_json`, `correct_count`, `created_at` | 觀眾每輪即時猜測與全班賽後猜 AI 投票統計 |

---

## 完整專案資料夾與檔案規劃

```text
nlp-who-is-the-spy/
├── .gitignore                      # 排除 .env、.venv/、data/*.db*、__pycache__/
├── pyproject.toml                  # uv 套件管理與專案設定
├── .env.example                    # 環境變數範本（API Key、Ollama、離線模式）
├── README.md                       # 一鍵啟動、Tunnel 設定與離線備援教學
├── docs/
│   └── 初步規劃/                    # 系統架構與開發規格文件（01–04）
├── data/
│   ├── words.json                  # 內建 30 組繁體中文臥底詞庫與同義詞表
│   └── game.db                     # SQLite 資料庫（執行期自動建立）
├── app/
│   ├── main.py                     # FastAPI 應用程式入口、靜態檔案掛載、生命週期管理
│   ├── config.py                   # pydantic-settings 設定讀取模組
│   ├── models/
│   │   ├── schemas.py              # Pydantic 資料模型（遊戲狀態、WS 事件、AI 決策、探測結果）
│   │   └── database.py             # aiosqlite 連線、建表與 CRUD 封裝
│   ├── core/
│   │   ├── room_manager.py         # 多房間管理、QR Code 生成、Session 驗證
│   │   ├── game_engine.py          # 核心有限狀態機 (FSM)、計時器、平票與勝負判定
│   │   ├── validator.py            # 違規詞正規化檢查與文字過濾器
│   │   └── ws_manager.py           # WebSocket 連線池、角色權限過濾與廣播推播
│   ├── ai/
│   │   ├── llm_provider.py         # LLM 統一抽象層（GeminiProvider / OllamaProvider）
│   │   ├── prompts.py              # 繁中口語化發言、投票、猜詞翻盤、賽後復盤 Prompt 模板
│   │   ├── agent.py                # AI 玩家四階段推論管線＋擬人化打字延遲控制
│   │   ├── lie_detector.py         # BaseLieDetector 抽象介面與 ThinkingDiscrepancyDetector
│   │   └── analyzer.py             # 賽後全場復盤與圖靈測試統計生成器
│   ├── api/
│   │   ├── routes_pages.py         # Jinja2 HTML 頁面路由（/、/player、/spectator、/host、/projector）
│   │   ├── routes_rest.py          # REST API（建房、加入、詞庫、賽後揭曉查詢）
│   │   └── routes_ws.py            # WebSocket 端點與訊息分派路由
│   ├── templates/
│   │   ├── base.html               # 共用版型（含 Tailwind / Chart.js 線上與離線自動切換）
│   │   ├── index.html              # 掃碼加入入口頁
│   │   ├── player.html             # 玩家手機端介面
│   │   ├── spectator.html          # 觀眾手機端介面
│   │   ├── host.html               # 主持人主控台介面
│   │   └── projector.html          # 教室投影大螢幕介面
│   └── static/
│       ├── vendor/                 # 離線模式備援靜態檔（tailwind-play.js、chart.umd.min.js）
│       ├── css/
│       │   └── custom.css          # 高光動畫、卡片翻牌特效、打字中脈衝樣式
│       └── js/
│           ├── ws-client.js        # 共用 WebSocket 封裝（含斷線重連與 localStorage）
│           ├── player.js           # 玩家端互動邏輯與違規詞前端預檢
│           ├── spectator.js        # 觀眾端互動邏輯
│           ├── host.js             # 主控台設定與救場控制邏輯
│           └── projector.js        # 投影幕揭曉動畫與 Chart.js 圖表渲染
├── scripts/
│   └── batch_sim.py                # 無頭模式 AI 批次對戰腳本（產出報告實驗數據 CSV）
└── tests/
    ├── test_fsm.py                 # 狀態機、平票、勝利條件與違規詞單元測試
    └── test_ai_pipeline.py         # Mock LLM 測試 AI 決策解析與探測器計分
```

---

## 6 天衝刺排程（12/08 – 12/14）與 Antigravity 分階段協作指南

將這 4 份 Markdown 檔案放入新專案的 `docs/` 資料夾後，**切勿一次要求 Antigravity 寫完所有檔案**，請依照以下 5 個 Phase 逐一發派任務，每個 Phase 完成後先用 `uv run` 跑通測試再進下一步：

| 日期 | Phase | 交付目標 | 給 Antigravity 的建議執行範圍 |
| :--- | :--- | :--- | :--- |
| **Day 1 (12/08)** | **Phase 1：骨架與狀態機** | 專案初始化、資料庫建表、核心 FSM 與單元測試全數通過 | 建立 `pyproject.toml`、`data/words.json`、`app/config.py`、`app/models/*`、`app/core/*` 與 `tests/test_fsm.py` |
| **Day 2 (12/09)** | **Phase 2：LLM 與 AI 核心** | 接通 Gemini＋Ollama、完成 AI 四階段發言、探測器與翻盤比對 | 建立 `app/ai/*` 與 `tests/test_ai_pipeline.py`，先用純終端機驗證 1 局 AI 互玩與分數輸出 |
| **Day 3 (12/10)** | **Phase 3：WebSocket 與前後端串接** | 4 個頁面皆可開啟，多開瀏覽器分頁可完整玩完 1 局（含觀眾＋主控台） | 建立 `app/main.py`、`app/api/*`、`app/templates/*`、`app/static/js/*` |
| **Day 4 (12/11)** | **Phase 4：投影揭曉美化與離線測試** | 完成投影幕翻牌動畫、說謊燈號、Chart.js 圖表；**記得至 iLearn 登記組員與主題** | 精修 `projector.html`、`projector.js`、`custom.css`，實測斷網＋Ollama＋手機熱點模式 |
| **Day 5 (12/12)** | **Phase 5：批次對戰實驗與壓力測試** | 跑完 30–50 局不同性格滑桿對戰數據，找組員用 4 支手機實測 2 輪完整彩排 | 建立並執行 `scripts/batch_sim.py`，匯出統計圖表；修正手機端排版與重連細節 |
| **Day 6 (12/13 – 12/14)** | **報告撰寫與 Demo 預演** | 完成 PPT、Word（含個人心得與分工表）並錄製備援 Demo 影片；**12/14 準時上傳** | 直接引用 `docs/` 架構圖與 `batch_results.csv` 數據整理簡報與書面文件 |
