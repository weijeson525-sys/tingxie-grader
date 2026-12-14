# -*- coding: utf-8 -*-
"""闭集切分单元验证：用已保存的 OCR 原始输出跑切分＋判分，不调模型。

用法：cd ~/workspace/projects/tingxie-local && python -m tests.test_segmentation
预期（v6 保存输出，真值按老板「222」真正答案 A 12、B 6、C 10）：预处理图
A 11/15 自动分＋1 复核（A-3 protact）、B 6/15、C 10/15；原始照片 A 12/15、
B 6/15、C 9/15＋2 复核（C-9 缺 s、C-10 enlourage 误读）；与地面真值差 ≤1；
每张解析 ≥12/15 题。另有替写回溯合成用例（Q10/Q11/Q12 切分正确）。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.grading import grade_paper
from app.quiz_data import QUIZ_KEYS, STUDENT_TRUTH
from app.segmentation import segment_with_report

TEST_DIR = os.path.expanduser(
    "~/workspace/lab/evidence/vision-grading-test-20261114")
QUIZ = {"name": "听写小测·词组15题（实测卷）",
        "sections": [{"name": "词组", "items": list(range(1, 16))}],
        "keys": QUIZ_KEYS}


def check(out_file, label):
    with open(os.path.join(TEST_DIR, out_file), encoding="utf-8") as f:
        raw = f.read()
    sheet = out_file[0]
    segments, report = segment_with_report(raw, QUIZ_KEYS)
    result = grade_paper(QUIZ, segments)
    parsed = len(segments)
    truth = STUDENT_TRUTH[sheet]
    score = result["score"]
    exp = sum(1 for v in truth.values() if v)
    print("%s：解析 %d/15 题，自动分 %d/15，真值 %d/15，复核 %d 道"
          % (label, parsed, score, exp, len(result["review_queue"])))
    bad = []
    for no in range(1, 16):
        r = result["results"][no]
        got = r["verdict"] == "correct"
        if got != truth[no] and r["verdict"] != "review":
            bad.append("%d(判%s/应%s，识别：%r)" % (
                no, r["verdict"], "对" if truth[no] else "错",
                r["answer"]))
        elif r["verdict"] == "review":
            bad.append("%d(复核：%s，识别：%r)" % (no, r["reason"], r["answer"]))
    if bad:
        print("  差异：%s" % "；".join(bad))
    missing = [no for no in range(1, 16) if not report[no]["anchored"]]
    if missing:
        print("  未锚定：%s" % missing)
    return parsed, score, exp


def test_substituted_word():
    """替写回溯：key "solve a problem"，学生写 "solve the problem"
    （"a"→"the"替写）＋划掉的 cause 残留——Q11 的回溯不能被一次替写
    打断，否则 "cause solve the" 会被算进 Q10 导致 Q10 判错
    （2026-11-15 亲核 e2e 时发现：A/C 卷 Q10 因此各丢 1 分）。"""
    keys = {10: "encourage sb. to do sth", 11: "solve a problem",
            12: "cause sb. to do sth"}
    raw = ("encourage sb to do sth cause solve the problem "
           "cause sb to do sth")
    segments, _ = segment_with_report(raw, keys)
    assert segments.get(10) == "encourage sb to do sth", segments
    assert segments.get(11) == "solve the problem", segments
    assert segments.get(12) == "cause sb to do sth", segments
    print("替写回溯：通过（Q10/Q11/Q12 切分正确）")
    return True


def main():
    ok = True
    try:
        test_substituted_word()
    except AssertionError as e:
        print("替写回溯：失败：%s" % (e,))
        ok = False
    for sheet in "ABC":
        parsed, score, exp = check("%s-ppocrv6-out.txt" % sheet,
                                   "%s卷 v6 预处理图" % sheet)
        if parsed < 12 or abs(score - exp) > 1:
            ok = False
    print("--- v6 原始照片（行顺序可能错位，_reorder_lines 覆盖） ---")
    for sheet in "ABC":
        parsed, score, exp = check("%s-raw-v6-out.txt" % sheet,
                                   "%s卷 v6 原始照片" % sheet)
        if parsed < 12 or abs(score - exp) > 1:
            ok = False
    print("--- v5 对照（回退路径，只看不崩、解析题数） ---")
    for sheet in "ABC":
        parsed, score, exp = check("%s-paddleocr-classic-out.txt" % sheet,
                                   "%s卷 v5" % sheet)
        if parsed < 10:
            print("  注意：v5 %s卷解析仅 %d 题" % (sheet, parsed))
    print("v6 单元验证：%s" % ("通过" if ok else "未达标"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
