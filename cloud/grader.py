"""判分引擎：纯规则代码，不占 GPU。

口径依据产品设计 5.3 节：
- 标准化：转小写、去首尾空格、多余空格合并、忽略句末句号/问号、
  缩写与完整形式等价（don't = do not，What's = What is）。
- 单词题：严格模式完全一致才对；宽松模式编辑距离 ≤1 算对；
  默认走宽松复核——编辑距离 1 的进复核不直接判错。
- 词组题：按词切分逐词比对，词序错判错，少词/多词判错；
  部分分默认不给，打开后对一半以上的词给 0.5 分。
- 答案含中文字符或占位符，一律判错。
- 分区计分：有几个题型显示几栏分。
"""

import re

# 教材缩写 → 完整形式（判分前统一展开，两边都展开；学生常写 sb./sth，
# 标准答案常写 someone/something，不展开会误判错）
WORD_EXPANSIONS = {
    "sb.": "someone",
    "sb": "someone",
    "sth.": "something",
    "sth": "something",
}

# 常见缩写 → 完整形式（判分前统一展开，两边都展开）
CONTRACTIONS = {
    "don't": "do not",
    "doesn't": "does not",
    "didn't": "did not",
    "can't": "can not",
    "couldn't": "could not",
    "won't": "will not",
    "wouldn't": "would not",
    "shouldn't": "should not",
    "isn't": "is not",
    "aren't": "are not",
    "wasn't": "was not",
    "weren't": "were not",
    "hasn't": "has not",
    "haven't": "have not",
    "hadn't": "had not",
    "i'm": "i am",
    "you're": "you are",
    "he's": "he is",
    "she's": "she is",
    "it's": "it is",
    "we're": "we are",
    "they're": "they are",
    "what's": "what is",
    "that's": "that is",
    "there's": "there is",
    "here's": "here is",
    "let's": "let us",
    "i've": "i have",
    "we've": "we have",
    "they've": "they have",
    "you've": "you have",
    "i'll": "i will",
    "you'll": "you will",
    "he'll": "he will",
    "she'll": "she will",
    "we'll": "we will",
    "they'll": "they will",
    "i'd": "i would",
    "you'd": "you would",
    "he'd": "he would",
    "she'd": "she would",
    "we'd": "we would",
    "they'd": "they would",
}

# 有歧义的缩写：'s 可为 is/has，'d 可为 would/had。固定展开会把
# "he's gone"（=he has gone）误判；判分时按多义展开集合求交集，
# normalize 本身仍取首义（供编辑距离等单值用途）。
AMBIGUOUS_CONTRACTIONS = {
    "he's": ("he is", "he has"), "she's": ("she is", "she has"),
    "it's": ("it is", "it has"), "what's": ("what is", "what has"),
    "that's": ("that is", "that has"), "there's": ("there is", "there has"),
    "here's": ("here is", "here has"),
    "i'd": ("i would", "i had"), "you'd": ("you would", "you had"),
    "he'd": ("he would", "he had"), "she'd": ("she would", "she had"),
    "we'd": ("we would", "we had"), "they'd": ("they would", "they had"),
}

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_PLACEHOLDER_RE = re.compile(r"_{2,}|…{1,}|？{2,}|[×✗？]{1,}")
_END_PUNCT_RE = re.compile(r"[.?!。？!]+$")


def normalize(text):
    """判分前标准化：小写、统一撇号、展开缩写、去句末标点、合并空格。

    另处理两处教学写法：sb./sth 展开为 someone/something；省略号
    ... / … 视为占位符直接去掉（标准答案里的 Protect ... from ...
    与学生写的 protect ... from 应视为同一答案）。
    """
    if text is None:
        return ""
    s = str(text).strip().lower()
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = s.replace("…", " ")
    s = re.sub(r"\.{2,}", " ", s)  # ASCII 省略号 ... 视为占位符去掉（与 … 同等处理；此前只处理了 …，导致 protect...from... 被判错）
    s = _END_PUNCT_RE.sub("", s)
    words = [w.strip(".") for w in s.split()]
    words = [w for w in words if w]
    return _expand_words(words)


def _expand_words(words, ambiguous_index=0):
    out = []
    for w in words:
        if w in AMBIGUOUS_CONTRACTIONS:
            w = AMBIGUOUS_CONTRACTIONS[w][ambiguous_index]
        else:
            w = CONTRACTIONS.get(w, w)
        w = WORD_EXPANSIONS.get(w, w)
        out.append(w)
    return re.sub(r"\s+", " ", " ".join(out)).strip()


def normalize_variants(text):
    """标准化变体集合：有歧义缩写按全部义项展开（上限 32 种组合）。"""
    base = normalize(text)
    if not base:
        return set()
    # 从原文重新取词，逐词生成义项组合
    s = str(text).strip().lower().replace("’", "'").replace("‘", "'")
    s = s.replace("…", " ")
    s = re.sub(r"\.{2,}", " ", s)
    s = _END_PUNCT_RE.sub("", s)
    words = [w.strip(".") for w in s.split() if w.strip(".")]
    combos = [[]]
    for w in words:
        opts = AMBIGUOUS_CONTRACTIONS.get(w)
        if opts:
            combos = [c + [o] for c in combos for o in opts][:32]
        else:
            combos = [c + [WORD_EXPANSIONS.get(
                CONTRACTIONS.get(w, w), CONTRACTIONS.get(w, w))]
                for c in combos]
    return {re.sub(r"\s+", " ", " ".join(c)).strip() for c in combos}


def _matches(written, standard, variants=None):
    """学生答案与标准/可接受变体在多义展开下有交集即算对。"""
    wv = normalize_variants(written)
    if not wv:
        return False
    if wv & normalize_variants(standard):
        return True
    return bool(wv & _norm_variants(variants))


def edit_distance(a, b):
    """Levenshtein 编辑距离（动态规划）。"""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if la == 0:
        return lb
    if lb == 0:
        return la
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        ca = a[i - 1]
        for j in range(1, lb + 1):
            cost = 0 if ca == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
        prev = cur
    return prev[lb]


def has_chinese_or_placeholder(text):
    """答案里是否混入中文字符或占位符（如中文占位、___、？？）。"""
    if text is None:
        return False
    s = str(text)
    return bool(_CJK_RE.search(s) or _PLACEHOLDER_RE.search(s))


def _norm_variants(variants):
    """把可接受变体清单标准化成集合。"""
    out = set()
    for v in variants or []:
        out |= normalize_variants(v)
    return out


def grade_word(written, standard, mode="loose_review", variants=None, points=1.0):
    """判一道单词题。

    返回 dict：score（得分）、verdict（correct / wrong / review）、
    reason（给老师看的判分说明）。
    mode：strict（严格）、loose（宽松，编辑距离≤1 算对）、
    loose_review（默认宽松复核，编辑距离 1 进复核）。
    """
    w_raw = "" if written is None else str(written).strip()
    s_raw = "" if standard is None else str(standard).strip()
    if not w_raw:
        return {"score": 0.0, "verdict": "wrong", "reason": "未作答"}
    if has_chinese_or_placeholder(w_raw):
        return {"score": 0.0, "verdict": "wrong", "reason": "答案含中文或占位符"}
    w = normalize(w_raw)
    s = normalize(s_raw)
    if not w:
        return {"score": 0.0, "verdict": "wrong", "reason": "未作答"}
    if _matches(w_raw, s_raw, variants):
        return {"score": float(points), "verdict": "correct", "reason": ""}
    d = edit_distance(w, s)
    if mode == "strict":
        return {"score": 0.0, "verdict": "wrong", "reason": "拼写有误"}
    if mode == "loose":
        if d <= 1:
            return {"score": float(points), "verdict": "correct", "reason": "差一个字母，宽松判对"}
        return {"score": 0.0, "verdict": "wrong", "reason": "拼写有误"}
    # loose_review（默认）：编辑距离 1 进复核，老师一键定
    if d == 1:
        return {"score": 0.0, "verdict": "review", "reason": "差一个字母，疑似笔误，待复核"}
    return {"score": 0.0, "verdict": "wrong", "reason": "拼写有误"}


def grade_phrase(written, standard, mode="loose_review", partial_credit=False,
                 variants=None, points=1.0):
    """判一道词组题。

    按词切分逐词比对：词序错判错，少词/多词判错；单个词差一个字母时，
    宽松复核模式下进复核。部分分打开时，对一半以上的词给 0.5 分。
    """
    w_raw = "" if written is None else str(written).strip()
    s_raw = "" if standard is None else str(standard).strip()
    if not w_raw:
        return {"score": 0.0, "verdict": "wrong", "reason": "未作答"}
    if has_chinese_or_placeholder(w_raw):
        return {"score": 0.0, "verdict": "wrong", "reason": "答案含中文或占位符"}
    w = normalize(w_raw)
    s = normalize(s_raw)
    if not w:
        return {"score": 0.0, "verdict": "wrong", "reason": "未作答"}
    if _matches(w_raw, s_raw, variants):
        return {"score": float(points), "verdict": "correct", "reason": ""}
    w_words = w.split()
    s_words = s.split()
    # 词序错：词相同但顺序不同，判错
    if sorted(w_words) == sorted(s_words) and w_words != s_words:
        return {"score": 0.0, "verdict": "wrong", "reason": "词序错误"}
    # 逐位置比对
    n = max(len(w_words), len(s_words))
    pos_correct = 0
    one_letter_off = 0
    for i in range(min(len(w_words), len(s_words))):
        if w_words[i] == s_words[i]:
            pos_correct += 1
        elif edit_distance(w_words[i], s_words[i]) == 1:
            one_letter_off += 1
    # 只有一个词差一个字母、其余全对且词数相同：疑似笔误
    if (len(w_words) == len(s_words) and one_letter_off == 1
            and pos_correct == len(s_words) - 1):
        if mode == "loose":
            return {"score": float(points), "verdict": "correct", "reason": "一词差一个字母，宽松判对"}
        if mode == "loose_review":
            return {"score": 0.0, "verdict": "review", "reason": "一词差一个字母，疑似笔误，待复核"}
        return {"score": 0.0, "verdict": "wrong", "reason": "一词拼写有误"}
    # 部分分：对一半以上的词给 0.5 分（默认关闭）
    if partial_credit and n > 0 and pos_correct / n >= 0.5:
        return {"score": 0.5 * float(points), "verdict": "wrong",
                "reason": "部分词正确，给一半分"}
    if len(w_words) != len(s_words):
        return {"score": 0.0, "verdict": "wrong", "reason": "少词或多词"}
    return {"score": 0.0, "verdict": "wrong", "reason": "词组有误"}


def grade_paper(answers, standards, mode="loose_review", partial_credit=False,
                points_per_q=1.0):
    """判一整张试卷。

    answers：识别结果列表 [{"num": 题号, "text": 学生写的, "confidence": 高/中/低}]。
    standards：标准答案列表 [{"num": 题号, "text": 标准答案, "section": 分区名,
    "kind": "单词"/"词组", "variants": [可接受变体]}]。
    返回 dict：items（逐题结果）、section_scores（分区得分）、total、full、
    accuracy、wrong_count、review_count、wrong_list（错题清单）。
    """
    by_num = {}
    for a in answers or []:
        try:
            num = int(a.get("num"))
        except (TypeError, ValueError):
            continue
        by_num[num] = a
    items = []
    section_scores = {}
    section_full = {}
    total = 0.0
    full = 0.0
    wrong_count = 0
    review_count = 0
    wrong_list = []
    for std in standards:
        num = int(std["num"])
        section = std.get("section") or ""
        kind = std.get("kind") or "单词"
        points = float(points_per_q)
        ans = by_num.get(num) or {}
        written = ans.get("text") or ""
        confidence = ans.get("confidence") or "中"
        if kind == "词组":
            res = grade_phrase(written, std["text"], mode=mode,
                               partial_credit=partial_credit,
                               variants=std.get("variants"), points=points)
        else:
            res = grade_word(written, std["text"], mode=mode,
                             variants=std.get("variants"), points=points)
        score = float(res["score"])
        verdict = res["verdict"]
        # 识别置信度低的题，即使判对也进复核（模型自己拿不准的要人看一眼）
        needs_review = verdict == "review" or confidence == "低"
        if verdict == "review":
            review_count += 1
        elif needs_review:
            review_count += 1
        if score < points:
            wrong_count += 1
            wrong_list.append({
                "qnum": num,
                "section": section,
                "standard": std["text"],
                "written": written,
                "reason": res["reason"],
            })
        section_scores[section] = section_scores.get(section, 0.0) + score
        section_full[section] = section_full.get(section, 0.0) + points
        total += score
        full += points
        items.append({
            "qnum": num,
            "section": section,
            "kind": kind,
            "standard": std["text"],
            "written": written,
            "score": score,
            "full": points,
            "confidence": confidence,
            "verdict": verdict,
            "reason": res["reason"],
            "needs_review": needs_review,
        })
    accuracy = (total / full) if full > 0 else 0.0
    return {
        "items": items,
        "section_scores": section_scores,
        "section_full": section_full,
        "total": total,
        "full": full,
        "accuracy": accuracy,
        "wrong_count": wrong_count,
        "review_count": review_count,
        "wrong_list": wrong_list,
    }
