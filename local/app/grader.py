# -*- coding: utf-8 -*-
"""判分引擎（云端兼容接口，本地 grading.py 为核）。

本模块提供与隔壁云端版 grader.py 相同的调用接口
（grade_paper(answers, standards, mode, partial_credit, points_per_q)，
返回 items / section_scores / total / full / accuracy / wrong_count /
review_count / wrong_list），供新版 app/app.py（云端界面底版）调用；
逐题判定核心复用 app/grading.py 的 grade_item / normalize，不另写
一套比对逻辑。云端语义层（本模块实现）：判分模式
（strict / loose / loose_review）、可接受变体、词组部分分、
中文/占位符拒判、词序错误说明、低置信度进复核。

与云端 grader.py 的行为差异（有意保留的本地口径）：
- normalize 在 grading.py：括号内容视为可选标注去掉（云端不去，
  标准答案 "spend (in) doing sth" 的 "(in)" 在云端会算一个词）；
  sb./sth. 展开为 someone/something、"..." 占位符去掉，两边已对齐
  （2026-11-15）。
- 单词题写成多词时（如标准 apple、学生写 apple pie），本地
  grade_item 按词数不同判错；云端 grade_word 按整串编辑距离判，
  极端情况下（只差一个空格）会进复核。 verdict 在常规数据上一致。
- 错因理由保留本地文案（"少词（1词/应2词）"、"疑似笔误：X → Y"），
  比云端统一的"拼写有误"更具体；verdict 一致。
"""

import re

from .grading import grade_item, levenshtein, normalize, normalize_variants

# 云端 grader.edit_distance 的本地同名（roster/ocr 沿用此名）。
edit_distance = levenshtein

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_PLACEHOLDER_RE = re.compile(r"_{2,}|…{1,}|？{2,}|[×✗？]{1,}")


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


def _precheck(written, standard, variants):
    """判题前的公共检查。返回 (verdict, score, reason) 或 None（继续比对）。

    空答案、含中文/占位符、与标准答案或任一变体完全一致，都在这里定。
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
    if (normalize_variants(w_raw) & normalize_variants(s_raw)
            or normalize_variants(w_raw) & _norm_variants(variants)):
        return {"score": None, "verdict": "correct", "reason": ""}
    return None


def grade_word(written, standard, mode="loose_review", variants=None,
               points=1.0):
    """判一道单词题（核心走 grading.grade_item，模式层按云端口径）。

    返回 dict：score（得分）、verdict（correct / wrong / review）、
    reason（给老师看的判分说明）。
    """
    pre = _precheck(written, standard, variants)
    if pre is not None:
        if pre["verdict"] == "correct":
            pre["score"] = float(points)
        return pre
    res = grade_item(standard, written)
    if res["verdict"] == "review":
        if mode == "strict":
            return {"score": 0.0, "verdict": "wrong", "reason": "拼写有误"}
        if mode == "loose":
            return {"score": float(points), "verdict": "correct",
                    "reason": "差一个字母，宽松判对"}
        return {"score": 0.0, "verdict": "review", "reason": res["reason"]}
    if res["verdict"] == "wrong":
        return {"score": 0.0, "verdict": "wrong", "reason": res["reason"]}
    return {"score": float(points), "verdict": "correct", "reason": ""}


def grade_phrase(written, standard, mode="loose_review", partial_credit=False,
                 variants=None, points=1.0):
    """判一道词组题（核心走 grading.grade_item，模式/部分分按云端口径）。

    按词切分逐词比对：词序错判错，少词/多词判错；单个词差一个字母时，
    宽松复核模式下进复核。部分分打开时，对一半以上的词给 0.5 分。
    """
    pre = _precheck(written, standard, variants)
    if pre is not None:
        if pre["verdict"] == "correct":
            pre["score"] = float(points)
        return pre
    res = grade_item(standard, written)
    if res["verdict"] == "wrong":
        w_words = normalize(written).split()
        s_words = normalize(standard).split()
        reason = res["reason"]
        if sorted(w_words) == sorted(s_words) and w_words != s_words:
            reason = "词序错误"
        if partial_credit:
            n = max(len(w_words), len(s_words))
            pos_correct = sum(
                1 for i in range(min(len(w_words), len(s_words)))
                if w_words[i] == s_words[i])
            if n > 0 and pos_correct / n >= 0.5:
                return {"score": 0.5 * float(points), "verdict": "wrong",
                        "reason": "部分词正确，给一半分"}
        return {"score": 0.0, "verdict": "wrong", "reason": reason}
    if res["verdict"] == "review":
        if mode == "strict":
            return {"score": 0.0, "verdict": "wrong", "reason": "一词拼写有误"}
        if mode == "loose":
            return {"score": float(points), "verdict": "correct",
                    "reason": "一词差一个字母，宽松判对"}
        return {"score": 0.0, "verdict": "review", "reason": res["reason"]}
    return {"score": float(points), "verdict": "correct", "reason": ""}


def grade_paper(answers, standards, mode="loose_review", partial_credit=False,
                points_per_q=1.0):
    """判一整张试卷（与云端 grader.grade_paper 同接口同返回结构）。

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
