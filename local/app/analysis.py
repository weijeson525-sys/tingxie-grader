"""班级分析：分数段分布、每题正确率、高频错词、成绩曲线。

图表用 matplotlib（Agg 后端），前端是 Gradio，直接用 gr.Plot 显示。
中文字体自动探测：先找系统已装的中文字体，再找 /mnt/workspace/fonts 下的字体文件；
都找不到时用默认字体（中文可能显示为方框，README 里有说明）。
"""

import os
import statistics
from collections import Counter

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager

BAND_LABELS = ["满分", "90分以上", "80-89分", "70-79分", "60-69分", "60分以下"]

_FONT_READY = False


def _setup_font():
    """探测并设置中文字体，只执行一次。"""
    global _FONT_READY
    if _FONT_READY:
        return
    _FONT_READY = True
    candidates = []
    # 1) 系统字体库里找中文字体
    try:
        for f in font_manager.findSystemFonts():
            name = os.path.basename(f).lower()
            if any(k in name for k in ("notosanscjk", "noto-sans-cjk", "wqy",
                                       "wenquanyi", "simhei", "simsun", "pingfang",
                                       "microsoftyahei", "sourcehan")):
                candidates.append(f)
    except Exception:
        pass
    # 2) /mnt/workspace/fonts 下用户自放的字体文件
    font_dir = os.environ.get("TINGXIE_FONTS", "/mnt/workspace/fonts")
    try:
        if os.path.isdir(font_dir):
            for fn in os.listdir(font_dir):
                if fn.lower().endswith((".ttf", ".otf", ".ttc")):
                    candidates.append(os.path.join(font_dir, fn))
    except Exception:
        pass
    for path in candidates:
        try:
            font_manager.fontManager.addfont(path)
        except Exception:
            continue
    # 3) 按字体名排优先级
    available = {f.name for f in font_manager.fontManager.ttflist}
    preferred = ["Noto Sans CJK SC", "Noto Sans SC", "WenQuanYi Zen Hei",
                 "WenQuanYi Micro Hei", "SimHei", "SimSun", "PingFang SC",
                 "Microsoft YaHei", "Source Han Sans SC"]
    chosen = [p for p in preferred if p in available]
    plt.rcParams["font.sans-serif"] = chosen + ["DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False


def _band_label(accuracy):
    if accuracy >= 1.0:
        return "满分"
    if accuracy >= 0.9:
        return "90分以上"
    if accuracy >= 0.8:
        return "80-89分"
    if accuracy >= 0.7:
        return "70-79分"
    if accuracy >= 0.6:
        return "60-69分"
    return "60分以下"


def compute_summary(results):
    """算一次小测的班级简报数字。results 为 db.get_results_for_quiz 的返回值。"""
    n = len(results)
    totals = [r["total"] for r in results]
    accs = [r["accuracy"] for r in results]
    bands = {label: 0 for label in BAND_LABELS}
    for a in accs:
        bands[_band_label(a)] += 1
    return {
        "n": n,
        "avg": round(sum(totals) / n, 2) if n else 0.0,
        "max": max(totals) if n else 0,
        "min": min(totals) if n else 0,
        "pass_rate": round(sum(1 for a in accs if a >= 0.6) / n * 100, 1) if n else 0.0,
        "excellent_rate": round(sum(1 for a in accs if a >= 0.9) / n * 100, 1) if n else 0.0,
        "std": round(statistics.pstdev(totals), 2) if n > 1 else 0.0,
        "bands": bands,
    }


def score_distribution_fig(results):
    """分数段分布柱状图。返回 matplotlib Figure。"""
    _setup_font()
    summary = compute_summary(results)
    counts = [summary["bands"][label] for label in BAND_LABELS]
    fig, ax = plt.subplots(figsize=(7, 3.6))
    colors = ["#2E7D32", "#66BB6A", "#9CCC65", "#FFCA28", "#FFA726", "#EF5350"]
    bars = ax.bar(BAND_LABELS, counts, color=colors)
    for b, c in zip(bars, counts):
        ax.text(b.get_x() + b.get_width() / 2, b.get_height() + 0.15,
                str(c), ha="center", va="bottom", fontsize=11)
    ax.set_title("分数段分布（共 %d 人）" % summary["n"], fontsize=13)
    ax.set_ylabel("人数")
    ax.set_ylim(0, max(counts + [1]) * 1.15)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    return fig


def per_question_accuracy(results):
    """算每题全班正确率。返回 [(题号, 正确率, 答对人数, 总人数)]，按正确率升序（最差的在前）。"""
    by_q = {}
    for r in results:
        for it in r["items"]:
            q = by_q.setdefault(it["qnum"], {"ok": 0.0, "n": 0, "standard": it["standard"]})
            q["n"] += 1
            q["ok"] += (it["score"] / it["full"]) if it["full"] else 0.0
    out = []
    for qnum in sorted(by_q):
        q = by_q[qnum]
        rate = q["ok"] / q["n"] if q["n"] else 0.0
        out.append((qnum, round(rate, 3), q["ok"], q["n"], q["standard"]))
    out.sort(key=lambda x: x[1])
    return out


def per_question_fig(results, topn=15):
    """每题正确率排行图（正确率最低的 topn 题）。返回 Figure。"""
    _setup_font()
    per_q = per_question_accuracy(results)[:topn]
    fig, ax = plt.subplots(figsize=(7, max(2.5, 0.35 * len(per_q) + 1)))
    if not per_q:
        ax.set_title("暂无数据")
        return fig
    labels = ["第%d题 %s" % (q, s) for q, _, _, _, s in per_q]
    rates = [r * 100 for _, r, _, _, _ in per_q]
    bars = ax.barh(labels[::-1], rates[::-1], color="#EF5350")
    for b, v in zip(bars, rates[::-1]):
        ax.text(b.get_width() + 1, b.get_y() + b.get_height() / 2,
                "%.0f%%" % v, va="center", fontsize=10)
    ax.set_xlim(0, 108)
    ax.set_xlabel("全班正确率")
    ax.set_title("最需要复习的题（正确率最低 %d 题）" % len(per_q), fontsize=13)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    return fig


def top_wrong_words(results, topn=10):
    """高频错词榜 Top N。返回 [(标准答案, 错的人数)]，按人数降序。"""
    counter = Counter()
    for r in results:
        for it in r["items"]:
            if it["score"] < it["full"] and it["standard"]:
                counter[it["standard"]] += 1
    return counter.most_common(topn)


def student_curve_fig(history):
    """学生历次小测成绩曲线。history 为 db.get_student_history 的返回值。"""
    _setup_font()
    fig, ax = plt.subplots(figsize=(7, 3.2))
    if not history:
        ax.set_title("暂无历史成绩")
        return fig
    xs = list(range(1, len(history) + 1))
    ys = [h["accuracy"] * 100 for h in history]
    ax.plot(xs, ys, marker="o", color="#4472C4", linewidth=2)
    for x, y in zip(xs, ys):
        ax.text(x, y + 2, "%.0f" % y, ha="center", fontsize=10)
    ax.set_xticks(xs)
    ax.set_xticklabels([h["title"] for h in history], rotation=20, ha="right", fontsize=9)
    ax.set_ylim(0, 108)
    ax.set_ylabel("正确率 %")
    ax.set_title("历次小测成绩走势", fontsize=13)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    return fig


def class_trend_fig(history):
    """班级历次小测平均分走势。history 为 db.get_class_history 的返回值。"""
    _setup_font()
    fig, ax = plt.subplots(figsize=(7, 3.2))
    if not history:
        ax.set_title("暂无历史成绩")
        return fig
    xs = list(range(1, len(history) + 1))
    ys = [h["avg_acc"] * 100 for h in history]
    ax.plot(xs, ys, marker="o", color="#2E7D32", linewidth=2)
    for x, y in zip(xs, ys):
        ax.text(x, y + 2, "%.0f" % y, ha="center", fontsize=10)
    ax.set_xticks(xs)
    ax.set_xticklabels([h["title"] for h in history], rotation=20, ha="right", fontsize=9)
    ax.set_ylim(0, 108)
    ax.set_ylabel("平均正确率 %")
    ax.set_title("班级历次小测平均分走势", fontsize=13)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    return fig
