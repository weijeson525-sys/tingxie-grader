"""Excel 导出：openpyxl 生成 .xlsx 三表。

表一「成绩排名」：按总分降序，同分学号升序；满分行标绿、不及格行标红。
表二「逐题矩阵」：一行一个学生，一列一题，✓/✗/△，底行每题全班正确率。
表三「班级简报」：平均分、最高/最低分、及格率、优秀率、标准差、分数段人数。
文件名：日期_班级_主题_成绩表.xlsx。
"""

import os
import re
import statistics
from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

HEADER_FILL = PatternFill("solid", fgColor="4472C4")
HEADER_FONT = Font(color="FFFFFF", bold=True, size=11)
GREEN_FILL = PatternFill("solid", fgColor="C6EFCE")
GREEN_FONT = Font(color="006100", size=11)
RED_FILL = PatternFill("solid", fgColor="FFC7CE")
RED_FONT = Font(color="9C0006", size=11)
NORMAL_FONT = Font(size=11)
THIN_BORDER = Border(
    left=Side(style="thin", color="BFBFBF"),
    right=Side(style="thin", color="BFBFBF"),
    top=Side(style="thin", color="BFBFBF"),
    bottom=Side(style="thin", color="BFBFBF"),
)
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
LEFT = Alignment(horizontal="left", vertical="center", wrap_text=True)

# 分数段（按正确率）：满分 / 90+ / 80+ / 70+ / 60+ / 60以下
BANDS = [
    ("满分", 1.0, 1.01),
    ("90分以上", 0.9, 1.0),
    ("80-89分", 0.8, 0.9),
    ("70-79分", 0.7, 0.8),
    ("60-69分", 0.6, 0.7),
    ("60分以下", 0.0, 0.6),
]


def _safe_cell(value):
    """防 Excel 公式注入：以 = + - @（或空白后跟这些）开头的文本
    前置单引号，导出后只作文字显示、不被 Excel 当公式计算。"""
    if isinstance(value, str):
        stripped = value.lstrip(" \t\r\n")
        if stripped[:1] in ("=", "+", "-", "@"):
            return "'" + value
    return value


def _append(ws, row):
    ws.append([_safe_cell(v) for v in row])


def sanitize_filename(name):
    """去掉文件名里的非法字符。"""
    return re.sub(r'[\\/:*?"<>|]', "_", str(name)).strip() or "成绩表"


def band_of(accuracy):
    """按正确率返回分数段名。"""
    for label, lo, hi in BANDS:
        if lo <= accuracy < hi or (label == "满分" and accuracy >= 1.0):
            return label
    return "60分以下"


def _style_header_row(ws, ncols, row=1):
    for c in range(1, ncols + 1):
        cell = ws.cell(row=row, column=c)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = CENTER
        cell.border = THIN_BORDER


def _style_range(ws, min_row, max_row, ncols, font=NORMAL_FONT):
    for r in range(min_row, max_row + 1):
        for c in range(1, ncols + 1):
            cell = ws.cell(row=r, column=c)
            cell.font = font
            cell.border = THIN_BORDER
            cell.alignment = CENTER


def _setup_print(ws, ncols, nrows):
    """打印友好：横向 A4、标题行重复、适应页宽。"""
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = "1:1"
    ws.print_area = "A1:%s%d" % (get_column_letter(ncols), nrows)


def export_quiz_excel(quiz, results, out_dir):
    """导出一次小测的 Excel 三表。quiz 为小测定义字典，results 为
    db.get_results_for_quiz 的返回值（已按总分降序排好）。

    返回生成的文件路径。
    """
    os.makedirs(out_dir, exist_ok=True)
    date_str = datetime.now().strftime("%Y-%m-%d")
    filename = "%s_%s_%s_成绩表.xlsx" % (
        date_str,
        sanitize_filename(quiz["class_name"]),
        sanitize_filename(quiz["title"]),
    )
    path = os.path.join(out_dir, filename)

    sections = [s["name"] for s in quiz["sections"]]
    answers = quiz["answers"]
    total_full = sum(float(quiz.get("points_per_q", 1.0)) for _ in answers)

    wb = Workbook()

    # ---------- 表一：成绩排名 ----------
    ws1 = wb.active
    ws1.title = "成绩排名"
    headers = ["排名", "姓名", "学号"] + ["%s分" % s for s in sections] + \
        ["总分", "正确率", "错题数", "错题清单"]
    _append(ws1, headers)
    for rank, res in enumerate(results, start=1):
        sec_scores = res["section_scores"]
        wrong = [it for it in res["items"] if it["score"] < it["full"]]
        wrong_text = "; ".join(
            "第%d题 %s（学生写：%s）" % (it["qnum"], it["standard"], it["written"] or "未写")
            for it in wrong
        )
        row = [rank, res["name"], res["student_no"]]
        row += [sec_scores.get(s, 0) for s in sections]
        row += [res["total"], "%.1f%%" % (res["accuracy"] * 100),
                len(wrong), wrong_text]
        _append(ws1, row)
    ncols1 = len(headers)
    nrows1 = len(results) + 1
    _style_header_row(ws1, ncols1)
    _style_range(ws1, 2, nrows1, ncols1)
    # 错题清单列左对齐
    for r in range(2, nrows1 + 1):
        ws1.cell(row=r, column=ncols1).alignment = LEFT
    # 满分行绿、不及格行红
    for r in range(2, nrows1 + 1):
        res = results[r - 2]
        if res["total"] >= res["full"] and res["full"] > 0:
            fill, font = GREEN_FILL, GREEN_FONT
        elif res["accuracy"] < 0.6:
            fill, font = RED_FILL, RED_FONT
        else:
            continue
        for c in range(1, ncols1 + 1):
            ws1.cell(row=r, column=c).fill = fill
            ws1.cell(row=r, column=c).font = font
    widths1 = [6, 10, 10] + [10] * len(sections) + [8, 10, 8, 60]
    for i, w in enumerate(widths1, start=1):
        ws1.column_dimensions[get_column_letter(i)].width = w
    ws1.freeze_panes = "D2"
    _setup_print(ws1, ncols1, nrows1)

    # ---------- 表二：逐题矩阵 ----------
    ws2 = wb.create_sheet("逐题矩阵")
    qnums = [int(a["num"]) for a in answers]
    _append(ws2, ["姓名", "学号"] + ["第%d题" % n for n in qnums] + ["总分"])
    for res in results:
        item_by_num = {it["qnum"]: it for it in res["items"]}
        row = [res["name"], res["student_no"]]
        for n in qnums:
            it = item_by_num.get(n)
            if it is None:
                row.append("✗")
            elif it["score"] >= it["full"]:
                row.append("✓")
            elif it["score"] > 0:
                row.append("△")  # 部分分
            else:
                row.append("✗")
        row.append(res["total"])
        _append(ws2, row)
    # 底行：每题全班正确率
    rate_row = ["每题正确率", ""]
    for n in qnums:
        scores = []
        for res in results:
            for it in res["items"]:
                if it["qnum"] == n:
                    scores.append(it["score"] / it["full"] if it["full"] else 0.0)
        rate = (sum(scores) / len(scores)) if scores else 0.0
        rate_row.append("%.0f%%" % (rate * 100))
    rate_row.append("")
    _append(ws2, rate_row)
    ncols2 = len(qnums) + 3
    nrows2 = len(results) + 2
    _style_header_row(ws2, ncols2)
    _style_range(ws2, 2, nrows2, ncols2)
    for c in range(1, ncols2 + 1):
        cell = ws2.cell(row=nrows2, column=c)
        cell.fill = PatternFill("solid", fgColor="D9E1F2")
        cell.font = Font(bold=True, size=11)
    ws2.column_dimensions["A"].width = 10
    ws2.column_dimensions["B"].width = 10
    for i in range(3, ncols2 + 1):
        ws2.column_dimensions[get_column_letter(i)].width = 7
    ws2.freeze_panes = "C2"
    _setup_print(ws2, ncols2, nrows2)

    # ---------- 表三：班级简报 ----------
    ws3 = wb.create_sheet("班级简报")
    totals = [res["total"] for res in results]
    accs = [res["accuracy"] for res in results]
    n = len(results)
    avg = sum(totals) / n if n else 0.0
    pass_rate = (sum(1 for a in accs if a >= 0.6) / n * 100) if n else 0.0
    exc_rate = (sum(1 for a in accs if a >= 0.9) / n * 100) if n else 0.0
    std = statistics.pstdev(totals) if n > 1 else 0.0
    band_counts = {label: 0 for label, _, _ in BANDS}
    for a in accs:
        band_counts[band_of(a)] += 1
    info = [
        ("测验", quiz["title"]),
        ("班级", quiz["class_name"]),
        ("日期", date_str),
        ("满分", total_full),
        ("人数", n),
        ("平均分", round(avg, 2)),
        ("最高分", max(totals) if n else 0),
        ("最低分", min(totals) if n else 0),
        ("及格率（≥60%）", "%.1f%%" % pass_rate),
        ("优秀率（≥90%）", "%.1f%%" % exc_rate),
        ("标准差", round(std, 2)),
    ]
    _append(ws3, ["指标", "数值"])
    for k, v in info:
        _append(ws3, [k, v])
    _append(ws3, ["分数段", "人数"])
    for label, _, _ in BANDS:
        _append(ws3, [label, band_counts[label]])
    nrows3 = ws3.max_row
    _style_header_row(ws3, 2)
    _style_range(ws3, 2, nrows3, 2)
    band_header_row = len(info) + 2
    for c in (1, 2):
        cell = ws3.cell(row=band_header_row, column=c)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = CENTER
    ws3.column_dimensions["A"].width = 20
    ws3.column_dimensions["B"].width = 16
    _setup_print(ws3, 2, nrows3)

    wb.save(path)
    return path


def export_history_excel(rows, out_path):
    """导出全部历史备份包：每条为一次学生成绩记录。

    rows 为 db.get_all_history_rows 的返回值。
    """
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "历史成绩"
    _append(ws, ["日期", "测验", "班级", "姓名", "学号", "总分", "满分", "正确率", "错题数"])
    for r in rows:
        date_str = datetime.fromtimestamp(r["created_at"]).strftime("%Y-%m-%d")
        _append(ws, [date_str, r["title"], r["class_name"], r["name"], r["student_no"],
                   r["total"], r["full"], "%.1f%%" % (r["accuracy"] * 100),
                   r["wrong_count"]])
    nrows = len(rows) + 1
    _style_header_row(ws, 9)
    _style_range(ws, 2, nrows, 9)
    for i, w in enumerate([12, 24, 12, 10, 10, 8, 8, 10, 8], start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    _setup_print(ws, 9, nrows)
    wb.save(out_path)
    return out_path
