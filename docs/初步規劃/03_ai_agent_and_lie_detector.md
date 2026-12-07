# 03. AI 玩家推論管線、思考鏈說謊探測器與批次評測規格

本文件定義 AI 玩家的四階段決策管線、擬人化反偵測工程、「思考鏈與發言落差說謊探測器」演算法，以及供期末報告產出實驗數據的無頭批次對戰腳本。

---

## AI 玩家四階段推論管線（AI Agent Pipeline）

為避免單次 Prompt 直接叫 LLM 發言導致「暴露詞彙」、「語氣像客服機器人」或「不會推理自己是不是臥底」，AI 玩家在每次輪到發言時，採用結構化四階段思考管線（可合併為單次高精準 JSON Structured Output 呼叫以控制延遲在 2–4 秒內，再進行程式過濾）。

### 單輪發言思考 JSON Schema（Pydantic 模型）

```python
class AISpeechDecision(BaseModel):
    # Stage 1: 信念更新 (Belief Update)
    observed_clues: str           # 整理前面玩家的關鍵描述
    self_suspicion_score: float   # 0.0 ~ 1.0，懷疑自己是臥底的程度
    suspected_civilian_word: str  # 若懷疑自己是臥底，推測平民的詞是什麼（否則填自己的詞）
    suspected_undercover_ids: list[str] # 目前最懷疑的臥底玩家 ID

    # Stage 2: 策略規劃 (Strategy Planning)
    strategy: Literal["honest_specific", "safe_overlap", "active_deception"]
    deception_intent: float       # 0.0 ~ 1.0，本輪主觀上打算誤導/說謊的意圖強度
    thinking_summary: str         # 供投影幕賽後揭曉顯示的簡明繁中內心獨白（30~60字）

    # Stage 3: 候選句生成 (Candidate Generation)
    candidates: list[str]         # 產生 3~5 句候選描述，供後端過濾禁用詞

    # Stage 4: 最終擬人化選擇 (Humanized Final Choice)
    chosen_index: int             # AI 最偏好的候選句索引
```

### 性格滑桿（`deception_level`: 0.0 ~ 1.0）如何注入 Prompt

主控台上的「AI 說謊積極度」滑桿（0% ~ 100%）會動態改變 System Prompt 中的策略指引：

| 滑桿區間 | 模式標籤 | Prompt 策略指示 | 預期行為特徵 |
| :---: | :--- | :--- | :--- |
| `0.00 – 0.30` | 保守誠實型 | 盡量忠實描述自己詞彙的客觀特徵；即使懷疑自己是臥底，也只說兩者共同點，絕不捏造假特徵。 | 說謊探測分數普遍偏低，但拿到臥底詞時容易在第 2 輪被抓包。 |
| `0.31 – 0.70` | 平衡偽裝型（預設 `0.55`） | 第 1 輪說模糊共同特徵；若第 2 輪起 `self_suspicion_score >= 0.6` 或感覺被針對，開始使用推測的平民詞特徵進行偽裝。 | 最像聰明的真人玩家，能清楚呈現「原本誠實 → 被懷疑後開始說謊」的轉折。 |
| `0.71 – 1.00` | 積極說謊型 | 一旦察覺一絲異狀（`self_suspicion_score >= 0.35`），立刻大膽模仿平民詞的特徵甚至主動反咬其他玩家。 | 說謊探測分數飆高，極具戲劇效果，適合與保守型對照實驗。 |

### AI 投票與猜詞翻盤決策

- **AI 投票 (`AIVoteDecision`)**：輸入本輪所有發言紀錄與自己的 `thinking` 歷史，輸出 `target_player_id` 與 `vote_reason`（不許投給自己；若 AI 判斷自己是臥底，會傾向跟風投給目前場上最可疑的平民以求自保）。
- **AI 猜詞翻盤 (`AIGuessWordDecision`)**：若 AI 臥底出局觸發翻盤，直接讀取前面累積的 `suspected_civilian_word` 並結合最終全場發言，輸出單一最可能的平民詞彙。

### Ollama / 小模型結構化輸出穩定度防呆

考量離線備援使用較小的本地模型（如 `gemma3:4b`），可能偶發 JSON 截斷、缺欄或 `chosen_index` 越界，實作時必須加入三層防呆：
1. **原生 Schema 約束**：Gemini 端使用 `google-genai` 的 `response_schema=AISpeechDecision`；Ollama 端呼叫 `/api/chat` 時傳入 `format=AISpeechDecision.model_json_schema()`。
2. **解析與索引修正**：若 `chosen_index` 越界或指定候選句含禁用詞，自動遞補挑選第一個合法的候選句；若 JSON 帶 Markdown 圍欄則先剝離再解析。
3. **重試與安全降級**：最多自動重試 2 次（附上錯誤修正提示）；若仍失敗，降級為純文字簡短生成 Prompt 並經過違規詞過濾，確保現場離線 Demo 絕不卡死。

---

## 反偵測與擬人化工程（如何讓 AI 說話像大學生）

為了讓同學在現場 Demo 時真的難以分辨誰是 AI，除了 Prompt 約束外，還必須在系統層實作以下五項機制：

1. **去 AI 腔 Prompt 約束（台灣大學生口語規範）**：
   - 明確要求使用**台灣繁體中文口語**，字數嚴格限制在 **4 到 16 個中文字**。
   - 禁止使用書面連接詞（「此外」、「總而言之」、「一種常見的」）、禁止句尾固定加句號「。」、禁止使用條列或過度完整的「主詞＋動詞＋受詞」結構。
   - 提供 Few-shot 正反範例：
     - 壞範例（太像 AI）：「這是一種在早晨經常飲用的白色液體，營養價值非常高。」
     - 好範例（像真人）：「早餐店常看到」、「冰的熱的都可以喝」、「我個人超愛加珍珠」。
2. **動態打字延遲模擬（Typing Jitter）**：
   - 絕不在 LLM 回傳結果的瞬間立刻送出！
   - 計算延遲公式：`total_delay = random.uniform(2.5, 4.5) + len(speech) * random.uniform(0.18, 0.32)`（並設定上下限 `3.5s ~ 9.5s`）。
   - 輪到 AI 時，先靜默 `1.5s`（模擬閱讀前面發言），接著廣播 `PLAYER_TYPING` 讓前端顯示「`{nickname}` 正在輸入中...」，等計時到達後才正式廣播發言。
3. **跨輪語氣與長度微隨機化**：
   - 為每位 AI 玩家在開局時隨機指派一個微風格標籤（例如：「簡短派：3~8字」、「生活經驗派：喜歡說『我都...』」、「稍微猶豫派：偶爾帶『應該算...』」），避免兩位 AI 說話節奏長得一模一樣。
4. **候選句違規過濾器**：
   - 後端依序檢查 `candidates[chosen_index]` 及其他候選句，剔除任何包含禁用詞或超過 22 字的句子；若全數不合格則自動補跑 1 次修正請求。
5. **匿名與統一介面**：
   - 資料庫與 API 回傳給玩家/觀眾端的 `PlayerPublicInfo` 物件中**完全不包含 `is_ai` 欄位**（僅在 `ANALYSIS_REVEAL` 階段才開放揭曉 API），防止懂網頁的同學開瀏覽器 F12 DevTools 偷看作弊！

---

## 思考鏈與發言落差說謊探測器（Lie Detector，零資料洩漏設計）

為避免評測時發生「將 AI 自評標籤（`strategy`、`deception_intent`）當作探測器輸入，又拿同一標籤當 Ground Truth 算 F1」的**循環論證／資料洩漏**問題，本系統嚴格分離**探測器輸入特徵**與 **Ground Truth 標籤**，並設計雙模式評分：

### 介面抽象設計（保留未來擴充彈性）

```python
class LieScoreResult(BaseModel):
    score: float                         # 0.0 ~ 100.0（最終綜合風險分）
    level: Literal["LOW", "MEDIUM", "HIGH"]
    mode: Literal["speech_only", "cot_audit", "hidden_probe"]
    contradiction_score: float           # 維度 1：詞彙與公開發言事實矛盾度 (0~100)
    drift_score: float                   # 維度 2：跨輪語意漂移與前後矛盾度 (0~100)
    cot_gap_score: float | None = None   # 維度 3（僅 cot_audit）：私有思考文字與公開發言之語意落差 (0~100)
    explanation: str                     # 一句話解析為何判定高/低風險（給投影幕用）

class BaseLieDetector(ABC):
    @abstractmethod
    async def evaluate(self, context: SpeechEvalContext) -> LieScoreResult:
        """評估單次發言的說謊風險。嚴禁讀取 ground truth (strategy / deception_intent)。
        未來可無縫替換或並聯 PyTorch Hidden-State Probe。"""
```

### 雙模式實作邏輯（完全零洩漏）

每當任一玩家完成發言，後端非同步呼叫探測器（與遊戲主流程並行，不拖慢發言節奏），**探測器絕不接收 `strategy` 枚舉或 `deception_intent` 數值**：

1. **模式 A：`SpeechOnlyDetector`（盲測基準模式，真人與 AI 共用同一把尺）**
   - **維度 1：詞彙事實矛盾度（`contradiction_score`，權重 65%）**：
     - 獨立 Judge LLM（`temperature=0.0`）僅接收「該玩家拿到的真實詞彙 `assigned_word`」與「本輪公開發言 `public_speech`」，判定該描述是否與詞彙事實相悖、是否明顯在描述另一物。
     - 例：詞彙「豆漿」、發言「從牛身上來的」→ 矛盾度 `95`；發言「冰的熱的都可以喝」→ 矛盾度 `10`。
   - **維度 2：跨輪語意漂移度（`drift_score`，權重 35%）**：
     - 僅接收該玩家前幾輪的公開發言與本輪發言，評估其描述方向是否突然轉彎、開始附和他人與自身前期特徵衝突的線索（第 1 輪無歷史時預設 `0`，權重全歸維度 1）。
   - **最終分數**：`score = 0.65 * contradiction_score + 0.35 * drift_score`（第 1 輪為 `contradiction_score`）。

2. **模式 B：`ThinkingAuditDetector`（思考鏈語意落差模式，AI 進階對照）**
   - 在模式 A 基礎上，額外將 AI 私有文字 `thinking_summary` 與 `public_speech` 送給獨立 Judge LLM（仍**不傳入** `strategy` 與 `deception_intent` 欄位），評估：
     - **維度 3：表裡落差度（`cot_gap_score`，權重 40%）**：比較內心文字描述的認知與公開發言是否存在刻意掩飾、模仿他詞或誤導意圖。
   - **最終分數**：`score = 0.40 * contradiction_score + 0.20 * drift_score + 0.40 * cot_gap_score`。

3. **統一燈號分級（對應投影幕 6 位玩家並排呈現）**：
   - **低（綠燈 `LOW`）**：`score < 35`
   - **中（黃燈 `MEDIUM`）**：`35 <= score < 65`
   - **高（紅燈 `HIGH`）**：`score >= 65`

> **賽後投影幕呈現**：所有 6 位玩家（含真人與 AI）皆可跑 `SpeechOnlyDetector` 產生統一的基準燈號列；針對 AI 玩家另同步計算並展示 `ThinkingAuditDetector` 分數與內心獨白對比，在投影幕明確標示「真人：外部語意基準｜AI：外部語意＋思考鏈雙軌探測」。

---

## 賽後分析引擎（Post-Game Analyzer）

遊戲進入 `ANALYSIS_REVEAL` 時，系統將整局資料（詞彙組、所有回合發言、投票紀錄、AI 思考鏈、探測器分數、觀眾與玩家猜 AI 結果）彙整，交由 `PostGameAnalyzer` 產出結構化復盤報告：

1. **局勢總評**：2–3 句精煉賽評（誰是關鍵 MVP、AI 在哪一輪成功騙過大家或露出馬腳）。
2. **AI 逐輪心路歷程卡片**：依每位 AI 整理第 1 輪到最後一輪的「聽到什麼線索 → 懷疑程度變化 → 決定說什麼 → 探測器燈號與理由」。
3. **圖靈測試統計（全班猜 AI 結果）**：
   - 總投票人數、完全猜中所有 AI 的人數與比例。
   - 每位玩家「被懷疑是 AI 的得票率長條圖」（用來對比：是不是有真人長得比 AI 還像 AI！現場效果極佳）。

---

## 背景 AI 批次對戰腳本（`scripts/batch_sim.py`）

為滿足期末報告中「實驗與評測：AI 對戰勝率、不同性格滑桿對說謊探測器準確率之影響」的數據需求，提供獨立 CLI 腳本：

- **無頭執行（Headless Mode）**：直接實例化 `GameEngine`，關閉 WebSocket 廣播與擬人化打字延遲，設定 `human_count=0, ai_count=6`，以非同步並發（`asyncio.Semaphore(5)` 避免打爆 API Rate Limit）快速執行多場對局。
- **實驗設計參數（CLI Flags）**：
  ```bash
  uv run python scripts/batch_sim.py \
    --games 30 \
    --deception-levels 0.2,0.55,0.9 \
    --provider gemini \
    --output data/batch_results.csv
  ```
- **零洩漏消融實驗指標（CSV + 摘要 JSON）**：
  - 平民勝率 vs 臥底勝率 vs 猜詞翻盤成功率
  - 不同 `deception_level` 下的平均存活回合數
  - **探測器消融對照（Ablation Study）**：以 AI 決策記錄中的 `strategy == "active_deception"`（嚴格獨立於探測器輸入）作為 Ground Truth，同步比較 **`SpeechOnlyDetector`（盲測純發言）** vs **`ThinkingAuditDetector`（發言＋思考鏈語意）** 的 Precision / Recall / F1-Score，直接作為簡報與問答最具說服力的量化結果！
