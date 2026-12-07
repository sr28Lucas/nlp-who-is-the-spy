"""發言違規詞檢查、文字正規化與詞彙比對工具。"""

from __future__ import annotations

import re

# 常見繁簡對照（確保簡體輸入也能被正確正規化比對，不需額外龐大套件）
_S2T_MAP = str.maketrans(
    {
        "浆": "漿",
        "麦": "麥",
        "当": "當",
        "劳": "勞",
        "猫": "貓",
        "捷": "捷",
        "运": "運",
        "高": "高",
        "铁": "鐵",
        "脚": "腳",
        "车": "車",
        "机": "機",
        "饺": "餃",
        "锅": "鍋",
        "贴": "貼",
        "面": "麵",
        "卤": "滷",
        "鸡": "雞",
        "饭": "飯",
        "烧": "燒",
        "葱": "蔥",
        "饼": "餅",
        "马": "馬",
        "铃": "鈴",
        "苹": "蘋",
        "伞": "傘",
        "镜": "鏡",
        "隐": "隱",
        "头": "頭",
        "脑": "腦",
        "耳": "耳",
        "图": "圖",
        "书": "書",
        "馆": "館",
        "厅": "廳",
        "电": "電",
        "影": "影",
        "视": "視",
        "篮": "籃",
        "场": "場",
        "阳": "陽",
        "单": "單",
        "鲜": "鮮",
        "纯": "純",
        "饮": "飲",
        "扫": "掃",
        "码": "碼",
    }
)

_STRIP_PATTERN = re.compile(
    r"[\s\u3000`~!@#$%^&*()\-_=+\[\]{}\\|;:'\",.<>/?，。！？、；：「」『』（）【】《》—…～·]+"
)


def normalize_text(text: str) -> str:
    """移除空白與標點、轉小寫並做基本繁簡標準化。"""
    cleaned = _STRIP_PATTERN.sub("", text).lower()
    return cleaned.translate(_S2T_MAP)


def validate_human_speech(
    speech: str,
    own_word: str,
    max_length: int = 80,
) -> tuple[bool, str | None]:
    """檢查真人發言是否合規。

    為避免側信道洩漏對方詞彙，僅檢查是否包含玩家自己持有的詞彙 (own_word)。
    """
    stripped = speech.strip()
    if not stripped:
        return False, "發言不可為空，請輸入描述。"
    if len(stripped) > max_length:
        return False, f"發言過長，請控制在 {max_length} 字以內。"

    norm_speech = normalize_text(stripped)
    norm_word = normalize_text(own_word)

    if not norm_speech:
        return False, "發言不可只包含標點符號。"

    if norm_word and norm_word in norm_speech:
        return False, "發言不可直接包含你的詞彙！"

    return True, None


def filter_ai_candidates(
    candidates: list[str],
    chosen_index: int,
    own_word: str,
    suspected_other_word: str | None = None,
    max_length: int = 24,
) -> str | None:
    """從 AI 候選句中選出第一句合規且不越界的句子。

    優先檢查 chosen_index，若不合規則依序檢查其餘候選句。
    """
    if not candidates:
        return None

    ordered_indices: list[int] = []
    if 0 <= chosen_index < len(candidates):
        ordered_indices.append(chosen_index)
    for idx in range(len(candidates)):
        if idx not in ordered_indices:
            ordered_indices.append(idx)

    norm_own = normalize_text(own_word)
    norm_other = normalize_text(suspected_other_word) if suspected_other_word else ""

    for idx in ordered_indices:
        text = candidates[idx].strip()
        if not text or len(text) > max_length:
            continue
        norm_text = normalize_text(text)
        if not norm_text:
            continue
        if norm_own and norm_own in norm_text:
            continue
        if norm_other and norm_other != norm_own and norm_other in norm_text:
            continue
        return text

    return None


def exact_or_synonym_match(
    guess: str,
    target_word: str,
    synonyms: list[str] | None = None,
) -> bool:
    """檢查猜測詞是否精確命中目標詞或內建同義詞表。"""
    norm_guess = normalize_text(guess)
    if not norm_guess:
        return False

    valid_targets = {normalize_text(target_word)}
    for syn in synonyms or []:
        norm_syn = normalize_text(syn)
        if norm_syn:
            valid_targets.add(norm_syn)

    return norm_guess in valid_targets
