# -*- coding: utf-8 -*-
"""测试小测的标准答案与地面真值（3 张真实学生听写纸）。

标准答案重建方法（见 tests/e2e_report.md）：
1. 两家转写共识：Ministral 3B 与 PaddleOCR-VL 0.9B 各 45 条输出逐题对齐，
   两家一致且拼写符合英语惯用法的取为标准答案。
2. 已知学生错误：家长（主代理）逐条对照片打分确认的学生错误——B-1 be good for、
   B-5 spend to do sth、B-6 look for、B-8 support sb. doing sth、B-9 meet the need、
   B-10 encuragen、B-13 缺 in、B-14 to...too 颠倒、C-9 meet the need、
   C-13 show...interested in、C-15 be difference from、A-2 缺 be——
   这些题的标准答案取其余学生的一致写法。
3. 本文件作者亲读三张 rot.jpg 照片复核：A-2 纸上是划掉的 be＋made of（学生
   最终答案缺 be，判错）；A-11 纸上是划掉的 cause＋solve the problem（按老板
   2026-11-15 00:25 给的「222」真正答案 Solve a problem，判错）。
4. 2026-11-15 00:25 老板给出「222」真正答案：8 题 Support sb in doing sth、
   11 题 Solve a problem，与上面共识重建的两处不一致，以老板答案为准；
   其余 13 题与共识一致。真值随之变为 A 12/15、B 6/15、C 10/15。
   B-10 纸上确为 encuragen（少一个 o）；C-15 纸上确为 be difference from。

照片来源：~/workspace/lab/evidence/vision-grading-test-20261114/A|B|C-rot.jpg
两家转写：同目录 A|B|C-out.txt（Ministral）、A|B|C-paddle-out.txt（PaddleOCR-VL）。
"""

# 标准答案：题号 -> 答案（括号为可选标注，占位符 ... 不计词义）
QUIZ_KEYS = {
    1: "be good at",
    2: "be made of",
    3: "protect ... from",
    4: "get wet",
    5: "spend (in) doing sth",
    6: "look up",
    7: "lock the door",
    8: "support sb. in doing sth",
    9: "meet the needs",
    10: "encourage sb. to do sth",
    11: "solve a problem",
    12: "cause sb. to do sth",
    13: "show great interest in",
    14: "too ... to",
    15: "be different from",
}

QUIZ = {
    "name": "听写小测·词组15题（实测卷）",
    "sections": [{"name": "词组", "items": list(range(1, 16))}],
    "keys": QUIZ_KEYS,
}

# 学生在纸上实际写的内容（作者亲读照片逐字抄录，划掉的内容不计入）
STUDENT_WRITING = {
    # A = 3号学生
    "A": {
        1: "be good at",
        2: "made of",                       # be 被划掉，最终答案缺 be
        3: "protect ... from",
        4: "get wet.",
        5: "spend (in) doing sth",
        6: "look up",
        7: "lock the door",
        8: "support sb. to do sth",
        9: "meet the needs",
        10: "encourage sb to do sth",
        11: "solve the problem",            # cause 被划掉
        12: "cause sb. to do sth",
        13: "show great interest in",
        14: "too ... to.",
        15: "be different from",
    },
    # B = 2号学生
    "B": {
        1: "be good for",
        2: "be made of",
        3: "protect ... from",
        4: "get wet.",
        5: "spend to do sth",
        6: "look for.",
        7: "lock the door.",
        8: "support sb. doing sth",
        9: "meet the need",
        10: "encuragen sb. to do sth",      # 拼写错误：encuragen
        11: "solve the problem.",
        12: "cause sb. to do sth",
        13: "show great interest.",         # 缺 in
        14: "to ... too.",                  # 词序颠倒
        15: "be different from",
    },
    # C = 1号学生
    "C": {
        1: "be good at",
        2: "be made of",
        3: "protect ... from ...",
        4: "get wet.",
        5: "spend (in) doing sth",
        6: "look up",
        7: "lock the door",
        8: "support sb. to do sth",
        9: "meet the need",
        10: "encourage sb. to do sth.",
        11: "solve the problem",
        12: "cause sb. to do sth.",
        13: "show ... interested in",
        14: "too ... to.",
        15: "be difference from",           # difference 应为 different
    },
}

# 地面真值：每题实际对错（True=对）。A 12/15，B 6/15，C 10/15
# （按老板 2026-11-15 00:25 给的「222」真正答案）。
STUDENT_TRUTH = {
    "A": {1: True, 2: False, 3: True, 4: True, 5: True, 6: True, 7: True,
          8: False, 9: True, 10: True, 11: False, 12: True, 13: True,
          14: True, 15: True},
    "B": {1: False, 2: True, 3: True, 4: True, 5: False, 6: False, 7: True,
          8: False, 9: False, 10: False, 11: False, 12: True, 13: False,
          14: False, 15: True},
    "C": {1: True, 2: True, 3: True, 4: True, 5: True, 6: True, 7: True,
          8: False, 9: False, 10: True, 11: False, 12: True, 13: False,
          14: True, 15: False},
}

# 学生姓名（实测卷无姓名行，用编号代替；正式使用时由花名册匹配）
STUDENT_NAMES = {"A": "3号学生", "B": "2号学生", "C": "1号学生"}
