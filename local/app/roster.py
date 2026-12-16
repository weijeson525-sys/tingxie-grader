"""花名册匹配：姓名模糊匹配（编辑距离/拼音）+ 学号二次确认。

依据产品设计 5.2 节：姓名+学号双保险，只要一个能对上就能认人；
两个都认不出才进人工复核。学生只写名不写姓、同音字、潦草字都靠这套规则兜底。
（复用隔壁云端版 roster.py，仅改 edit_distance 的导入来源为本地 grading。）
"""

import csv
import io
import re

from .grading import levenshtein as edit_distance

# 姓名相似度阈值：达到即直接认人；介于两者之间进复核并给候选；低于则认不出
ACCEPT_SIM = 0.75
REVIEW_SIM = 0.5

# 姓名里要去掉的杂字符（含全角方括号 U+3010/U+3011，用 chr 拼装，勿写字面）
_NAME_STRIP = set("·•.。,，、；;：:（）()[]") | {chr(0x3010), chr(0x3011)}


def _pinyin_of(name):
    """取姓名的拼音（不带声调）。pypinyin 没装时返回 None，调用方跳过拼音比对。"""
    try:
        from pypinyin import lazy_pinyin
    except ImportError:
        return None
    try:
        return "".join(lazy_pinyin(name))
    except Exception:
        return None


def _pinyin_initials(name):
    """取姓名的拼音首字母，如“郑梓琳”对应“zzl”。"""
    try:
        from pypinyin import lazy_pinyin, Style
    except ImportError:
        return None
    try:
        return "".join(lazy_pinyin(name, style=Style.FIRST_LETTER))
    except Exception:
        return None


def normalize_name(text):
    """姓名标准化：去空白与常见标点。"""
    if text is None:
        return ""
    return "".join(ch for ch in str(text).strip()
                   if ch not in _NAME_STRIP and not ch.isspace())


def normalize_no(text):
    """学号标准化：只留数字与字母。"""
    if text is None:
        return ""
    return re.sub(r"[^0-9A-Za-z]", "", str(text).strip())


def load_roster_csv(path):
    """读花名册 CSV，返回 (rows, skipped)。

    rows 为 [{"name": 姓名, "student_no": 学号}]。支持两种格式：
    带表头（姓名/学号，或 name/no），或无表头两列（第一列姓名，第二列学号）。
    skipped 为跳过的坏行数。
    """
    rows = []
    skipped = 0
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        content = f.read()
    reader = csv.reader(io.StringIO(content))
    lines = [r for r in reader if r and any((c or "").strip() for c in r)]
    if not lines:
        return rows, skipped
    header = [c.strip() for c in lines[0]]
    has_header = any(h in ("姓名", "name", "Name", "学生姓名") for h in header) or \
        any(h in ("学号", "no", "No", "NO", "student_no", "号数") for h in header)
    start = 1 if has_header else 0
    name_idx, no_idx = 0, 1
    if has_header:
        for i, h in enumerate(header):
            if h in ("姓名", "name", "Name", "学生姓名"):
                name_idx = i
            if h in ("学号", "no", "No", "NO", "student_no", "号数"):
                no_idx = i
    for r in lines[start:]:
        try:
            name = normalize_name(r[name_idx])
            no = normalize_no(r[no_idx])
        except IndexError:
            skipped += 1
            continue
        if not name or not no:
            skipped += 1
            continue
        rows.append({"name": name, "student_no": no})
    return rows, skipped


def _name_similarity(a, b):
    """姓名相似度 0~1：1 - 编辑距离 / 较长者长度。

    特殊规则：一方是另一方后缀且长度>=2 时（如只写名“梓琳”对“郑梓琳”）
    直接给 0.85，因为学生只写名是常态。
    """
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if len(a) >= 2 and (a.endswith(b) or b.endswith(a)):
        return 0.85
    dist = edit_distance(a, b)
    return 1.0 - dist / max(len(a), len(b))


def match_student(name, student_no, roster):
    """把识别出的姓名/学号对到花名册上。

    参数：
      name: 识别出的姓名（可能含同音字/只写名/潦草误读）
      student_no: 识别出的学号（可能缺失或误读）
      roster: [{"name": 姓名, "student_no": 学号}]
    返回 dict：
      name / student_no：匹配到的学生（认不出时为识别原值）
      confidence：高/中/低/无
      needs_review：是否需要人工复核
      candidates：候选 Top 3（姓名/学号/相似度），供复核页点选
    规则：学号精确命中最优先；姓名精确命中次之；否则综合姓名相似度、
    拼音全等/首字母全等、学号子串/编辑距离 1 打分。
    """
    name = normalize_name(name)
    student_no = normalize_no(student_no)
    empty = {"name": name, "student_no": student_no, "confidence": "无",
             "needs_review": True, "candidates": []}
    if not roster:
        return empty

    # 1) 学号精确命中：最可靠，直接认人
    if student_no:
        for s in roster:
            if normalize_no(s.get("student_no")) == student_no:
                return {"name": s["name"], "student_no": s["student_no"],
                        "confidence": "高", "needs_review": False, "candidates": []}
    # 2) 姓名精确命中
    if name:
        for s in roster:
            if normalize_name(s.get("name")) == name:
                return {"name": s["name"], "student_no": s["student_no"],
                        "confidence": "高", "needs_review": False, "candidates": []}

    # 3) 打分：姓名相似度 + 拼音 + 学号
    name_py = _pinyin_of(name) if name else None
    name_init = _pinyin_initials(name) if name else None
    scored = []
    for s in roster:
        rname = normalize_name(s.get("name"))
        rno = normalize_no(s.get("student_no"))
        score = _name_similarity(name, rname) if name else 0.0
        if name and name_py:
            rpy = _pinyin_of(rname)
            if rpy and rpy == name_py:
                score = max(score, 0.9)  # 同音字：拼音全等
            elif name_init:
                rinit = _pinyin_initials(rname)
                if rinit and rinit == name_init:
                    score = max(score, 0.8)
        if student_no and rno:
            if student_no in rno or rno in student_no:
                score = max(score, 0.7)
            elif len(student_no) >= 2 and len(rno) >= 2 \
                    and edit_distance(student_no, rno) == 1:
                score = max(score, 0.65)  # 学号一位误读
        scored.append((score, s))
    scored.sort(key=lambda x: -x[0])
    top = scored[:3]
    candidates = [{"name": s["name"], "student_no": s["student_no"],
                   "similarity": round(sc, 2)} for sc, s in top if sc > 0]
    best_score, best = top[0]
    # 最高分并列或与次高分太接近（如拼音首字母同为 0.8 的两人）：
    # 按列表顺序自动认人会记错成绩，必须进人工复核
    if best_score >= ACCEPT_SIM and len(top) > 1 \
            and top[1][0] >= best_score - 0.1:
        return {"name": best["name"], "student_no": best["student_no"],
                "confidence": "低", "needs_review": True,
                "candidates": candidates}
    if best_score >= ACCEPT_SIM:
        return {"name": best["name"], "student_no": best["student_no"],
                "confidence": "中", "needs_review": False, "candidates": candidates}
    if best_score >= REVIEW_SIM:
        return {"name": best["name"], "student_no": best["student_no"],
                "confidence": "低", "needs_review": True, "candidates": candidates}
    return empty
