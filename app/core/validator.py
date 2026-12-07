"""發言違規詞檢查、文字正規化與詞彙比對工具。"""

from __future__ import annotations

import re

# 詞組層級的大陸用語／歧義簡體詞轉換（優先於單字表，避免「前面」「卡路里」等誤轉）
_PHRASE_S2T: tuple[tuple[str, str], ...] = (
    ("泡面", "泡麵"),
    ("拉面", "拉麵"),
    ("速食面", "速食麵"),
    ("方便面", "泡麵"),
    ("干面", "乾麵"),
    ("汤面", "湯麵"),
    ("面条", "麵條"),
    ("面包", "麵包"),
    ("意大利面", "義大利麵"),
    ("视频", "影片"),
    ("視頻", "影片"),
    ("软件", "軟體"),
    ("軟件", "軟體"),
    ("小料", "配料"),
    ("酸奶", "優格"),
    ("冰激凌", "冰淇淋"),
    ("早高峰", "上班尖峰"),
    ("晚高峰", "下班尖峰"),
    ("外卖", "外送"),
    ("充电宝", "行動電源"),
    ("打车", "叫車"),
    ("公交", "公車"),
    ("地铁", "捷運"),
    ("屏幕", "螢幕"),
    ("网络", "網路"),
    ("信息", "資訊"),
    ("质量", "品質"),
)

# 常見一對一無歧義簡體→台灣繁體轉換表（嚴格排除「面／里／干／后／发／台／只／系／松／准」等一對多字）
_S2T_MAP = str.maketrans(
    {
        "浆": "漿",
        "麦": "麥",
        "当": "當",
        "劳": "勞",
        "猫": "貓",
        "运": "運",
        "铁": "鐵",
        "脚": "腳",
        "车": "車",
        "机": "機",
        "饺": "餃",
        "锅": "鍋",
        "贴": "貼",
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
        "图": "圖",
        "书": "書",
        "馆": "館",
        "厅": "廳",
        "电": "電",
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
        "爱": "愛",
        "块": "塊",
        "这": "這",
        "欢": "歡",
        "觉": "覺",
        "还": "還",
        "点": "點",
        "说": "說",
        "热": "熱",
        "来": "來",
        "个": "個",
        "们": "們",
        "样": "樣",
        "没": "沒",
        "时": "時",
        "买": "買",
        "卖": "賣",
        "种": "種",
        "经": "經",
        "过": "過",
        "会": "會",
        "对": "對",
        "较": "較",
        "应": "應",
        "该": "該",
        "给": "給",
        "让": "讓",
        "从": "從",
        "进": "進",
        "开": "開",
        "关": "關",
        "东": "東",
        "话": "話",
        "听": "聽",
        "见": "見",
        "带": "帶",
        "适": "適",
        "简": "簡",
        "长": "長",
        "轻": "輕",
        "贵": "貴",
        "学": "學",
        "课": "課",
        "试": "試",
        "题": "題",
        "错": "錯",
        "难": "難",
        "边": "邊",
        "实": "實",
        "际": "際",
        "感": "感",
        "满": "滿",
        "装": "裝",
        "凉": "涼",
        "冻": "凍",
        "汤": "湯",
        "甜": "甜",
        "咸": "鹹",
        "辣": "辣",
        "颜": "顏",
        "质": "質",
        "类": "類",
        "选": "選",
        "择": "擇",
        "现": "現",
        "总": "總",
        "结": "結",
        "条": "條",
        "件": "件",
        "价": "價",
        "钱": "錢",
        "频": "頻",
        "软": "軟",
        "网": "網",
        "络": "絡",
        "号": "號",
        "剧": "劇",
        "画": "畫",
        "写": "寫",
        "读": "讀",
        "区": "區",
        "线": "線",
        "戏": "戲",
        "园": "園",
        "鱼": "魚",
        "鸟": "鳥",
        "鸭": "鴨",
        "猪": "豬",
        "虾": "蝦",
        "盐": "鹽",
        "酱": "醬",
        "袜": "襪",
        "裤": "褲",
        "柜": "櫃",
        "灯": "燈",
        "墙": "牆",
        "锁": "鎖",
        "钥": "鑰",
        "纸": "紙",
        "笔": "筆",
        "页": "頁",
        "词": "詞",
        "语": "語",
        "问": "問",
        "级": "級",
        "组": "組",
        "队": "隊",
        "员": "員",
        "师": "師",
        "么": "麼",
        "为": "為",
        "虽": "雖",
        "与": "與",
        "将": "將",
        "刚": "剛",
        "蛮": "蠻",
        "极": "極",
        "须": "須",
        "认": "認",
        "识": "識",
        "记": "記",
        "够": "夠",
        "许": "許",
        "愿": "願",
        "担": "擔",
        "忧": "憂",
        "烦": "煩",
        "闷": "悶",
        "无": "無",
        "闹": "鬧",
        "静": "靜",
        "稳": "穩",
        "确": "確",
        "伪": "偽",
        "骗": "騙",
        "瞒": "瞞",
        "谎": "謊",
        "怀": "懷",
        "赖": "賴",
        "帮": "幫",
        "护": "護",
        "挡": "擋",
        "显": "顯",
        "转": "轉",
        "乐": "樂",
    }
)


def to_traditional_chinese(text: str) -> str:
    """將模型偶發輸出的常見簡體字與大陸用語淨化為台灣繁體口語。"""
    converted = text
    for src, dst in _PHRASE_S2T:
        converted = converted.replace(src, dst)
    return converted.translate(_S2T_MAP)


_STRIP_PATTERN = re.compile(
    r"[\s\u200b\u200c\u200d\ufeff\u3000`~!@#$%^&*()\-_=+\[\]{}\\|;:'\",.<>/?，。！？、；：「」『』（）【】《》—…～·]+"
)
_PLAYER_ID_RE = re.compile(r"(?<![A-Za-z0-9_])[pP]_(\d+)(?![0-9])")


def replace_player_ids_with_nicknames(text: str, id_to_name: dict[str, str]) -> str:
    """將模型偶發輸出的內部編號（如 p_4、P_2）替換回真實玩家暱稱。"""
    if not text or not id_to_name:
        return text

    def _sub(match: re.Match[str]) -> str:
        key = f"p_{match.group(1)}"
        return id_to_name.get(key, match.group(0))

    return _PLAYER_ID_RE.sub(_sub, text)


def normalize_text(text: str) -> str:
    """移除空白與標點、轉小寫並做基本繁簡標準化。"""
    cleaned = _STRIP_PATTERN.sub("", text).lower()
    return to_traditional_chinese(cleaned)


def char_bigram_jaccard(a: str, b: str) -> float:
    """計算兩段正規化文字的字元 2-gram Jaccard 相似度（短於 3 字回傳 0.0）。"""
    norm_a = normalize_text(a)
    norm_b = normalize_text(b)
    if len(norm_a) < 3 or len(norm_b) < 3:
        return 0.0
    bigrams_a = {norm_a[i : i + 2] for i in range(len(norm_a) - 1)}
    bigrams_b = {norm_b[i : i + 2] for i in range(len(norm_b) - 1)}
    union = bigrams_a | bigrams_b
    if not union:
        return 0.0
    return len(bigrams_a & bigrams_b) / len(union)


def validate_human_speech(
    speech: str,
    own_word: str,
    *,
    own_synonyms: list[str] | None = None,
    existing_speeches: list[str] | None = None,
    max_length: int = 80,
) -> tuple[bool, str | None]:
    """檢查真人發言是否合規（空字串、超長、含自己詞彙或別稱、重複先前發言）。

    為避免側信道洩漏對方詞彙，僅檢查是否包含玩家自己持有的詞彙 (own_word) 與其同義詞。
    """
    stripped = speech.strip()
    if not stripped:
        return False, "發言不可為空，請輸入描述。"
    if len(stripped) > max_length:
        return False, f"發言過長，請控制在 {max_length} 字以內。"

    norm_speech = normalize_text(stripped)
    norm_word = normalize_text(own_word)

    if not norm_speech:
        return False, "發言不可只包含空白或標點符號。"

    if norm_word and norm_word in norm_speech:
        return False, "發言不可直接包含你的詞彙！"

    if own_synonyms:
        for syn in own_synonyms:
            norm_syn = normalize_text(syn)
            if norm_syn and norm_syn in norm_speech:
                return False, "發言不可直接包含你的詞彙或常見別稱！"

    if existing_speeches:
        prev_norms = {normalize_text(s) for s in existing_speeches if normalize_text(s)}
        if norm_speech in prev_norms:
            return False, "這句描述已經講過了，請換個新角度！"

    return True, None


def filter_ai_candidates(
    candidates: list[str],
    chosen_index: int,
    own_word: str,
    suspected_other_word: str | None = None,
    previous_own_speeches: list[str] | None = None,
    *,
    own_synonyms: list[str] | None = None,
    previous_speeches: list[str] | None = None,
    max_length: int = 24,
    max_jaccard: float = 0.50,
) -> str | None:
    """從 AI 候選句中選出第一句合規、不越界且不重複先前發言的句子。

    優先檢查 chosen_index，若不合規則依序檢查其餘候選句；
    與先前發言完全重複或 2-gram Jaccard >= max_jaccard 時會降級為備選，優先挑出新角度句子。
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
    norm_synonyms = [n for s in (own_synonyms or []) if (n := normalize_text(s))]
    norm_other = normalize_text(suspected_other_word) if suspected_other_word else ""
    merged_previous = list(previous_own_speeches or []) + list(previous_speeches or [])
    prev_norms = [n for s in merged_previous if (n := normalize_text(s))]
    prev_norm_set = set(prev_norms)

    fallback_valid: str | None = None

    for idx in ordered_indices:
        text = to_traditional_chinese(candidates[idx].strip())
        if not text or len(text) > max_length:
            continue
        norm_text = normalize_text(text)
        if not norm_text:
            continue
        if norm_own and norm_own in norm_text:
            continue
        if any(syn in norm_text for syn in norm_synonyms):
            continue
        if norm_other and norm_other != norm_own and norm_other in norm_text:
            continue
        is_duplicate = norm_text in prev_norm_set or any(
            char_bigram_jaccard(norm_text, prev_n) >= max_jaccard for prev_n in prev_norms
        )
        if is_duplicate:
            if fallback_valid is None:
                fallback_valid = text
            continue
        return text

    return fallback_valid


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
