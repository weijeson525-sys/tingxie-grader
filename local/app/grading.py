# -*- coding: utf-8 -*-
"""闭集匹配判分引擎（纯规则，无模型）。

设计依据：~/workspace/your_files/初中英语听写小测自动批改-产品设计-20261114.md 第五节
- 默认严格模式：与标准答案完全一致才算对。
- 编辑距离 1 的不直接判错，进复核标“疑似笔误”，由老师一键定。
- 词组题按词切分逐词比对；词序错判错；少词/多词判错；默认不给部分分。
- 分区计分：每个题型单独计分再相加。

补充的归一化规则（本产品实测后定，见 tests/e2e_report.md）：
- 占位符 "..." / "…" / "--" 不含词义，判分前去掉（"protect ... from" 与
  "protect ... from ..." 等价；"to ... too" 与 "to too" 等价）。
- 括号内容视为可选标注，判分前去掉（标准答案 "spend (in) doing sth" 中
  的 "(in)" 可写可不写；学生写 "(in)" 或不写都对）。
- "sb." / "sth." 展开为 someone/something（与云端版 grader.py 一致，
  2026-11-15 对齐：标准答案常写 someone/something、学生常写 sb./sth.，
  统一展开才不会误判错；两边都展开，旧的 sb/sth 短形式照样对得上）。
- 缩写与完整形式等价（don't = do not）。
"""

import re

# 常见缩写展开（小写键）
CONTRACTIONS = {
    "don't": "do not", "doesn't": "does not", "didn't": "did not",
    "can't": "can not", "couldn't": "could not", "won't": "will not",
    "wouldn't": "would not", "isn't": "is not", "aren't": "are not",
    "wasn't": "was not", "weren't": "were not", "hasn't": "has not",
    "haven't": "have not", "hadn't": "had not", "mustn't": "must not",
    "i'm": "i am", "you're": "you are", "he's": "he is", "she's": "she is",
    "it's": "it is", "we're": "we are", "they're": "they are",
    "what's": "what is", "that's": "that is", "there's": "there is",
    "i've": "i have", "we've": "we have", "they've": "they have",
    "i'll": "i will", "you'll": "you will", "he'll": "he will",
    "she'll": "she will", "it'll": "it will", "we'll": "we will",
    "they'll": "they will", "here's": "here is", "let's": "let us",
    "i'd": "i would", "you'd": "you would", "he'd": "he would",
    "she'd": "she would", "we'd": "we would", "they'd": "they would",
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


_PLACEHOLDERS = ("...", "…", "--", "..")


def levenshtein(a, b):
    """字符级编辑距离（标准动态规划）。"""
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


def normalize(text):
    """判分前标准化：小写、去括号标注、去占位符、展缩写、去句末标点。"""
    if text is None:
        return ""
    t = text.strip().lower()
    t = t.replace("’", "'")
    # 括号内容（可选标注）整体去掉
    t = re.sub(r"\([^)]*\)", " ", t)
    # 占位符去掉
    for ph in _PLACEHOLDERS:
        t = t.replace(ph, " ")
    # sb./sth. 展开为 someone/something（与云端版一致；带不带句点都展开）
    t = re.sub(r"\bsb\.?", "someone", t)
    t = re.sub(r"\bsth\.?", "something", t)
    # 去除句末及残留标点（保留词内连字符与撇号）
    t = re.sub(r"[.,:;?!。；：、]+", " ", t)
    # 展开缩写（有歧义者取首义；多义比对走 normalize_variants）
    words = t.split()
    words = [AMBIGUOUS_CONTRACTIONS[w][0]
             if w in AMBIGUOUS_CONTRACTIONS
             else CONTRACTIONS.get(w, w) for w in words]
    t = " ".join(words)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def normalize_variants(text):
    """标准化变体集合：有歧义缩写按全部义项展开（上限 32 种组合）。"""
    if text is None:
        return set()
    t = str(text).strip().lower().replace("’", "'")
    t = re.sub(r"\([^)]*\)", " ", t)
    for ph in _PLACEHOLDERS:
        t = t.replace(ph, " ")
    t = re.sub(r"\bsb\.?","someone", t)
    t = re.sub(r"\bsth\.?","something", t)
    t = re.sub(r"[.,:;?!。；：、]+", " ", t)
    combos = [[]]
    for w in t.split():
        opts = AMBIGUOUS_CONTRACTIONS.get(w)
        if opts:
            combos = [c + [o] for c in combos for o in opts][:32]
        else:
            combos = [c + [CONTRACTIONS.get(w, w)] for c in combos]
    return {re.sub(r"\s+", " ", " ".join(c)).strip()
            for c in combos if c}


def tokenize(text):
    """标准化后按词切分。"""
    n = normalize(text)
    return n.split() if n else []


def grade_item(key, answer):
    """判一题。

    返回 dict：
      verdict: 'correct' | 'wrong' | 'review'
      reason: 中文说明（判错/复核原因）
      detail: 机器可读细节（差异词对、编辑距离等）
    """
    key_toks = tokenize(key)
    ans_toks = tokenize(answer)
    if not ans_toks:
        return {"verdict": "wrong", "reason": "未作答",
                "detail": {"key": key_toks, "answer": ans_toks}}
    if key_toks == ans_toks or (
            normalize_variants(key) & normalize_variants(answer)):
        return {"verdict": "correct", "reason": "",
                "detail": {"key": key_toks, "answer": ans_toks}}
    if len(key_toks) != len(ans_toks):
        if len(ans_toks) < len(key_toks):
            reason = "少词（%d词/应%d词）" % (len(ans_toks), len(key_toks))
        else:
            reason = "多词（%d词/应%d词）" % (len(ans_toks), len(key_toks))
        return {"verdict": "wrong", "reason": reason,
                "detail": {"key": key_toks, "answer": ans_toks}}
    # 词数相同，逐词比对
    diffs = []
    for kw, aw in zip(key_toks, ans_toks):
        if kw != aw:
            diffs.append((kw, aw, levenshtein(kw, aw)))
    if len(diffs) == 1:
        kw, aw, d = diffs[0]
        if d == 1:
            return {"verdict": "review",
                    "reason": "疑似笔误：%s → %s（差1个字母）" % (aw, kw),
                    "detail": {"key": key_toks, "answer": ans_toks,
                               "diff": diffs}}
    reason = "、".join("%s→%s" % (aw, kw) for kw, aw, _ in diffs)
    return {"verdict": "wrong", "reason": "用词不对：" + reason,
            "detail": {"key": key_toks, "answer": ans_toks, "diff": diffs}}


def grade_paper(quiz, answers):
    """判一份答卷。

    quiz: {"name": str, "sections": [{"name": str, "items": [题号...]}], 
           "keys": {题号: 标准答案}}
    answers: {题号: 识别文本}
    返回：每题判定、分區分、总分、复核队列。
    """
    results = {}
    for no, key in quiz["keys"].items():
        r = grade_item(key, answers.get(no, ""))
        r["no"] = no
        r["key"] = key
        r["answer"] = answers.get(no, "")
        results[no] = r
    section_scores = {}
    for sec in quiz["sections"]:
        total = len(sec["items"])
        got = sum(1 for no in sec["items"]
                  if results[no]["verdict"] == "correct")
        review_n = sum(1 for no in sec["items"]
                       if results[no]["verdict"] == "review")
        section_scores[sec["name"]] = {
            "got": got, "total": total, "review": review_n}
    total_got = sum(s["got"] for s in section_scores.values())
    total_n = sum(s["total"] for s in section_scores.values())
    review_q = [results[no] for no in sorted(results)
                if results[no]["verdict"] == "review"]
    wrong_list = [results[no] for no in sorted(results)
                  if results[no]["verdict"] == "wrong"]
    return {
        "results": results,
        "section_scores": section_scores,
        "score": total_got,
        "total": total_n,
        "review_queue": review_q,
        "wrong_list": wrong_list,
    }


def apply_review(paper_result, no, correct):
    """老师在复核队列里点 ✓/✗ 后更新分数。

    correct=True 表示老师判定该题实际是对的。
    """
    r = paper_result["results"][no]
    if r["verdict"] != "review":
        return paper_result
    r["verdict"] = "correct" if correct else "wrong"
    r["reviewed"] = True
    # 重算分區分与总分
    for sec_name, s in paper_result["section_scores"].items():
        pass  # 分區重算在调用方按 results 重做；这里只更新总数
    paper_result["score"] = sum(
        1 for v in paper_result["results"].values()
        if v["verdict"] == "correct")
    paper_result["review_queue"] = [
        v for v in paper_result["review_queue"] if v["no"] != no]
    if not correct:
        paper_result["wrong_list"].append(r)
        paper_result["wrong_list"].sort(key=lambda v: v["no"])
    return paper_result


def recompute_sections(quiz, paper_result):
    """按当前 results 重算分區分（复核后调用）。"""
    for sec in quiz["sections"]:
        total = len(sec["items"])
        got = sum(1 for no in sec["items"]
                  if paper_result["results"][no]["verdict"] == "correct")
        review_n = sum(1 for no in sec["items"]
                       if paper_result["results"][no]["verdict"] == "review")
        paper_result["section_scores"][sec["name"]] = {
            "got": got, "total": total, "review": review_n}
    paper_result["score"] = sum(
        s["got"] for s in paper_result["section_scores"].values())
    return paper_result
