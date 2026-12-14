"""听写批改：判分归一化 + 题号锚点机制本地测试（不联网、不用 GPU）。

用法：python3 test_anchor.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import grader
import ocr
from PIL import Image

PASS = 0
FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS %s" % name)
    else:
        FAIL += 1
        print("FAIL %s %s" % (name, extra))


# --- 1. 判分归一化 ---
check("sb./sth 展开",
      grader.normalize("encourage sb. to do sth")
      == grader.normalize("Encourage someone to do something"))
check("... 占位符去掉",
      grader.normalize("Protect ... from ...")
      == grader.normalize("protect ... from"))
check("... 句末点号",
      grader.normalize("Too ... to ...") == grader.normalize("too ... to."))
check("缩写不受影响",
      grader.normalize("don't") == grader.normalize("do not"))
check("真错仍判错",
      grader.normalize("support sb. to do sth")
      != grader.normalize("Support someone in doing something"))
check("差一字母进复核",
      grader.grade_word("meet the need", "Meet the needs")["verdict"]
      == "review")
check("词组 sb. 展开后判对",
      grader.grade_phrase("encourage sb. to do sth",
                          "Encourage someone to do something")["verdict"]
      == "correct")
check("不区分大小写（全大写学生答案）",
      grader.grade_phrase("BE GOOD AT", "Be good at")["verdict"]
      == "correct")
check("不区分大小写（大小写混写）",
      grader.grade_phrase("be GOOD at", "Be good at")["verdict"]
      == "correct")
check("新答案 5：单字省略号 … 去掉",
      grader.normalize("Spend… doing sth") == "spend doing something")
check("新答案 8：sb in doing 展开",
      grader.normalize("Support sb in doing sth")
      == "support someone in doing something")
check("新答案 12：cause sb 展开",
      grader.normalize("Cause sb to do sth")
      == "cause someone to do something")

# --- 2. 题号抽取 ---
check("带圈 1", ocr._extract_number("①") == (1, True))
check("带圈 15", ocr._extract_number("⑮ be different from") == (15, True))
check("行首数字", ocr._extract_number("1. apple") == (1, False))
check("学号不误认", ocr._extract_number("3号") == (None, False))
check("普通文本无题号", ocr._extract_number("be good at") == (None, False))

# --- 3. 锚点几何：模拟三张卷子的多列版式 ---
# 1125x2000 预处理图。照片是横拍的：本子横线在图里呈竖直，
# 文字沿列自上而下写；每列 3-4 题，答案是紧跟题号下方的一条竖带。
W, H = 1125, 2000
COLS = {1: 170, 2: 395, 3: 620, 4: 845, 5: 1035}
LAYOUT = {  # 题号: (列, y)
    1: (1, 300), 2: (1, 600), 3: (1, 900), 4: (1, 1200),
    5: (2, 300), 6: (2, 600), 7: (2, 900), 8: (2, 1200),
    9: (3, 300), 10: (3, 600), 11: (3, 900),
    12: (4, 300), 13: (4, 600), 14: (4, 900),
    15: (5, 300),
}
anchors = {}
boxes = []
for num, (col, y) in LAYOUT.items():
    x = COLS[col]
    box = (x - 15, y - 15, x + 15, y + 15)
    anchors[num] = (float(x), float(y), box)
    boxes.append((chr(0x2460 + num - 1),
                  box, (float(x), float(y))))
    # 答案框：紧跟题号下方的一条竖带
    ax0, ay0 = x - 25, y + 25
    ax1, ay1 = x + 25, y + 180
    boxes.append(("answer%d" % num, (ax0, ay0, ax1, ay1),
                  ((ax0 + ax1) / 2.0, (ay0 + ay1) / 2.0)))
# 姓名行（左上角）与远处杂写
boxes.append(("3号", (60, 80, 140, 130), (100.0, 105.0)))
boxes.append(("stray", (980, 1880, 1040, 1930), (1010.0, 1905.0)))

orig_locate = ocr.locate_number_anchors
ocr.locate_number_anchors = lambda p: (anchors, boxes)

tmp_img = "/tmp/test_anchor_dummy.jpg"
Image.new("RGB", (W, H), "white").save(tmp_img)
regions = ocr.anchor_regions(tmp_img, 15)
ocr.locate_number_anchors = orig_locate

check("15 题都有锚点区", len(regions) == 15, "got %d" % len(regions))


def contains(region, box):
    x0, y0, x1, y1 = region
    bx0, by0, bx1, by1 = box
    return (x0 * W <= bx0 and y0 * H <= by0
            and x1 * W >= bx1 and y1 * H >= by1)


ok = True
for num, (col, y) in LAYOUT.items():
    x = COLS[col]
    ans_box = (x - 25, y + 25, x + 25, y + 180)
    if num not in regions or not contains(regions[num], ans_box):
        ok = False
        print("  题 %d 的区没包住自己的答案" % num)
check("每题的区包住自己的答案", ok)
check("杂写不在任何题的区里",
      not any(contains(r, (980, 1880, 1040, 1930))
              for r in regions.values()))
# 行带兜底的对照：旧逻辑按高度 15 等分，第 1 带只覆盖 y 0.08-0.14，
# 在多列版式下同一带内会混入 5 道题的答案——锚点区不应出现这种混叠。
r1 = regions[1]
check("第 1 题的区不混入第 5 题答案",
      not contains(r1, (395 - 25, 325, 395 + 25, 480)))

print("\n%d passed, %d failed" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
