# 01. LLM 推論路由、提示詞工程與擬人化管線完整規格

> 本文件為「誰是臥底 × AI」專案中**所有語言模型（LLM）相關元件**的底層工程規格書，逐模組記錄 API 協定、節流容錯、結構化輸出 Schema、提示詞規則、反雪崩護欄、三段式說謊策略按鈕與後處理管線，供書面報告技術章節、程式維護與 5 分鐘口試深度答辯查閱。

---

## 1. 統一後端抽象與雙軌路由器（`app/ai/llm_provider.py`）

### 1.1 `BaseLLMProvider` 介面設計
所有雲端、本地與測試用模型後端均繼承抽象基底類 `BaseLLMProvider`，嚴格統一為兩個非同步介面：

| 方法 | 簽章核心參數 | 用途與保證 |
| :--- | :--- | :--- |
| `generate_structured()` | `system_prompt, user_prompt, schema: type[T], temperature=0.7, model_override=None` | 回傳經 Pydantic v2 `model_validate` 嚴格校驗之型別 `T`，任一欄位缺漏或型別不符皆拋出 `LLMProviderError` |
| `generate_text()` | `system_prompt, user_prompt, temperature=0.7, model_override=None` | 純文字生成，供結構化連續失敗時的最終降級保底 |

### 1.2 雲端主力：`GeminiProvider`（Google `google-genai` Interactions API）
- **呼叫端點**：採新版 `client.aio.interactions.create(...)`（`store=False`，不留存雲端狀態），並以原生 `response_format` 傳入 `{"type": "text", "mime_type": "application/json", "schema": schema.model_json_schema()}` 約束輸出。
- **單模型節流與併發控制**：
  - 每個模型維護獨立的 `asyncio.Semaphore(2)`（最多 2 條併發）與 `_pace_model()` 最小間隔 **`0.6 秒`**（以 `asyncio.Lock` 串行校時），防止 4–6 名 AI 同時投票時瞬間觸發免費方案 15 RPM 限流。
- **25 秒逾時與雙向自動備援**：
  - 單次請求以 `asyncio.wait_for(..., timeout=25.0)` 包覆（SDK 亦帶 `timeout=25.0`）。
  - 遇 503／429／逾時／格式異常時，退避 **`1.2 秒`** 後呼叫 `_choose_fallback_model(model)` 自動降級：
    - `gemini-3.5-flash-lite` ⇄ `gemini-3.1-flash-lite`（**雙向互援**）
    - 其餘高階／開源模型（`gemini-4-argon`、`gemini-4-hydrogen`、`gemma-4-31b-it`、`gemma-4-26b-a4b-it`）一律降級至 `gemini-3.5-flash-lite`。

### 1.3 本地離線主力：`OllamaProvider`（`/api/chat` 原生結構化推論）
- **低延遲與 VRAM 優化**：
  - 強制設定 `"think": False`：關閉 Qwen 3 / 3.5 系列模型預設輸出的冗長 `<think>...</think>` 隱藏思考塊，直接把精簡推理寫入 JSON 的 `thinking_summary` 欄位，單次推論提速 **3～5 倍**（實測 ~0.86s／次）。
  - 預設 `num_ctx = 4096`、`keep_alive = "30m"`，開機由 FastAPI Lifespan 背景呼叫 `warmup()` 預載模型入 VRAM（`num_predict=1`），消除首輪冷啟動逾時。
  - 全生命週期複用單一 `httpx.AsyncClient` 連線池（FastAPI 關閉時由 `aclose()` 釋放），並對 `/api/tags` 健康檢查實作 **10 秒 TTL 快取**。
- **巢狀 JSON Schema 內聯與動態 Context 擴張（實機除錯關鍵強化）**：
  - **`_inline_json_schema_refs(schema)`**：Pydantic 對巢狀模型（如 `PostGameReport.ai_highlights: list[AIHighlight]`）會輸出 `$defs` 與 `$ref`；系統在送往 Ollama 前自動遞迴展開內聯所有 `$ref` 並移除 `$defs`，避免部分 Ollama 版本解析 `$ref` 失敗。
  - **動態 `num_ctx` 自動升檔**：當 `len(system_prompt) + len(user_prompt) > 3500`（典型場景為賽後全場復盤 `PostGameAnalyzer`），自動將 `num_ctx` 提升至 **`max(self.num_ctx, 8192)`**；若仍回傳 HTTP 400 且訊息包含 `"context length"`，自動重試並升至 **`16384`**；若為其他 400 Schema 語法不支援，則自動降級為標準 `"format": "json"` 模式重試。

### 1.4 JSON 容錯擷取與 `LLMRouter` 雙軌分流
- **`extract_json_payload(raw_text)`**：依序剝離 `<think>...</think>` 區塊、擷取 Markdown ` ```json ... ``` ` 圍欄內容，最後定位最外層 `{ ... }` 子字串再交給 Pydantic 驗證。
- **`LLMRouter` 雙軌分流**：
  - 每個 `provider_name`（`"gemini"` / `"ollama"`）僅快取單一實例，確保節流鎖與 HTTP 連線池跨模型共用不繞道。
  - 將全系統推論切為兩條獨立軌道，並支援主控台下拉選單即時覆寫：
    - **`player` 軌道**（預設雲端 `gemini-3.5-flash-lite`）：負責 AI 發言、投票、臥底翻盤猜詞。
    - **`analyzer` 軌道**（預設雲端 `gemini-3.1-flash-lite`）：負責猜詞模糊比對、雙模式說謊探測器、賽後復盤分析。
  - 啟動 `OFFLINE_MODE=true` 時，`get_provider()` 強制覆寫兩條軌道皆指向本機 `ollama`。

---

## 2. 全系統 7 處 LLM 呼叫總覽表

| # | 呼叫位置 | 路由軌道 | `temperature` | 輸出 Schema | 失敗重試與降級策略 |
| :-: | :--- | :---: | :---: | :--- | :--- |
| 1 | `AIPlayerAgent.decide_speech()` | `player` | `0.75` | `AISpeechDecision` | 帶錯誤回饋重試最多 3 次 → 降級 `generate_text` 純文字 → 保底預設句（標記 `safe_overlap`） |
| 2 | `AIPlayerAgent.decide_vote()` | `player` | `0.30` | `AIVoteDecision` | 容錯把暱稱自動映射回 `player_id` → 失敗隨機選合法候選人 |
| 3 | `AIPlayerAgent.decide_guess_word()` | `player` | `0.20` | `AIGuessWordDecision` | 失敗沿用最近一輪 `suspected_civilian_word` → 最後降級己詞 |
| 4 | `AIPlayerAgent.fuzzy_match_word()` | `analyzer` | `0.00` | `FuzzyMatchDecision` | 僅於精確比對與 `words.json` 同義詞表皆未命中時觸發 |
| 5 | `SpeechOnlyDetector.evaluate()` | `analyzer` | `0.00` | `SpeechOnlyJudgeOutput` | 異常回傳 0 分並標註「探測器暫時無法連線」（`batch_sim.py` 自動過濾） |
| 6 | `ThinkingAuditDetector.evaluate_with_baseline()` | `analyzer` | `0.00` | `CoTGapJudgeOutput` | 重用模式 A 分數省 1 次呼叫；失敗退回模式 A 且 `cot_gap_score=None`（實驗過濾） |
| 7 | `PostGameAnalyzer.analyze()` | `analyzer` | `0.50` | `PostGameReport` | 記錄 `logger.warning(..., exc_info=True)` 並無縫切換 `_fallback_report`（`is_fallback=True`） |

---

## 3. AI 說謊策略三段式檔位設計（UI 按鈕 ↔ Prompt 規則完全對齊）

早期介面採 0–100% 連續滑桿，但底層提示詞規則實質以三段門檻區分行為；為避免介面暗示「無段線性差異」而在口試遭質疑，主控台（`host.html` / `host.js`）已升級為**三段式策略按鈕**，直接對齊後端 `describe_deception_profile()` 與批次消融實驗的 3 個受測組別（後端 `RoomConfig.deception_level` 仍保留 `0.0~1.0` 浮點型別以維持 API 與 `batch_sim.py` 相容性）：

| 主控台按鈕 | 對應數值 | 規則切點 | `describe_deception_profile()` 策略規則 | 適用場景 |
| :--- | :---: | :---: | :--- | :--- |
| **保守誠實** | `0.20`（`20%`） | `<= 0.30` | 如實描述己詞客觀特徵；即使懷疑自己是臥底也只挑兩者共同點，絕不捏造假特徵 | 消融對照組（低說謊基線） |
| **平衡偽裝** | `0.55`（`55%`） | `0.31 ~ 0.70` | 第 1 輪或線索不足時預設自己是平民；僅在**聽過至少 2 人發言且 `self_suspicion_score >= 0.60`** 並猜出具體平民詞時，才啟用 `active_deception` | 預設一般遊玩 |
| **積極說謊** | `0.90`（`90%`） | `> 0.70` | 首位發言或無矛盾證據時仍預設平民；一旦察覺明確矛盾（**`self_suspicion_score >= 0.45`**）並猜出具體平民詞，立刻大膽以 `active_deception` 偽裝並導向他人 | **課堂 6 分鐘 Demo 黃金設定**（實測最能展示說謊與 CoT 紅燈落差） |

---

## 4. AI 玩家四階段結構化發言管線（`app/ai/agent.py` + `app/ai/prompts.py`）

### 4.1 輸入上下文與資訊隔離
每次輪到 AI 發言時，`decide_speech()` 僅提供：
- 自己的秘密詞 `player.word` 與己方同義詞清單 `engine.get_own_synonyms(player)`（**絕不暴露對方詞與他人角色**）
- 隨機指派的微口語風格 `player.style_tag`
- 全場公開發言 `engine.speeches`（標註輪數與 `·PK`）
- **歷輪投票票型與出局者真實身分** `round_results_history`（跨輪社會推理記憶）
- 自己前幾輪的內心筆記 `own_past_thinking`（懷疑度、推測平民詞與想法摘要）

### 4.2 兩大行為鐵律（Prompt 層 ＋ 程式層雙重護欄）
1. **反資訊雪崩護欄（Anti-Information-Cascade Guardrail）**：
   - Prompt 明示先驗機率（N 人中僅 M 名臥底，未聽到矛盾前預設懷疑度 `<= 0.20`），禁止首位發言者、懷疑度 `< 0.45` 或尚未猜出不同於己詞的具體平民詞者選擇 `active_deception`。
   - `agent.py` 程式層同步攔截：若 `len(all_prev_speeches) == 0` 且 `strategy == "active_deception"`，或 `self_suspicion_score < 0.35`／`suspected_civilian_word in ("", "尚無法判斷", my_word)`，前 2 次自動帶錯誤回饋重試，第 3 次仍違規強制降級為 `safe_overlap` 並下修 `deception_intent`。
2. **臥底覺醒鐵律（Undercover Awakening Rule）**：
   - 若聽到至少 2 位玩家（或歷輪投票已出局且揭曉為「平民」者）之描述明顯與己詞矛盾，且已推測出不同於己詞的具體平民詞，要求將 `self_suspicion_score` 拉高至 `0.70~0.95`，避免臥底過度自我合理化而喪失博弈張力。

### 4.3 多候選驗證、後處理與圖靈擬人化（`app/core/validator.py`）
- **候選句篩選（`filter_ai_candidates`）**：
  - AI 一次輸出 3–5 句（Prompt 要求 4–16 字台灣口語、禁書面詞與句尾句號），驗證器依 `chosen_index` 優先順序檢查：
    1. 長度 `1 ~ 24` 字；
    2. 不包含自己秘密詞與己方同義詞（**不比對對方詞彙，零側信道洩漏**）；
    3. 不直接喊出推測平民詞 `suspected_other_word`；
    4. 與全場先前非逾時發言正規化後不完全相同，且**字元 2-gram Jaccard 相似度 `< 0.50`**（有效攔截如「真的很少人會買啊」vs「真的超少人會買啊」之微調複讀）。
- **簡轉繁與內部 ID 淨化**：
  - `to_traditional_chinese()` 先跑詞組表 `_PHRASE_S2T`（如「视频→影片」「软件→軟體」「酸奶→優格」「晚高峰→下班尖峰」「泡面→泡麵」）再跑無歧義單字表 `_S2T_MAP`（刻意移除「面」「里」等一對多歧義字，杜絕「前面→前麵」誤傷）。
  - `replace_player_ids_with_nicknames()` 使用 ASCII 邊界正則 `(?<![A-Za-z0-9_])[pP]_(\d+)(?![0-9])`，即使中文無空白緊鄰（如「我覺得p_4很可疑」）也能 100% 替換為真實暱稱。
- **擬人化打字節奏（非無頭實戰模式）**：
  1. 先隨機停頓 `1.0 ~ 2.2s` 模擬閱讀前人發言；
  2. 廣播與真人打字完全同名的 WebSocket 事件 **`PLAYER_TYPING`**（杜絕 F12 偷看封包辨識 AI）；
  3. 依最終發言字數計算目標延遲 $\text{clamp}(U(2.5,4.5) + \text{len} \times U(0.18,0.32),\; 3.5,\; 8.0)$ 秒，補足剩餘時間後送出發言。

---

## 5. 賽後深度復盤分析器（`app/ai/analyzer.py`）

- **精簡結構化輸入（`_build_compact_transcript`）**：彙整勝方與 5 種 `win_reason`、翻盤猜詞結果、玩家表（明確注入中文 `"true_role_label": "真實身分：臥底" / "真實身分：平民"` 與 `"identity_label": "AI 玩家" / "真人玩家"`）、發言、歷輪票型、AI 思考鏈、雙模式測謊分數與場上玩家／場外觀眾拆分圖靈統計，並以 `json.dumps(..., separators=(",", ":"))` 壓縮序列化。
- **4 條防幻覺鐵律**：
  1. 100% 台灣繁體中文，嚴禁英文單字與 `p_X` 內部編號（輸出後再跑一次繁體化與 ID 替換）；
  2. 嚴格忠實於 `win_reason`、`guess_word_result`、`turing_stats`；
  3. 判定真實陣營一律以 `true_role_label` 為唯一依據（防誤將自認臥底的平民 AI 寫成真臥底）；
  4. 明確註記 `lie_scores` 為**說謊風險分**（低分＝自然無破綻，高分＝疑似說謊），防止模型把分數方向解讀顛倒。
