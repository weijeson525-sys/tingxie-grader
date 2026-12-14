# -*- coding: utf-8 -*-
"""应用功能冒烟测试（不用浏览器，直接调 app.py 的函数；不跑 OCR 模型）。

流程：建应用（build_app，四页签构造）→ 建小测（create_quiz）→
用学生逐字写法模拟识别结果判分入库（grader + db）→ 刷新成绩
（refresh_results）→ 导出 Excel（do_export_excel）→ 班级分析
（do_analysis）→ 复核队列加载与裁定（load_review_queue/review_decide）
→ 校验分数变化。另验判分对齐（sb→someone）与姓名学号解析。
运行：cd ~/workspace/projects/tingxie-local && ./venv/bin/python -m tests.smoke_test
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 必须在 import app 之前清掉代理变量（见 run.sh 说明）
for v in ("no_proxy", "NO_PROXY", "http_proxy", "https_proxy",
          "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
    os.environ.pop(v, None)

# 冒烟数据写临时目录，不污染真实 data/
_TMP = tempfile.mkdtemp(prefix="tingxie-smoke-")
os.environ["TINGXIE_DATA"] = os.path.join(_TMP, "data")
os.environ["TINGXIE_DB"] = os.path.join(_TMP, "data", "tingxie.db")

from app import db  # noqa: E402
from app.app import (build_app, create_quiz, do_analysis,  # noqa: E402
                     do_export_excel, grade_images, load_review_queue,
                     quiz_label, refresh_quiz_dropdowns, refresh_results,
                     review_decide)
from app.grader import grade_paper, grade_phrase  # noqa: E402
from app.ocr import _parse_name_no  # noqa: E402
from app.quiz_data import QUIZ_KEYS, STUDENT_NAMES, STUDENT_TRUTH, STUDENT_WRITING  # noqa: E402


def main():
    # 1. 建应用（四页签构造＋事件绑定，不断言界面细节，只验能建起来）
    app = build_app()
    assert app is not None
    print("建应用：四页签构造成功。")

    # 2. 建小测（走 create_quiz 全流程：解析答案、定分区、入库）
    answers_text = "\n".join("%d %s" % (n, QUIZ_KEYS[n]) for n in range(1, 16))
    status, _u1, _u2, _u3 = create_quiz(
        "听写小测·词组15题（实测卷）", "实测班", "作业本",
        1, 15, False, 33, 50, answers_text, 1,
        "宽松复核（推荐）", False, None, "")
    print("建小测：", status.split("，")[0])
    assert "小测已创建" in status, status
    quiz = db.get_latest_quiz("实测班")
    assert quiz and len(quiz["answers"]) == 15
    assert quiz["mode"] == "loose_review"
    choice = quiz_label(quiz)

    # 3. 下拉随用随读：新建的小测在刷新后出现
    ups = refresh_quiz_dropdowns()
    assert len(ups) == 3
    print("下拉刷新：返回 3 个更新。")

    # 4. 模拟识别结果判分入库（逐字写法，等于判分引擎隔离测试）
    standards = quiz["answers"]
    for sheet in "ABC":
        answers = [{"num": n, "text": STUDENT_WRITING[sheet][n],
                    "confidence": "中"} for n in range(1, 16)]
        grading = grade_paper(answers, standards, mode=quiz["mode"],
                              partial_credit=quiz["partial_credit"],
                              points_per_q=quiz["points_per_q"])
        db.save_result(quiz["id"], STUDENT_NAMES[sheet], sheet,
                       "/tmp/%s.jpg" % sheet, grading,
                       {"name": STUDENT_NAMES[sheet], "student_no": sheet,
                        "answers": {a["num"]: {"text": a["text"],
                                               "confidence": "中"}
                                    for a in answers}},
                       name_confirmed=True, crops={})
        exp = sum(1 for v in STUDENT_TRUTH[sheet].values() if v)
        print("入库 %s：自动分 %s/15，真值 %d/15，复核 %d 道"
              % (sheet, grading["total"], exp, grading["review_count"]))
        assert abs(grading["total"] - exp) <= 1

    # 5. 刷新成绩：成绩卡里有三人分数（A 真值随「222」真正答案为 12 分，
    # 不写死数字，从 STUDENT_TRUTH 取）
    cards, unsubmitted, table, _rc, _sc = refresh_results(choice)
    exp_a = float(sum(1 for v in STUDENT_TRUTH["A"].values() if v))
    assert "3号学生" in cards and ("%.1f / 15.0" % exp_a) in cards, cards[:500]
    assert "2号学生" in cards and "1号学生" in cards
    print("刷新成绩：三人成绩卡齐全；未交：%s" % unsubmitted)

    # 6. 导出 Excel
    path, msg = do_export_excel(choice)
    print("导出：", msg)
    assert path and os.path.exists(path) and os.path.getsize(path) > 0

    # 7. 班级分析
    text, dist_fig, perq_fig, wrong = do_analysis(choice)
    print("班级分析：", text.split("\n")[0])
    assert "共 3 人" in text and dist_fig is not None and perq_fig is not None
    assert wrong, "高频错词榜不应为空"

    # 8. 复核队列：逐字写法下应有 2 条（B-9、C-9，均为 meet the need）
    state, status_md, _crop, _detail, _batch = load_review_queue(choice)
    print("复核队列：", status_md)
    assert len(state["queue"]) == 2, state["queue"]
    # 第 1 条按老师接受笔误判对（分数应 +1），第 2 条判错（分数不变）
    q0 = state["queue"][0]
    before = db.get_result(q0["result_id"])["total"]
    state, _s, _c, _d, _b = review_decide(state, True)
    after = db.get_result(q0["result_id"])["total"]
    assert after == before + 1.0, (before, after)
    state, _s, _c, _d, _b = review_decide(state, False)
    assert state["queue"] == []
    print("复核裁定：判对一条总分 +1，判错一条不变，队列已空。")

    # 9. 判分对齐：sb./sth. 与 someone/something 等价
    assert grade_phrase("support sb. to do sth",
                        "support someone to do something")["verdict"] == "correct"
    assert grade_phrase("support sb to do sth",
                        "support sb. to do sth")["verdict"] == "correct"
    assert grade_phrase("protect ... from",
                        "protect ... from ...")["verdict"] == "correct"
    print("判分对齐：sb→someone、...占位符均已对齐。")

    # 10. 姓名学号解析
    assert _parse_name_no("3号\n① be good at") == ("", "3")
    assert _parse_name_no("张三 12号\n① apple") == ("张三", "12")
    print("姓名学号解析：'3号'→学号3，'张三 12号'→张三/12。")

    # 11. grade_images 早退分支返回 4 个值（含识别原文位）
    outs = list(grade_images([], "不存在的小测", False))
    assert len(outs) == 1 and len(outs[0]) == 4, outs
    assert outs[0][0].startswith("请先选择一次小测")
    print("grade_images 早退：4 值输出已验。")

    print("冒烟测试全部通过。临时数据：%s" % _TMP)


if __name__ == "__main__":
    main()
