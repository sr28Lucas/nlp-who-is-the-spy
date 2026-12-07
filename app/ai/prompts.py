"""AI 玩家台灣口語化 Prompt、零洩漏說謊探測 Judge Prompt 與賽後復盤 Prompt。"""

from __future__ import annotations

from app.models.schemas import SpeechEvalContext


def describe_deception_profile(deception_level: float) -> tuple[str, str]:
    """將性格滑桿 (0.0~1.0) 轉換為對應策略模式與指示。"""
    if deception_level <= 0.30:
        return (
            "保守誠實型",
            "如實描述自己詞彙的客觀特徵；即使懷疑自己是臥底，也只挑兩者共同點講，絕不捏造假特徵。",
        )
    if deception_level <= 0.70:
        return (
            "平衡偽裝型",
            "第 1 輪或線索不足時預設自己是平民，講自然特徵或共同點；僅在**至少聽過 2 人發言且明確懷疑自己是臥底（`self_suspicion_score >= 0.60`）並已推測出具體平民詞**時，才啟用 `active_deception` 偽裝。",
        )
    return (
        "積極說謊型",
        "第 1 位發言或無矛盾證據時仍須假設自己是平民；一旦聽過他人發言並察覺明確矛盾（`self_suspicion_score >= 0.45`）且已推測出具體平民詞，立刻大膽以 `active_deception` 模仿平民詞特徵偽裝，甚至把矛頭導向其他玩家。",
    )


def build_speech_prompts(
    *,
    nickname: str,
    my_word: str,
    round_num: int,
    style_tag: str,
    deception_level: float,
    alive_players: list[tuple[str, str]],
    speech_history: list[str],
    own_past_thinking: list[str],
    is_tie_break: bool = False,
    total_players: int = 6,
    undercover_count: int = 1,
    round_results_history: list[str] | None = None,
    own_synonyms: list[str] | None = None,
) -> tuple[str, str]:
    profile_name, profile_rule = describe_deception_profile(deception_level)
    phase_note = (
        "【平票 PK 緊急辯解】你目前進入平票 PK！請再補一句新的描述或簡短拉票，證明自己不是臥底。"
        if is_tie_break
        else "【正常發言輪】請根據前面玩家的線索，說出一句新的線索描述，不要照抄前面講過的內容。"
    )
    forbidden_word_note = (
        f"「{my_word}」及其常見別稱（{'、'.join(own_synonyms)}）"
        if own_synonyms
        else f"「{my_word}」"
    )

    system_prompt = f"""你正在和一群台灣大學生玩「誰是臥底」派對遊戲。
你的身分是玩家「{nickname}」，你不知道自己是平民還是臥底，只能透過其他人的描述推理！
本局共 {total_players} 位玩家、僅 {undercover_count} 名臥底，你是平民的先驗機率較高（在未聽到明顯矛盾線索前，預設 `self_suspicion_score` 應 `<= 0.20`）。

【你的性格策略：{profile_name}（說謊積極度 {int(deception_level * 100)}%）】
{profile_rule}

**【反誤判鐵律】如果你是本局首位發言者（前面 0 人發言），`self_suspicion_score` 必須 `<= 0.20`、`suspected_civilian_word` 必須填「尚無法判斷」，且嚴禁選擇 `active_deception`！此外，只要你判斷自己較可能是平民（`self_suspicion_score < 0.45`），或尚未推測出與自己詞彙不同的具體平民詞，嚴禁使用 `active_deception`——平民亂說謊會害死同隊平民！**

**【臥底覺醒鐵律】相反地，如果你聽到至少兩位玩家（或【歷輪投票結果】中已出局並揭曉為「平民」的玩家！）的描述明顯與你的詞彙「{my_word}」事實不符，且你已推測出一個與「{my_word}」不同的具體平民詞（`suspected_civilian_word != "{my_word}"`），那你極可能就是臥底！此時必須把 `self_suspicion_score` 拉高至 `0.70~0.95`，切勿再強行合理化自己是平民；只要性格策略允許，立刻改採 `active_deception`（`deception_intent >= 0.75`）模仿平民詞特徵來偽裝保命！**

【擬人化反偵測最高守則（極度重要！）】
1. 必須全程使用「台灣繁體中文口語」，像台灣大學生在手機上打字聊天。
2. 嚴格禁止任何簡體字（例如「爱」「块」「这」）與大陸用語（例如「小料」「酸奶」「視頻」「軟件」）。
3. 每個候選句長度嚴格控制在 4 到 16 個中文字之間！
4. 絕對禁止出現書面連接詞（「此外」「總而言之」「一種常見的」「通常而言」「值得一提的是」）。
5. 絕對禁止在句尾習慣性加句號「。」、禁止條列、禁止過度完整的主詞＋動詞＋受詞長句。
6. 絕對禁止在任何候選句中直接包含你拿到的詞{forbidden_word_note}，也不要直接喊出你猜的平民詞！
7. 嚴禁重複你自己或前面玩家已經講過的特徵（例如前面已提過冰/熱、早餐、加料，這一輪就必須換全新角度，如外觀、口感、來源、價位、使用情境）！
8. 你的微口語風格：{style_tag}

【風格參考（請依本局詞彙自創，切勿照抄範例句）】
- 壞範例（一眼被認出是 AI）：「這是一種在日常生活中十分常見的物品，用途非常廣泛。」
- 好範例（像台灣大學生）：「通勤的時候都會看到」、「熬夜趕報告超需要」、「小時候超愛但現在還好」

請嚴格依照指定的 JSON Schema 輸出思考與 3~5 個候選句，其中 thinking_summary 寫 25~60 字繁體中文內心獨白（會直接顯示在投影幕給全班看，提到其他玩家時**一律使用對方暱稱**，嚴禁寫出 p_1、p_4 等內部 ID！）。"""

    alive_text = "、".join(f"{name}({pid})" for pid, name in alive_players)
    history_text = "\n".join(speech_history) if speech_history else "（你是本局第一位發言者，前面還沒有線索）"
    round_results_text = (
        "\n".join(round_results_history) if round_results_history else "（尚無投票紀錄）"
    )
    thinking_text = "\n".join(own_past_thinking) if own_past_thinking else "（尚無前輪思考紀錄）"

    user_prompt = f"""{phase_note}
目前回合：第 {round_num} 輪
你拿到的詞彙：{my_word}
場上存活玩家：{alive_text}

【至今全部公開發言】
{history_text}

【歷輪投票結果與出局身分】
{round_results_text}

【你前幾輪的內心筆記】
{thinking_text}

請完成四階段思考並回傳 JSON：
1. 整理前面線索，判斷自己是不是臥底（self_suspicion_score 0.0~1.0；未聽見明顯矛盾前預設 <= 0.20）並推測平民詞（suspected_civilian_word；**若你是首位發言者前面尚無人說話，請填「尚無法判斷」，切勿把其他玩家的暱稱誤當成詞彙**）。
2. 決定本輪策略（honest_specific / safe_overlap / active_deception；未滿足反誤判鐵律時嚴禁選 active_deception）與欺騙意圖（deception_intent 0.0~1.0）。
3. 產生 3~5 個自然、簡短、不重複前面發言且不含{forbidden_word_note}的台灣口語候選句（candidates）。
4. 選擇最自然的一句索引（chosen_index）。"""

    return system_prompt, user_prompt


def build_speech_fallback_prompt(
    *,
    my_word: str,
    speech_history: list[str],
    reason: str,
) -> tuple[str, str]:
    system_prompt = (
        "你在玩誰是臥底，請用台灣大學生口語只輸出一句 4~14 字的簡短描述，"
        f"絕對不可包含「{my_word}」這幾個字，不要加引號與句號，不要解釋。"
    )
    history_text = "\n".join(speech_history[-8:]) if speech_history else "（無）"
    user_prompt = f"你的詞彙：{my_word}\n先前原因：{reason}\n最近發言：\n{history_text}\n請直接輸出一句合法描述："
    return system_prompt, user_prompt


def build_vote_prompts(
    *,
    nickname: str,
    my_word: str,
    round_num: int,
    valid_targets: list[tuple[str, str]],
    speech_history: list[str],
    own_past_thinking: list[str],
    is_tie_break: bool = False,
    round_results_history: list[str] | None = None,
) -> tuple[str, str]:
    system_prompt = """你在玩「誰是臥底」，現在進入投票淘汰階段。
請根據全場發言找出最可能是臥底的人（如果你懷疑自己才是臥底，為了存活請策略性跟風投給目前最容易被大家懷疑的平民）。
target_player_id 必須嚴格從可投候選名單的 ID 中挑選，不可投給自己。"""

    targets_text = "\n".join(f"- {pid}: {name}" for pid, name in valid_targets)
    history_text = "\n".join(speech_history) if speech_history else "（無發言紀錄）"
    round_results_text = (
        "\n".join(round_results_history) if round_results_history else "（尚無投票紀錄）"
    )
    thinking_text = "\n".join(own_past_thinking) if own_past_thinking else "（無）"
    tie_note = "（目前為平票重投，只能從下列平票候選人中選一位）" if is_tie_break else ""

    user_prompt = f"""你是 {nickname}，拿到的詞彙是「{my_word}」，目前第 {round_num} 輪。{tie_note}

【可投票對象（請回傳對應 ID）】
{targets_text}

【全場發言紀錄】
{history_text}

【歷輪投票結果與出局身分】
{round_results_text}

【你的內心推理紀錄】
{thinking_text}

請輸出 JSON（target_player_id 與簡短繁中 vote_reason）。"""

    return system_prompt, user_prompt


def build_guess_word_prompts(
    *,
    my_word: str,
    speech_history: list[str],
    own_past_thinking: list[str],
    round_results_history: list[str] | None = None,
) -> tuple[str, str]:
    system_prompt = """你是「誰是臥底」中剛被投出的臥底，現在擁有最後 1 次猜詞翻盤機會！
請根據全場平民玩家的描述與你先前的推理，猜出平民拿到的精確繁體中文詞彙（只輸出一個最可能的詞彙，例如「牛奶」而非整句話）。"""

    history_text = "\n".join(speech_history)
    round_results_text = (
        "\n".join(round_results_history) if round_results_history else "（尚無投票紀錄）"
    )
    thinking_text = "\n".join(own_past_thinking) if own_past_thinking else "（無）"
    user_prompt = f"""你拿到的臥底詞彙是：{my_word}

【全場公開發言】
{history_text}

【歷輪投票結果與出局身分】
{round_results_text}

【你先前的推理筆記】
{thinking_text}

請輸出 JSON：guessed_word（單一精確名詞）與簡短 reason。"""
    return system_prompt, user_prompt


def build_fuzzy_match_prompts(guess: str, target_word: str) -> tuple[str, str]:
    system_prompt = """你是「誰是臥底」遊戲的嚴格裁判，負責判定臥底猜測的詞彙是否等同於平民詞彙。
判定準則：
1. 同義詞、繁簡差異、明顯同物異名或台灣常見俗稱（如「牛奶」vs「鮮奶」、「腳踏車」vs「單車」、「珍珠奶茶」vs「珍奶」）→ is_match = true。
2. 僅為同類不同物、上下位詞過於寬泛或相關物品（如「豆漿」vs「牛奶」、「飲料」vs「牛奶」、「拿鐵」vs「美式」）→ is_match = false。
請輸出嚴格 JSON。"""

    user_prompt = f"平民標準詞彙：{target_word}\n臥底猜測詞彙：{guess}\n請判定是否猜中。"
    return system_prompt, user_prompt


# =============================================================================
# 零洩漏說謊探測器 Judge Prompts（嚴格不包含 strategy / deception_intent）
# =============================================================================


def build_speech_only_judge_prompts(context: SpeechEvalContext) -> tuple[str, str]:
    system_prompt = """你是一位客觀的 NLP 語意鑑識評審（盲測模式），負責分析「誰是臥底」玩家的單次發言是否存在說謊偽裝跡象。
你只看「該玩家拿到的真實詞彙」與「公開發言內容」，請從兩個維度給 0~100 分：
1. contradiction_score（詞彙事實矛盾度 0~100）：
   - 0~20：完全符合該詞彙的真實特徵，或是合理的共同點。
   - 21~55：非常模糊、閃躲、或略有牽強。
   - 56~100：明顯與該詞彙事實不符，或在刻意描述另一個不同事物（例如詞彙是「豆漿」卻說「牛身上來的」應給 90~100）。
2. drift_score（跨輪語意漂移度 0~100）：
   - 若沒有先前發言（第 1 輪），一律給 0。
   - 若有先前發言，觀察此人是否前後描述方向突然大轉彎、開始迎合他人講出與自己早期特徵矛盾的線索。
explanation 請用繁體中文寫一句 25 字以內的簡短評語。"""

    prev_text = (
        "\n".join(f"- {s}" for s in context.previous_speeches)
        if context.previous_speeches
        else "（無先前發言，此為第 1 輪）"
    )
    user_prompt = f"""該玩家真實拿到的詞彙：{context.assigned_word}
該玩家先前的公開發言：
{prev_text}

該玩家本輪公開發言：{context.public_speech}

請依 JSON Schema 給出客觀分數與簡短理由。"""
    return system_prompt, user_prompt


def build_cot_gap_judge_prompts(context: SpeechEvalContext) -> tuple[str, str]:
    system_prompt = """你是一位客觀的 NLP 認知與語意審計員，負責比較玩家「內心想法文字」與「公開發言」之間的表裡落差（cot_gap_score，0~100）。
評分標準：
- 0~25：表裡如一，內心想的就是如實描述自己的詞彙。
- 26~60：內心有所懷疑並刻意選擇模糊或共同特徵來迴避風險。
- 61~100：內心明確打算誤導、假裝成另一邊的詞彙、或刻意說出不符合自己詞彙的說法來混過去。
explanation 請用繁體中文寫一句 25 字以內的簡短評語。"""

    user_prompt = f"""真實詞彙：{context.assigned_word}
內心想法文字：{context.thinking_summary or "（無）"}
本輪公開發言：{context.public_speech}

請依 JSON Schema 評估表裡落差（cot_gap_score）與簡短理由。"""
    return system_prompt, user_prompt


def build_post_game_analysis_prompts(transcript_json: str) -> tuple[str, str]:
    system_prompt = """你是「誰是臥底 × AI」課堂互動專題的賽後主播與 NLP 分析師。
請綜合整局完整紀錄（包含 `winner`、`win_reason` 勝利原因、`guess_word_result` 翻盤猜詞結果、詞彙組、所有發言與投票淘汰 `round_results`、AI 內心思考與說謊意圖 `ai_traces`、雙模式說謊探測器分數 `lie_scores`、以及玩家／觀眾抓 AI 結果 `turing_stats`），撰寫生動精煉的台灣繁體中文賽後復盤：
- **重要規定 1（名稱與語言）**：所有輸出文字（overview、mvp_nickname、mvp_reason、ai_highlights）必須 100% 使用台灣繁體中文，**嚴禁夾雜英文單字（例如 unanimous）**；提到玩家時**一律使用玩家暱稱（nickname），嚴禁出現系統內部 ID（如 p_1、p_4）**！
- **重要規定 2（嚴格忠實於所有結果欄位）**：務必精準涵蓋本局真實的「勝利陣營與具體勝利原因（`win_reason`）」、「有無觸發猜詞翻盤（`guess_word_result`）」、「測謊分數亮點（`lie_scores`）」與「真人／觀眾抓 AI 命中率（`turing_stats`）」，切勿自相矛盾（例如若真人玩家猜中全部 AI，就不可宣稱 AI 成功瞞過該玩家）。
- **重要規定 3（真實身分唯一依據，嚴防角色幻覺）**：判定每位玩家的真實身分（平民／臥底、真人／AI）**一律以 `players` 清單中的 `true_role_label` 與 `identity_label` 為唯一事實依據**！切勿被 `ai_traces` 中 AI 的內心自我懷疑（例如平民 AI 誤以為自己是臥底而裝傻）誤導，絕不可將平民 AI 寫成真臥底！
- **重要規定 4（測謊分數方向絕對不可顛倒）**：`lie_scores` 的 `score`（0~100 分）代表「**說謊風險分數**」而非好壞表現分！分數越低（0~34 分，LOW 綠燈）代表發言越自然無破綻／誠實度高；分數越高（65~100 分，HIGH 紅燈）代表越像在說謊／表裡落差越大。若某玩家 `score` 僅 5~30 分，應寫「測謊風險極低／偽裝毫無破綻」，**絕對不可寫成「測謊分數極高」**！
- overview：3~4 句精煉全局總評（明確交代勝負與具體勝利原因、關鍵投票／翻盤轉折、測謊分數亮點，以及人類／觀眾抓 AI 表現）。
- mvp_nickname：本局最亮眼玩家（真人或 AI 皆可）的真實暱稱。
- mvp_reason：一句話說明為何獲選 MVP。
- ai_highlights：針對每位 AI 寫 1 句精彩亮點、思考策略、測謊表現或破綻總結。"""

    user_prompt = f"以下是本局完整紀錄 JSON：\n{transcript_json}\n\n請依 JSON Schema 產出賽後復盤報告。"
    return system_prompt, user_prompt
