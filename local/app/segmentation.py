# -*- coding: utf-8 -*-
"""闭集切分：把经典 OCR 原始行文本按本次小测的标准答案序列切成逐题文本。

背景（2026-11-15 00:12 老板实测）：经典 PP-OCRv5/v6 逐字引擎的原始文本
里字都在，但旧的 parse_paddle_text 按圈号分题——圈号常读错（⑩→②、
⑮→⑤），且检测器把多题合并成一行，导致题号错位＋同题多次覆盖＋无题号
的行直接丢弃。A 卷解析 5 题仅 1 题对、10 题无法识别。

本模块不用圈号分题（圈号与行首数字只作噪音剥离），而是利用“闭集”：
答案老师提前就知道，学生写的必然是这 15 条短语的某种写法。方法：
  0. 先按内容锚点修复行顺序：原始手机照片上纸张可能倾斜，检测器
     返回的行顺序可能错位（实测 B 卷原始照片：含第 5 题的
     "⑤ spend to do sth" 行被排在含 6/7/8 题的行之后，导致顺序找锚
     连锁错位，B 卷自动分只剩 3/15）。每行按它含有的最小题号锚点
     排序；不含锚点的行继承上一行的键值（保持相对位置）。已排好序
     的文本这一步是 no-op。
  1. 把原始文本按阅读顺序展成词流（去圈号、去独立数字、省略号拆成空格）。
  2. 每题选一个最具区分度的词作锚点（如 protect、encourage），按题号
     顺序在词流里模糊找锚（编辑距离 ≤1 或 difflib ≥0.8，或合并词包含）。
  3. 相邻锚点之间切分；切分结果保留学生原文，绝不拿标准答案替换。
  4. 收尾清理只做两件 OCR 伪影修复：拆开被 OCR 合并的词（dosth→do sth，
     用答案词表作词典拆分）；去掉与本题括号可选标注相符的误读词
     （如 "(in)" 被读成 "lin)"）。
  5. 锚点找不到的题留空（未识别），不硬凑。

判分仍走 grading.py；本模块只负责“哪段文字属于哪一题”。
"""

import difflib
import re

CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"

# 锚点不选的词：太通用，没有区分度。
STOPWORDS = {"be", "to", "do", "sb", "sth", "the", "a", "an"}

# 锚点搜索窗口（词数）：一题约 2-5 词，40 词足够覆盖“上一题锚点丢了”
# 时跳过一整题再找下一题，又不至于跑到卷尾去误配。
SEARCH_WINDOW = 40

# 切分跨度上限：答案词数＋这么多 slack，避免锚点缺失时一题吞掉整段。
SPAN_SLACK = 3


def levenshtein(a, b):
    """字符级编辑距离（与 grading.levenshtein 同实现，本模块自给自足）。"""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if la == 0:
        return lb
    if lb == 0:
        return la
    prev = list(range(lb + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[lb]


def _norm_token(tok):
    """匹配用形式：小写、只留字母（"sb."→"sb"、"lin)"→"lin"）。"""
    return re.sub(r"[^a-z]", "", tok.lower())


def _clean_token(tok):
    """输出用形式：去圈号、去首尾非字母（"⑤spend"→"spend"、"wet."→"wet"、
    "(4too"→"too"）。词内字符不动。"""
    t = "".join(c for c in tok if c not in CIRCLED)
    t = re.sub(r"^[^A-Za-z]+", "", t)
    t = re.sub(r"[^A-Za-z]+$", "", t)
    return t


def tokenize_raw(text):
    """原始 OCR 文本 → 按阅读顺序的词流（输出用形式）。

    省略号先拆成空格（"too…to." 拆成 "too" "to."），独立数字与纯标点
    词丢掉（多为误读的圈号），单字母 O/o 也丢掉（⑤ 等圈号常被读成 O，
    听写答案里没有单字母 O；单字母 a/I 不丢，"solve a problem" 里有 a），
    其余词保留原文。
    """
    t = text.replace("…", " ").replace("...", " ").replace("..", " ")
    out = []
    for raw in t.split():
        c = _clean_token(raw)
        if not c:
            continue
        if c.isdigit():
            continue
        if not re.search(r"[A-Za-z]", c):
            continue
        if len(c) == 1 and c in "Oo":
            continue
        out.append(c)
    return out


def _answer_words(key):
    """标准答案 → (词表, 括号可选词表)，均为匹配用形式。

    占位符 "..." 不含词义，去掉；括号内容是可选标注，单独记下来
    （切分清理时用），不计入主词表。
    """
    paren_words = []
    for p in re.findall(r"\(([^)]*)\)", key):
        paren_words.extend(_norm_token(w) for w in p.split())
    main = re.sub(r"\([^)]*\)", " ", key)
    main = main.replace("…", " ").replace("...", " ").replace("..", " ")
    words = [_norm_token(w) for w in main.split()]
    return [w for w in words if w], [w for w in paren_words if w]


def _word_match(tok, word):
    """OCR 词 tok 是否命中答案词 word（模糊匹配）。

    命中条件任一：相等；编辑距离 ≤1；difflib 比值 ≥0.8；
    合并词包含答案词（"protectfrom" 含 "protect"）；截断词是答案词
    的子串（"protec" 在 "protect" 里，差 ≤2 字母）。
    """
    if not tok or not word:
        return False
    if tok == word:
        return True
    if levenshtein(tok, word) <= 1:
        return True
    if difflib.SequenceMatcher(None, tok, word).ratio() >= 0.8:
        return True
    if len(word) >= 3 and word in tok and len(tok) - len(word) <= 6:
        return True
    if len(tok) >= 3 and tok in word and len(word) - len(tok) <= 2:
        return True
    return False


def _word_match_strict(tok, word):
    """严格匹配（只用于切分首尾修剪，避免 "to" 误配 "too"）：
    相等，或 difflib ≥0.9，或合并词包含。"""
    if not tok or not word:
        return False
    if tok == word:
        return True
    if difflib.SequenceMatcher(None, tok, word).ratio() >= 0.9:
        return True
    if len(word) >= 3 and word in tok and len(tok) - len(word) <= 6:
        return True
    return False


def _word_match_whole(tok, word):
    """整词匹配（不含子串规则）：相等、编辑距离 ≤1、difflib ≥0.8。
    用于“这个词本身是不是某个词表词（或其误读）”的判断，避免
    "dosth" 因包含 "sth" 而被误判为已有词、导致合并词拆分不触发。"""
    if not tok or not word:
        return False
    if tok == word:
        return True
    if levenshtein(tok, word) <= 1:
        return True
    return difflib.SequenceMatcher(None, tok, word).ratio() >= 0.8


def _split_merged(tok, vocab):
    """把 OCR 合并的词按答案词表拆开（"dosth"→["do", "sth"]、
    "protectfrom"→["protect", "from"]）。拆不开返回 None。

    只拆“不像任何词表词”的词（本身已是词表词或其误读的不拆，
    如 "encuragen"、"doing"），避免把真词拆坏。
    """
    if len(tok) < 4:
        return None
    for w in vocab:
        if _word_match_whole(tok, w):
            return None
    n = len(tok)
    dp = [None] * (n + 1)
    dp[0] = []
    for i in range(1, n + 1):
        for j in range(0, i):
            if dp[j] is not None and i - j >= 2 and tok[j:i] in vocab:
                dp[i] = dp[j] + [tok[j:i]]
                break
    if dp[n] is not None and len(dp[n]) >= 2:
        return dp[n]
    return None


def _trim_span(span_norms, later_anchors, earlier_anchors):
    """修剪切分段的首尾：去掉属于别的题的漏网词。

    尾部：严格匹配任一后续题锚点的词逐个去掉（典型是被划掉又读进来
    的词，如 A-11 的 "cause" 漏进第 10 题段尾）。
    首部：严格匹配任一先前题锚点的词逐个去掉（防御性，很少触发）。
    """
    span = list(span_norms)
    # 返回 (保留的下标范围, 修掉的词)，调用方用下标切原词
    lo, hi = 0, len(span)
    while hi > lo and any(_word_match_strict(span[hi - 1], a)
                          for a in later_anchors):
        hi -= 1
    while hi > lo and any(_word_match_strict(span[lo], a)
                          for a in earlier_anchors):
        lo += 1
    return lo, hi


def _reorder_lines(raw_text, keys):
    """按内容锚点修复 OCR 行顺序（见模块 docstring 第 0 步）。

    每行取它含有的最小题号主锚点作排序键；不含锚点的行继承上一行
    的键（保持相对位置，不被推到卷尾）。稳定排序，同键行保持原顺序。
    短锚点（≤3 字母，如 "too"）只认精确匹配，避免 "to" 误配 "too"
    把碎行错排到卷尾。
    """
    lines = [ln for ln in raw_text.splitlines() if ln.strip()]
    if len(lines) <= 1:
        return raw_text
    items = sorted(keys)
    info = {}
    df = {}
    for no in items:
        words, _ = _answer_words(keys[no])
        info[no] = words
        for w in set(words):
            df[w] = df.get(w, 0) + 1
    primary = {}
    for no in items:
        cands = [w for w in info[no] if w not in STOPWORDS]
        if cands:
            cands.sort(key=lambda w: (df.get(w, 99), -len(w),
                                      info[no].index(w)))
            primary[no] = cands[0]
        elif info[no]:
            primary[no] = info[no][0]

    def _line_match(tok, anchor):
        if len(anchor) <= 3:
            return tok == anchor
        return _word_match(tok, anchor)

    keyed = []
    last_key = 0
    for ln in lines:
        toks = [_norm_token(t) for t in tokenize_raw(ln)]
        best = None
        for no in items:
            a = primary.get(no)
            if a and any(_line_match(t, a) for t in toks):
                best = no
                break
        if best is not None:
            last_key = best
        keyed.append((last_key, ln))
    keyed.sort(key=lambda kl: kl[0])
    return "\n".join(ln for _k, ln in keyed)


def segment_with_report(raw_text, keys):
    """闭集切分（带诊断报告）。

    raw_text: 经典 OCR 原始行文本（按阅读顺序，多行）。
    keys: {题号: 标准答案}。
    返回 (segments, report)：
      segments: {题号: 学生实际书写文本}（未识别的题不出现）。
      report: {题号: {"anchored": bool, "anchor": 锚词或 None,
                      "span_raw": 切分段原文词列表,
                      "trimmed": 修掉的词列表}}。
    """
    raw_text = _reorder_lines(raw_text, keys)
    tokens = tokenize_raw(raw_text)
    norms = [_norm_token(t) for t in tokens]
    items = sorted(keys)

    # 每题词表、括号词、锚点候选（按区分度排序：跨题词频低优先，
    # 其次词长，其次在答案里靠前）。
    info = {}
    df = {}
    for no in items:
        words, paren = _answer_words(keys[no])
        info[no] = (words, paren)
        for w in set(words):
            df[w] = df.get(w, 0) + 1
    anchors = {}
    for no in items:
        words, _ = info[no]
        cands = [(w, idx) for idx, w in enumerate(words)
                 if w not in STOPWORDS]
        cands.sort(key=lambda wi: (df.get(wi[0], 99), -len(wi[0]), wi[1]))
        # 兜底：实词锚点全找不到时（如 v5 把 support 读成 supart），
        # 再用答案里的功能词按顺序试（只在实词全失败时才启用，
        # 顺序搜索保证不会串到别的题）。
        cands.extend((w, idx) for idx, w in enumerate(words)
                     if w in STOPWORDS)
        anchors[no] = cands

    # 答案词表（合并词拆分用）：全部答案词＋括号词。
    vocab = set()
    for no in items:
        words, paren = info[no]
        vocab.update(words)
        vocab.update(paren)
    vocab.update(("sb", "sth"))

    # 第一遍：按题号顺序找锚点位置。
    pos = {}          # 题号 -> 锚点词下标
    used_anchor = {}  # 题号 -> (锚词, 锚词在答案词表里的下标)
    search_from = 0
    for no in items:
        for word, idx in anchors[no]:
            end = min(len(norms), search_from + SEARCH_WINDOW)
            hit = None
            for i in range(search_from, end):
                if _word_match(norms[i], word):
                    hit = i
                    break
            if hit is not None:
                pos[no] = hit
                used_anchor[no] = (word, idx)
                search_from = hit + 1
                break

    found = [no for no in items if no in pos]
    # 切分起点：从锚点往前逐词核对答案里锚词前面的词，核对上的含进来，
    # 核对不上的视为学生漏写（跳过该词，不往前吞上一题的词）。
    # 旧版是盲目退 idx 个词——学生漏写 "be" 时会把上一题的 "at" 吞进来，
    # 导致上一题丢词判错、本题多词判错，一题错变两题错。
    # 2026-11-15 补：核对不上时再看前一个词——学生替写（如 key 的 "a"
    # 处写了 "the"）或 OCR 多读一词时，跳过这一个噪音词继续往前核对；
    # 否则一次替写就会打断整条回溯链，锚点前的词全被算进上一题
    # （实测：key "solve a problem"、学生写 "solve the problem" 时，
    # Q10 被拖进 "cause solve the" 判错）。
    starts = {}
    prev_anchor = -1
    for no in found:
        _word, idx = used_anchor[no]
        words, _paren = info[no]
        start = pos[no]
        j = idx - 1  # 期望词下标（从锚词前一个往前）
        i = pos[no] - 1  # 词流下标
        while j >= 0 and i > prev_anchor:
            if _word_match(norms[i], words[j]):
                start = i
                i -= 1
                j -= 1
            elif (i - 1 > prev_anchor
                    and _word_match(norms[i - 1], words[j])):
                # 流里多了一个词（学生替写/多写，如 key 的 "a" 处学生
                # 写了 "the"，或 OCR 多读一词）：跳过它继续往前核对；
                # 被跳过的词仍留在本段内（学生原文保留）。
                start = i - 1
                i -= 2
                j -= 1
            else:
                j -= 1  # 学生漏写了这个词，跳过，不吃词流里的词
        starts[no] = start
        prev_anchor = pos[no]

    segments = {}
    report = {}
    for k, no in enumerate(found):
        words, paren = info[no]
        end = (starts[found[k + 1]] if k + 1 < len(found)
               else len(tokens))
        end = min(end, starts[no] + len(words) + SPAN_SLACK)
        span = tokens[starts[no]:end]
        span_norms = norms[starts[no]:end]
        later = [used_anchor[j][0] for j in found[k + 1:]]
        earlier = [used_anchor[j][0] for j in found[:k]]
        lo, hi = _trim_span(span_norms, later, earlier)
        trimmed = span[:lo] + span[hi:]
        span = span[lo:hi]
        # 清理：去掉与本题括号可选标注相符的误读词（如 "lin)"~"(in)"），
        # 拆开 OCR 合并的词（如 "dosth"→"do sth"）。
        cleaned = []
        for tok in span:
            n = _norm_token(tok)
            if any(_word_match(n, p) for p in paren):
                trimmed.append(tok)
                continue
            parts = _split_merged(n, vocab)
            if parts:
                cleaned.extend(parts)
            else:
                cleaned.append(tok)
        if cleaned:
            segments[no] = " ".join(cleaned)
        report[no] = {"anchored": True,
                      "anchor": used_anchor[no][0],
                      "span_raw": span,
                      "trimmed": trimmed}
    for no in items:
        if no not in report:
            report[no] = {"anchored": False, "anchor": None,
                          "span_raw": [], "trimmed": []}
    return segments, report


def segment(raw_text, keys):
    """闭集切分（简版接口）：返回 {题号: 学生实际书写文本}。"""
    segments, _report = segment_with_report(raw_text, keys)
    return segments
