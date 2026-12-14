# -*- coding: utf-8 -*-
"""PP-OCRv6＋闭集切分端到端实测：走新版 grade_images 全流程（云端界面底版）。

用法（须用带 paddleocr 3.7.0 的 venv-classic 跑；gradio/matplotlib 在此打桩，
grade_images 不依赖它们；build_app 由冒烟测试验）：
  cd ~/workspace/projects/tingxie-local
  ~/workspace/lab/evidence/vision-grading-test-20261114/venv-classic/bin/python \\
      -m tests.e2e_v6_test

每张卷跑两遍：原始手机照片（老板实测场景）＋预处理图（-rot.jpg，对照）。
目标：每张解析 ≥12/15 题、自动分与地面真值差 ≤1
（真值 A 12/15、B 6/15、C 10/15，按老板 2026-11-15 00:25 给的「222」真正答案）。另跑一遍 v5 降级路径（A-rot，只看不崩）。

注意：Mac 安装包不装 opencv，透视校正不会跑——这里把 app.ocr.cv2 置空，
按 Mac 实际配置测（venv-classic 里有 cv2，不置空会走一条 Mac 上不存在的路，
实测中它还把 A 卷顶部的"3号"扭成了"35"，导致认人失败）。
rot 图是预处理裁过的，姓名行已被裁掉，不要求认人。
"""
import os
import sys
import tempfile
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# gradio/matplotlib 打桩：grade_images 不依赖它们；venv-classic 里没有。
if "gradio" not in sys.modules:
    try:
        import gradio  # noqa: F401
    except ModuleNotFoundError:
        sys.modules["gradio"] = types.ModuleType("gradio")
if "matplotlib" not in sys.modules:
    try:
        import matplotlib  # noqa: F401
    except ModuleNotFoundError:
        _mpl = types.ModuleType("matplotlib")
        _mpl.use = lambda *a, **k: None
        sys.modules["matplotlib"] = _mpl
        sys.modules["matplotlib.pyplot"] = types.ModuleType("matplotlib.pyplot")
        sys.modules["matplotlib.font_manager"] = types.ModuleType(
            "matplotlib.font_manager")

# 实测数据写临时目录，不污染真实 data/
_TMP = tempfile.mkdtemp(prefix="tingxie-e2e-")
os.environ["TINGXIE_DATA"] = os.path.join(_TMP, "data")
os.environ["TINGXIE_DB"] = os.path.join(_TMP, "data", "tingxie.db")

from app import db  # noqa: E402
from app import ocr as _ocr_mod  # noqa: E402
from app.app import grade_images, quiz_label  # noqa: E402
from app.quiz_data import QUIZ_KEYS, STUDENT_TRUTH  # noqa: E402

# 按 Mac 实际配置跑：不装 opencv，不做透视校正（见模块 docstring）。
_ocr_mod.cv2 = None

TEST_DIR = os.path.expanduser(
    "~/workspace/lab/evidence/vision-grading-test-20261114")
SRC = {
    "A": os.path.expanduser("~/workspace/user/files/8157D691-AEC1-4392-9DF7-C096239EF1C6-photo-4910989F-1A21-4652-8D96-1AFDDAA72D80.jpg"),
    "B": os.path.expanduser("~/workspace/user/files/9FFE8C61-F526-4907-9F8D-602773FDCDF0-photo-7D76C0AB-FC87-4520-9961-49A048478D78.jpg"),
    "C": os.path.expanduser("~/workspace/user/files/4118DFF9-33F9-4DD1-A0D5-ABE39BB4097D-photo-212C8360-9951-4C82-B7EA-56D44D6EC869.jpg"),
}
NAMES = {"A": "3号学生", "B": "2号学生", "C": "1号学生"}
NOS = {"A": "3", "B": "2", "C": "1"}


def setup_demo():
    """建演示小测（词组 1-15 题）＋花名册，返回 quiz_id。"""
    db.init_db()
    answers = [{"num": n, "text": QUIZ_KEYS[n], "variants": [QUIZ_KEYS[n]],
                "section": "词组", "kind": "词组"} for n in range(1, 16)]
    sections = [{"name": "词组", "kind": "词组", "start": 1, "end": 15}]
    quiz_id = db.create_quiz("听写小测·词组15题（实测卷）", "实测班", "作业本",
                             sections, answers, points_per_q=1.0,
                             mode="loose_review", partial_credit=False)
    db.save_roster("实测班", [{"name": "1号学生", "student_no": "1"},
                              {"name": "2号学生", "student_no": "2"},
                              {"name": "3号学生", "student_no": "3"}])
    return quiz_id


def run_one(quiz_id, sheet, image_path, label, use_fallback=False):
    import time
    t0 = time.time()
    choice = quiz_label(db.get_quiz(quiz_id))
    before = {r["id"] for r in db.get_results_for_quiz(quiz_id)}
    last = None
    for y in grade_images([image_path], choice, use_fallback):
        last = y
    dt = time.time() - t0
    if last is None or len(last) != 4:
        print("%s：grade_images 未产出 4 值结果：%r" % (label, last))
        return None
    progress, _cards, _hint, raw = last
    after = db.get_results_for_quiz(quiz_id)
    new = [r for r in after if r["id"] not in before]
    if len(new) != 1:
        print("%s：入库结果 %d 条（预期 1 条），进度：%s"
              % (label, len(new), progress))
        return None
    res = new[0]
    parsed = sum(1 for it in res["items"] if (it["written"] or "").strip())
    truth = STUDENT_TRUTH[sheet]
    exp = sum(1 for v in truth.values() if v)
    name_ok = res["name"] == NAMES[sheet] and res["student_no"] == NOS[sheet]
    print("%s：解析 %d/15 题，自动分 %s/15，真值 %d/15，复核 %d 道，"
          "认人%s（%s/%s），耗时 %.0f 秒"
          % (label, parsed, res["total"], exp, res["review_count"],
             "✓" if name_ok else "✗", res["name"], res["student_no"], dt))
    print("  识别原文：%s" % raw.replace("\n", " / "))
    bad = []
    for it in res["items"]:
        no = it["qnum"]
        got = it["score"] >= it["full"]
        if it["needs_review"] and it["score"] < it["full"]:
            bad.append("%d(复核，识别：%r)" % (no, it["written"]))
        elif got != truth[no]:
            bad.append("%d(判%s/应%s，识别：%r)" % (
                no, "对" if got else "错", "对" if truth[no] else "错",
                it["written"]))
    if bad:
        print("  差异：%s" % "；".join(bad))
    return {"label": label, "parsed": parsed, "score": res["total"],
            "expected": exp, "raw": raw, "seconds": round(dt, 1),
            "name_ok": name_ok}


def main():
    quiz_id = setup_demo()
    ok = True
    for sheet in "ABC":
        r = run_one(quiz_id, sheet, SRC[sheet], "%s卷 原始照片" % sheet)
        if (r is None or r["parsed"] < 12
                or abs(r["score"] - r["expected"]) > 1 or not r["name_ok"]):
            ok = False
    print("--- 预处理图对照（-rot.jpg，姓名行已被裁掉，不要求认人） ---")
    for sheet in "ABC":
        r = run_one(quiz_id, sheet, os.path.join(TEST_DIR, "%s-rot.jpg" % sheet),
                    "%s卷 预处理图" % sheet)
        if (r is None or r["parsed"] < 12
                or abs(r["score"] - r["expected"]) > 1):
            ok = False
    print("--- v5 降级路径（A-rot，只看不崩） ---")
    r = run_one(quiz_id, "A", os.path.join(TEST_DIR, "A-rot.jpg"),
                "A卷 预处理图 v5降级", use_fallback=True)
    if r is None or r["parsed"] < 10:
        print("  注意：v5 降级路径解析仅 %s 题"
              % (r["parsed"] if r else "无结果"))
    print("端到端实测：%s" % ("全部达标" if ok else "有未达标项"))
    print("临时数据：%s" % _TMP)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
