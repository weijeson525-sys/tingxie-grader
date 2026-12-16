"""听写小测自动批改：Gradio 应用（四页：建测验 / 扫描批改 / 成绩 / 复核）。

Studio 版：部署在魔塔创空间（Gradio + xGPU）上，模型用进程内 vLLM 加载，
不再依赖独立的 vLLM 服务进程（DSW 版 run.sh 起的 8000 端口服务在创空间里不存在）。
数据写创空间持久盘 /mnt/workspace/data（环境变量 TINGXIE_DATA 可改位置）；
模型权重在 /mnt/workspace/models（环境变量 MODEL_PATH 可改），首次点“加载模型”
时自动从魔塔下载，之后缓存复用。
启动开关（环境变量）：GRADIO_PORT（默认 7860）、GRADIO_USER / GRADIO_PASS
（必填，创空间公开可访问，必须上锁，未配时拒绝启动）、
VLLM_BASE_URL（推荐设为空，走进程内加载；不设时先探 8000 端口、探不到自动
回退进程内，同样能用；设为 ModelScope API Inference 地址时走 HTTP 模式兜底）、
GRADIO_ROOT_PATH（一般留空，创空间代理需要时再设）。
"""

import glob
import json
import os
import re
import shutil
import time

import gradio as gr

import analysis
import db
from export_excel import export_history_excel, export_quiz_excel
from grader import grade_paper
from ocr import VLRecognizer, paddle_fallback_recognize, preprocess_image, \
    perspective_correct, estimate_row_bands, crop_row, anchor_regions, \
    crop_region
from roster import load_roster_csv, match_student

BASE_DIR = os.environ.get("TINGXIE_DATA", "/mnt/workspace/data")
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
CROP_DIR = os.path.join(BASE_DIR, "crops")
EXPORT_DIR = os.path.join(BASE_DIR, "exports")

_recognizer = None


def ensure_dirs():
    """建好数据目录（上传 / 裁图 / 导出）。"""
    for d in (BASE_DIR, UPLOAD_DIR, CROP_DIR, EXPORT_DIR):
        os.makedirs(d, exist_ok=True)


def get_recognizer():
    """VLM 识别器单例（模型只加载一次）。"""
    global _recognizer
    if _recognizer is None:
        _recognizer = VLRecognizer()
    return _recognizer


def ensure_model_files():
    """首次启动下载模型权重到持久盘（只下一次，之后复用）。

    检查 MODEL_PATH 下有没有 model-*.safetensors；没有就用 modelscope
    从魔塔拉 Qwen2.5-VL-7B-Instruct（约 16GB，国内 CDN 约 3-6 分钟）。
    返回 (ok, message)。
    """
    from ocr import model_path

    model_dir = model_path()
    weights = glob.glob(os.path.join(model_dir, "model-*.safetensors"))
    if weights:
        return True, "模型已在持久盘（%d 个权重文件）。" % len(weights)
    os.makedirs(model_dir, exist_ok=True)
    try:
        from modelscope import snapshot_download

        snapshot_download("Qwen/Qwen2.5-VL-7B-Instruct",
                          local_dir=model_dir)
    except Exception as e:
        return False, "模型下载失败：%s" % e
    weights = glob.glob(os.path.join(model_dir, "model-*.safetensors"))
    if not weights:
        return False, "模型下载后仍找不到权重文件：%s" % model_dir
    return True, "模型下载完成（%d 个权重文件，已存持久盘）。" % len(weights)


def quiz_label(quiz):
    """小测下拉选项的显示文本：形如 [12]第三单元单词（七年级3班）。

    方括号用 Unicode 转义写（勿写字面全角方括号）。
    """
    return "\u3010%d\u3011%s（%s）" % (quiz["id"], quiz["title"],
                                       quiz["class_name"])


def parse_quiz_choice(choice):
    """从下拉选项文本里解析出 quiz_id，解析不出返回 None。"""
    if not choice:
        return None
    m = re.search(r"\u3010(\d+)\u3011", str(choice))
    return int(m.group(1)) if m else None


def quiz_choices(class_name=None):
    """小测下拉选项列表（新的在前）。"""
    return [quiz_label(q) for q in db.list_quizzes(class_name=class_name)]


def parse_answer_text(text):
    """解析老师粘贴的标准答案清单。

    行格式：`1 apple` / `1. apple` / `1、apple`，或不写题号自动编号。
    一题多个可接受变体用 || 或 / 分隔，第一个为标准答案。
    返回 (standards, errors)：standards 为 [{"num", "text", "variants"}]。
    """
    standards = []
    errors = []
    seen = set()
    next_num = 1
    numbered = re.compile(r"^\s*(\d{1,3})\s*[.．、:：]?\s*(.+?)\s*$")
    for lineno, raw_line in enumerate((text or "").splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        m = numbered.match(line)
        if m and m.group(2):
            num = int(m.group(1))
            body = m.group(2)
        else:
            num = next_num
            body = line
        next_num = max(next_num, num + 1)
        if num in seen:
            errors.append("第 %d 行：题号 %d 重复" % (lineno, num))
            continue
        seen.add(num)
        variants = []
        for part in body.split("||"):
            variants.extend(v.strip() for v in part.split("/"))
        variants = [v for v in variants if v]
        if not variants:
            errors.append("第 %d 行：题号 %d 没有答案" % (lineno, num))
            continue
        standards.append({"num": num, "text": variants[0], "variants": variants})
    standards.sort(key=lambda s: s["num"])
    if not standards and not errors:
        errors.append("答案清单是空的，请粘贴标准答案")
    return standards, errors


def assign_sections(standards, word_range, phrase_range):
    """按题号范围给每题定分区与题型。

    word_range / phrase_range 为 (起, 止) 或 None（不用该题型时传 None）。
    返回 (assigned, sections, errors)：assigned 为带 section/kind 的标准答案；
    sections 为 [{"name", "kind", "start", "end"}]。
    """
    assigned = []
    sections = []
    errors = []
    ranges = []
    if word_range:
        ranges.append(("单词", "单词", word_range))
    if phrase_range:
        ranges.append(("词组", "词组", phrase_range))
    for name, kind, (start, end) in ranges:
        if start > end:
            errors.append("%s题型：起始题号 %d 大于结束题号 %d" % (name, start, end))
            continue
        sections.append({"name": name, "kind": kind, "start": start, "end": end})
    if len(ranges) == 2 and not errors:
        (_n1, _k1, (_s1, _e1)), (_n2, _k2, (_s2, _e2)) = ranges
        if _s1 <= _e2 and _s2 <= _e1:
            errors.append(
                "单词题号范围 %d-%d 与词组题号范围 %d-%d 重叠，"
                "重叠题号无法确定题型，请改成不重叠的范围"
                % (_s1, _e1, _s2, _e2))
    if errors:
        return [], [], errors
    for s in standards:
        num = s["num"]
        hit = None
        for name, kind, (start, end) in ranges:
            if start <= num <= end:
                hit = (name, kind)
                break
        if hit is None:
            errors.append("题号 %d 不在任何题型范围内" % num)
            continue
        item = dict(s)
        item["section"] = hit[0]
        item["kind"] = hit[1]
        assigned.append(item)
    return assigned, sections, errors


MODE_LABELS = {"宽松复核（推荐）": "loose_review", "严格": "strict", "宽松": "loose"}


def create_quiz(title, class_name, paper_type, word_start, word_end,
                use_phrase, phrase_start, phrase_end, answers_text,
                points_per_q, mode_label, partial_credit, roster_file,
                template_text):
    """建一次小测。返回（状态文本，扫描页下拉更新，成绩页下拉更新，复核页下拉更新）。"""
    no_update = (gr.update(), gr.update(), gr.update())
    title = (title or "").strip()
    class_name = (class_name or "").strip()
    if not title:
        return ("请填写测验标题。",) + no_update
    if not class_name:
        return ("请填写班级。",) + no_update
    standards, errors = parse_answer_text(answers_text)
    if errors:
        return ("答案清单有问题：\n" + "\n".join(errors),) + no_update
    word_range = (int(word_start), int(word_end))
    phrase_range = (int(phrase_start), int(phrase_end)) if use_phrase else None
    assigned, sections, errors = assign_sections(standards, word_range,
                                                 phrase_range)
    if errors:
        return ("题型范围有问题：\n" + "\n".join(errors),) + no_update
    template = None
    if paper_type == "印卷" and (template_text or "").strip():
        try:
            template = json.loads(template_text)
        except json.JSONDecodeError as e:
            return ("印卷模板 JSON 解析失败：%s" % e,) + no_update
    quiz_id = db.create_quiz(
        title, class_name, paper_type, sections, assigned,
        points_per_q=float(points_per_q or 1.0),
        mode=MODE_LABELS.get(mode_label, "loose_review"),
        partial_credit=bool(partial_credit), print_template=template)
    notes = []
    if roster_file is not None:
        path = roster_file.name if hasattr(roster_file, "name") else str(roster_file)
        try:
            rows, skipped = load_roster_csv(path)
            db.save_roster(class_name, rows)
            notes.append("花名册导入 %d 人（跳过 %d 行）" % (len(rows), skipped))
        except Exception as e:
            notes.append("花名册导入失败：%s" % e)
    choices = quiz_choices()
    new_label = quiz_label(db.get_quiz(quiz_id))
    section_text = "、".join("%s %d-%d 题" % (s["name"], s["start"], s["end"])
                            for s in sections)
    status = ("小测已创建：%s，共 %d 题（%s），满分 %s 分。%s"
              % (new_label, len(assigned), section_text,
                 len(assigned) * float(points_per_q or 1.0), " ".join(notes)))
    update = gr.update(choices=choices, value=new_label)
    return status, update, update, update


def select_quiz(choice):
    """扫描页选了小测后，显示小测概要。"""
    quiz_id = parse_quiz_choice(choice)
    if not quiz_id:
        return "请先在下拉框里选择一次小测。"
    quiz = db.get_quiz(quiz_id)
    if not quiz:
        return "找不到这次小测，请重新选择。"
    sections = "、".join("%s %d-%d 题" % (s["name"], s["start"], s["end"])
                         for s in quiz["sections"])
    return ("已选：%s（%s，%s，%d 题，%s，每题 %s 分）"
            % (quiz["title"], quiz["class_name"], quiz["paper_type"],
               len(quiz["answers"]), sections, quiz["points_per_q"]))


def refresh_quiz_dropdowns():
    """重新从数据库读小测列表，刷新三页的下拉。

    下拉选项不能只在应用启动时算一次：启动后新建的小测，
    新会话（例如手机）会看不到。页面加载、切换页签时都调一次。
    """
    update = gr.update(choices=quiz_choices())
    return update, update, update


def model_status():
    """模型状态文本（扫描页顶部显示）。"""
    if _recognizer is None or not _recognizer.is_loaded:
        return ("模型未加载。点“加载模型”后开始识别（首次使用需先下载模型"
                "约 16GB，约 3-6 分钟，下载一次后缓存复用；之后每次加载"
                "约 1-2 分钟）。")
    mode_text = "HTTP 服务" if _recognizer.mode == "http" else "进程内"
    return "模型已加载（%s模式），可以开始批改。" % mode_text


def load_model():
    """加载模型按钮：先确保权重已下载，再进程内加载 vLLM。"""
    ok, msg = ensure_model_files()
    if not ok:
        return ("模型权重未就绪：" + msg + "请检查网络后重试；"
                "或勾选“PaddleOCR 降级识别”先用纯 CPU 识别。")
    try:
        mode = get_recognizer().ensure_loaded()
        mode_text = "HTTP 服务" if mode == "http" else "进程内"
        return "模型加载成功（%s模式），可以开始批改。" % mode_text
    except Exception as e:
        return ("模型加载失败：%s。可勾选“PaddleOCR 降级识别”先用纯 CPU 识别。"
                % e)


def _save_crops(image_path, grading, quiz_id, stem):
    """给错题和待复核题裁手写原图，返回 {题号: 裁图路径}。

    优先题号锚点区（只认题号、跟题号找答案区，不假设一题一行）；
    某题没有锚点区时回退行带裁图。
    """
    crops = {}
    items = [it for it in grading["items"]
             if it.get("needs_review") or it["score"] < it["full"]]
    if not items:
        return crops
    n = max(it["qnum"] for it in grading["items"])
    regions = {}
    bands = []
    try:
        regions = anchor_regions(image_path, n)
    except Exception:
        regions = {}
    if any(it["qnum"] not in regions for it in items):
        try:
            bands = estimate_row_bands(image_path, n)
        except Exception:
            bands = []
    out_dir = os.path.join(CROP_DIR, str(quiz_id), stem)
    os.makedirs(out_dir, exist_ok=True)
    for it in items:
        qnum = it["qnum"]
        dst = os.path.join(out_dir, "q%d.jpg" % qnum)
        try:
            if qnum in regions:
                crop_region(image_path, regions[qnum], dst)
            elif 1 <= qnum <= len(bands):
                crop_row(image_path, bands[qnum - 1], dst)
            else:
                continue
            crops[qnum] = dst
        except Exception:
            continue
    return crops


def _result_card_html(result, quiz):
    """一张试卷的成绩卡 HTML：对题绿勾、待复核黄问号、错题红叉。"""
    name = result.get("name") or "未识别"
    no = result.get("student_no") or ""
    total = result.get("total", 0)
    full = result.get("full", 0)
    accuracy = result.get("accuracy", 0)
    head = ('<div style="border:1px solid #ccc;border-radius:8px;'
            'padding:10px;margin:8px 0;">'
            '<div style="font-size:18px;font-weight:bold;">%s %s'
            '　%s / %s 分（正确率 %.0f%%）</div>'
            % (name, ("（" + no + "）") if no else "", total, full,
               accuracy * 100))
    if not result.get("name_confirmed", True):
        head += ('<div style="color:#b60;">姓名未确认，请到“成绩”页手动指派。</div>')
    section_scores = result.get("section_scores") or {}
    section_full = {}
    for s in quiz.get("sections", []):
        count = s["end"] - s["start"] + 1
        section_full[s["name"]] = count * quiz.get("points_per_q", 1.0)
    sec_text = "　".join("%s %s/%s" % (name, section_scores.get(name, 0),
                                      section_full.get(name, "?"))
                        for name in section_full)
    if sec_text:
        head += '<div style="color:#555;">%s</div>' % sec_text
    rows = []
    for it in result.get("items", []):
        qnum = it["qnum"]
        if it.get("needs_review"):
            icon, color = "？", "#b60"
        elif it["score"] >= it["full"]:
            icon, color = "✓", "#080"
        else:
            icon, color = "✗", "#c00"
        if it["score"] >= it["full"] and not it.get("needs_review"):
            rows.append('<span style="color:%s;">%d%s</span>' % (color, qnum, icon))
            continue
        detail = ('<div style="color:%s;">第%d题 %s　标准答案：%s　学生写的：%s</div>'
                  % (color, qnum, icon, it.get("standard") or "",
                     it.get("written") or "（没写）"))
        crop = it.get("crop_path")
        if crop and os.path.exists(crop):
            detail += ('<div><img src="/file=%s" '
                       'style="max-width:100%%;border:1px solid #ddd;"></div>' % crop)
        rows.append(detail)
    return head + "".join(rows) + "</div>"


def render_score_cards(results, quiz):
    """一次小测的全部成绩卡拼成一个 HTML。"""
    if not results:
        return "<p>还没有成绩。先到“扫描批改”页上传试卷照片。</p>"
    return "".join(_result_card_html(r, quiz) for r in results)


def grade_images(files, quiz_choice, use_fallback):
    """流式批改：每批改完一张就出一张成绩卡。

    生成器，yield（进度文本，成绩卡 HTML，复核提醒）。单张出错跳过继续。
    """
    quiz_id = parse_quiz_choice(quiz_choice)
    if not quiz_id:
        yield "请先选择一次小测。", "", ""
        return
    quiz = db.get_quiz(quiz_id)
    if not quiz:
        yield "找不到这次小测，请重新选择。", "", ""
        return
    if not files:
        yield "请先上传试卷照片。", "", ""
        return
    standards = quiz["answers"]
    roster = db.get_roster(quiz["class_name"])
    cards = []
    done = 0
    failed = 0
    review_total = 0
    total = len(files)
    for idx, f in enumerate(files, start=1):
        src = f.name if hasattr(f, "name") else str(f)
        stem = "%d_%02d" % (int(time.time()), idx)
        saved_dir = os.path.join(UPLOAD_DIR, str(quiz_id))
        os.makedirs(saved_dir, exist_ok=True)
        ext = os.path.splitext(src)[1].lower() or ".jpg"
        saved = os.path.join(saved_dir, stem + ext)
        try:
            shutil.copyfile(src, saved)
            flat = perspective_correct(saved) or saved
            prep = preprocess_image(flat)
            if use_fallback:
                ocr_result = paddle_fallback_recognize(prep, standards)
            else:
                ocr_result = get_recognizer().recognize(quiz, prep)
            match = match_student(ocr_result.get("name", ""),
                                  ocr_result.get("student_no", ""), roster)
            answers = [{"num": q, "text": a.get("text", ""),
                        "confidence": a.get("confidence", "中")}
                       for q, a in sorted(ocr_result.get("answers", {}).items())]
            grading = grade_paper(answers, standards, mode=quiz["mode"],
                                  partial_credit=quiz["partial_credit"],
                                  points_per_q=quiz["points_per_q"])
            crops = _save_crops(prep, grading, quiz_id, stem)
            name = match["name"] or "未识别"
            db.save_result(quiz_id, name, match["student_no"], saved, grading,
                           ocr_result, name_confirmed=not match["needs_review"],
                           crops=crops)
            review_total += grading["review_count"]
            done += 1
            display = {"name": name, "student_no": match["student_no"],
                       "total": grading["total"], "full": grading["full"],
                       "accuracy": grading["accuracy"],
                       "section_scores": grading["section_scores"],
                       "name_confirmed": not match["needs_review"],
                       "items": [dict(it, crop_path=crops.get(it["qnum"]))
                                 for it in grading["items"]]}
            cards.append(_result_card_html(display, quiz))
        except Exception as e:
            failed += 1
            cards.append('<div style="border:1px solid #c00;padding:8px;'
                         'margin:6px 0;">第 %d 张批改失败：%s</div>' % (idx, e))
        progress = "已批 %d / %d 张，失败 %d 张" % (done + failed, total, failed)
        hint = ""
        if review_total:
            hint = "有 %d 道题需要人工复核，请到“复核”页处理。" % review_total
        yield progress, "".join(cards), hint
    yield ("全部完成：共 %d 张，成功 %d 张，失败 %d 张，待复核 %d 道题。"
           % (total, done, failed, review_total)), "".join(cards), hint


def refresh_results(quiz_choice):
    """成绩页刷新：返回（成绩卡，未交名单，未识别表，指派试卷下拉，指派学生下拉）。"""
    quiz_id = parse_quiz_choice(quiz_choice)
    if not quiz_id:
        return "请先选择一次小测。", "", [], [], []
    quiz = db.get_quiz(quiz_id)
    if not quiz:
        return "找不到这次小测。", "", [], [], []
    results = db.get_results_for_quiz(quiz_id)
    cards = render_score_cards(results, quiz)
    roster = db.get_roster(quiz["class_name"])
    submitted = {r["name"] for r in results if r.get("name_confirmed")}
    if roster:
        missing = [s["name"] for s in roster if s["name"] not in submitted]
        if missing:
            unsubmitted = "未交（%d 人）：%s" % (len(missing), "、".join(missing))
        else:
            unsubmitted = "全班都交了。"
    else:
        unsubmitted = "未导入花名册，无法统计未交名单。"
    unassigned = db.get_unassigned_results(quiz_id)
    table = [[r["id"], r["name"] or "未识别", r["student_no"] or "",
              "%s/%s" % (r["total"], r["full"])] for r in unassigned]
    result_choices = ["试卷#%d %s（%s） %s/%s 分"
                      % (r["id"], r["name"] or "未识别",
                         r["student_no"] or "无学号", r["total"], r["full"])
                      for r in unassigned]
    student_choices = ["%s（%s）" % (s["name"], s["student_no"]) for s in roster]
    return cards, unsubmitted, table, result_choices, student_choices


def assign_student(result_choice, student_choice):
    """手动认人：把一张未识别出姓名的试卷指派给某个学生。"""
    if not result_choice or not student_choice:
        return "请先选一张未识别的试卷，再选一个学生。"
    m = re.search(r"#(\d+)", str(result_choice))
    if not m:
        return "试卷选择无效，请重新选择。"
    result_id = int(m.group(1))
    m2 = re.match(r"(.+)（(.+)）$", str(student_choice).strip())
    if not m2:
        return "学生选择无效，请重新选择。"
    db.assign_name(result_id, m2.group(1), m2.group(2))
    return "已把试卷 #%d 指派给 %s（%s）。" % (result_id, m2.group(1), m2.group(2))


def do_export_excel(quiz_choice):
    """导出本次小测 Excel 三表。返回（文件路径，状态文本）。"""
    quiz_id = parse_quiz_choice(quiz_choice)
    if not quiz_id:
        return None, "请先选择一次小测。"
    quiz = db.get_quiz(quiz_id)
    results = db.get_results_for_quiz(quiz_id)
    if not results:
        return None, "这次小测还没有成绩，先去批改。"
    path = export_quiz_excel(quiz, results, EXPORT_DIR)
    return path, "已导出：%s（共 %d 人）" % (os.path.basename(path), len(results))


def do_analysis(quiz_choice):
    """班级分析：返回（简报文本，分数分布图，错题排行图，高频错词表）。"""
    quiz_id = parse_quiz_choice(quiz_choice)
    if not quiz_id:
        return "请先选择一次小测。", None, None, []
    results = db.get_results_for_quiz(quiz_id)
    if not results:
        return "这次小测还没有成绩，先去批改。", None, None, []
    summary = analysis.compute_summary(results)
    bands_text = "、".join("%s %d 人" % (label, count)
                          for label, count in summary["bands"].items())
    text = ("共 %d 人　平均分 %s　最高 %s　最低 %s　及格率 %s%%　优秀率 %s%%　"
            "标准差 %s\n分数段：%s"
            % (summary["n"], summary["avg"], summary["max"], summary["min"],
               summary["pass_rate"], summary["excellent_rate"],
               summary["std"], bands_text))
    wrong = [[word, count] for word, count in analysis.top_wrong_words(results)]
    return text, analysis.score_distribution_fig(results), \
        analysis.per_question_fig(results), wrong


def do_student_history(class_name, student_name):
    """学生个人档案：返回（成绩曲线图，历次成绩表，个人高频错词表）。"""
    class_name = (class_name or "").strip()
    student_name = (student_name or "").strip()
    if not class_name or not student_name:
        return None, [], []
    history = db.get_student_history(class_name, student_name)
    if not history:
        return None, [], []
    rows = []
    for h in history:
        date = time.strftime("%Y-%m-%d", time.localtime(h["created_at"]))
        rows.append([date, h["title"], "%s/%s" % (h["total"], h["full"]),
                     "%.0f%%" % (h["accuracy"] * 100), h["wrong_count"]])
    wrong = [[w, n] for w, n in db.get_student_wrong_words(class_name,
                                                          student_name)]
    return analysis.student_curve_fig(history), rows, wrong


def do_class_trend(class_name):
    """班级纵向走势：返回（走势图，历次小测表）。"""
    class_name = (class_name or "").strip()
    if not class_name:
        return None, []
    history = db.get_class_history(class_name)
    if not history:
        return None, []
    rows = []
    for h in history:
        date = time.strftime("%Y-%m-%d", time.localtime(h["created_at"]))
        rows.append([date, h["title"], h["n"], round(h["avg_total"], 1),
                     "%.0f%%" % (h["avg_acc"] * 100),
                     "%.0f%%" % (h["pass_rate"] * 100)])
    return analysis.class_trend_fig(history), rows


def do_export_history(class_name):
    """导出历史成绩备份包（某班全部历次成绩；班级留空则导出全部班级）。"""
    class_name = (class_name or "").strip() or None
    rows = db.get_all_history_rows(class_name)
    if not rows:
        return None, "没有可导出的历史成绩。"
    date_str = time.strftime("%Y-%m-%d")
    label = class_name or "全部班级"
    out_path = os.path.join(EXPORT_DIR, "%s_%s_历史成绩备份.xlsx"
                            % (date_str, label))
    export_history_excel(rows, out_path)
    return out_path, "已导出 %d 条历史成绩：%s" % (len(rows),
                                              os.path.basename(out_path))


def _render_review_state(state, note=""):
    """渲染当前复核条：返回（状态文本，裁剪图路径，详情文本，批量提示）。"""
    queue = state.get("queue") or []
    if not queue:
        status = "没有待复核的题目了。"
        if note:
            status = note + " " + status
        return status, None, "", ""
    index = min(state.get("index", 0), len(queue) - 1)
    item = queue[index]
    status = "第 %d / %d 条待复核" % (index + 1, len(queue))
    if note:
        status = note + "　" + status
    detail = ("学生：%s（%s）\n第 %d 题（%s）\n标准答案：%s\n学生写的：%s\n"
              "系统建议：%s　识别置信度：%s"
              % (item.get("name") or "未识别", item.get("student_no") or "",
                 item["qnum"], item.get("kind") or "",
                 item.get("standard") or "", item.get("written") or "（没写）",
                 item.get("suggestion") or "对",
                 item.get("confidence") or "中"))
    same_qnum = sum(1 for it in queue if it["qnum"] == item["qnum"])
    batch = ""
    if same_qnum > 1:
        batch = "本班第 %d 题还有 %d 条待复核，可一键批量裁定。" % (item["qnum"],
                                                       same_qnum)
    crop = item.get("crop_path")
    if crop and not os.path.exists(crop):
        crop = None
    return status, crop, detail, batch


def load_review_queue(quiz_choice):
    """加载一次小测的待复核队列。返回（state，状态，裁剪图，详情，批量提示）。"""
    quiz_id = parse_quiz_choice(quiz_choice)
    if not quiz_id:
        state = {"queue": [], "index": 0, "quiz_id": None}
        return (state, "请先选择一次小测。", None, "", "")
    queue = db.get_review_queue(quiz_id)
    state = {"queue": queue, "index": 0, "quiz_id": quiz_id}
    return (state,) + _render_review_state(state)


def review_decide(state, correct):
    """复核裁定：判对/判错当前条，自动下一条。"""
    queue = state.get("queue") or []
    if queue:
        index = min(state.get("index", 0), len(queue) - 1)
        db.apply_review(queue[index]["item_id"], bool(correct))
        del queue[index]
        if state.get("index", 0) >= len(queue):
            state["index"] = max(0, len(queue) - 1)
    return (state,) + _render_review_state(state)


def review_skip(state):
    """跳过当前条：移到队尾，稍后再看。"""
    queue = state.get("queue") or []
    if queue:
        index = min(state.get("index", 0), len(queue) - 1)
        queue.append(queue.pop(index))
        if state.get("index", 0) >= len(queue):
            state["index"] = max(0, len(queue) - 1)
    return (state,) + _render_review_state(state)


def review_batch(state, correct):
    """批量裁定：当前题号全班同结论裁定，裁定完重载队列。"""
    queue = state.get("queue") or []
    quiz_id = state.get("quiz_id")
    if not queue or not quiz_id:
        return (state,) + _render_review_state(state)
    index = min(state.get("index", 0), len(queue) - 1)
    qnum = queue[index]["qnum"]
    n = db.apply_review_batch(quiz_id, qnum, bool(correct))
    new_queue = db.get_review_queue(quiz_id)
    new_state = {"queue": new_queue, "index": 0, "quiz_id": quiz_id}
    note = "已批量裁定第 %d 题 %d 条（%s）。" % (qnum, n, "判对" if correct else "判错")
    return (new_state,) + _render_review_state(new_state, note=note)


def build_app():
    """组装 Gradio 应用：四页 Tab。"""
    ensure_dirs()
    db.init_db()
    choices = quiz_choices()

    with gr.Blocks(title="听写小测自动批改") as app:
        gr.Markdown("# 听写小测自动批改")
        with gr.Tabs():
            with gr.Tab("1 建测验"):
                gr.Markdown("新建一次小测：填标题班级、定题型范围、粘贴标准答案。")
                title_tb = gr.Textbox(label="测验标题",
                                      placeholder="例如：第三单元单词听写")
                class_tb = gr.Textbox(label="班级",
                                      placeholder="例如：七年级3班")
                paper_radio = gr.Radio(["作业本", "印卷"], value="作业本",
                                       label="纸型")
                with gr.Row():
                    word_start = gr.Number(label="单词起始题号", value=1,
                                           precision=0)
                    word_end = gr.Number(label="单词结束题号", value=32,
                                         precision=0)
                use_phrase = gr.Checkbox(label="有词组题型", value=True)
                with gr.Row():
                    phrase_start = gr.Number(label="词组起始题号", value=33,
                                             precision=0)
                    phrase_end = gr.Number(label="词组结束题号", value=50,
                                           precision=0)
                answers_tb = gr.Textbox(
                    label="标准答案清单（每行一题，题号可写可不写）",
                    lines=12,
                    placeholder="1 apple\n2 banana\n3 get up\n……\n"
                                "一题多个可接受写法用 || 或 / 分隔，如："
                                "colour || color")
                with gr.Row():
                    points_num = gr.Number(label="每题分值", value=1, precision=1)
                    mode_radio = gr.Radio(["宽松复核（推荐）", "严格", "宽松"],
                                          value="宽松复核（推荐）",
                                          label="判分模式")
                partial_cb = gr.Checkbox(label="词组题给部分分（默认不给）",
                                         value=False)
                roster_file = gr.File(label="花名册 CSV（姓名，学号），可选",
                                      file_types=[".csv"])
                with gr.Accordion("印卷模板（印卷才用，默认模板一般不用改）",
                                  open=False):
                    template_tb = gr.Textbox(
                        label="模板 JSON（name/word/phrase 三区的相对坐标）",
                        lines=4,
                        placeholder='{"name": [0.02, 0.01, 0.35, 0.08], '
                                    '"word": [0.34, 0.05, 0.66, 0.98], '
                                    '"phrase": [0.67, 0.05, 0.99, 0.98]}')
                create_btn = gr.Button("创建小测", variant="primary")
                create_status = gr.Markdown()

            with gr.Tab("2 扫描批改") as tab_scan:
                gr.Markdown("选小测 → 加载模型 → 上传试卷照片 → 开始批改，"
                            "改完一张出一张成绩卡。")
                scan_quiz = gr.Dropdown(label="选择小测", choices=choices)
                scan_info = gr.Markdown("请先选择一次小测。")
                model_md = gr.Markdown(model_status())
                load_btn = gr.Button("加载模型")
                files = gr.File(label="上传试卷照片（可多选）",
                                file_count="multiple", file_types=["image"])
                fallback_cb = gr.Checkbox(
                    label="PaddleOCR 降级识别（模型不可用时用，纯 CPU）",
                    value=False)
                grade_btn = gr.Button("开始批改", variant="primary")
                grade_progress = gr.Markdown()
                grade_hint = gr.Markdown()
                grade_cards = gr.HTML()

            with gr.Tab("3 成绩") as tab_results:
                gr.Markdown("看成绩、指派未识别的试卷、导出 Excel、做班级分析。")
                results_quiz = gr.Dropdown(label="选择小测", choices=choices)
                refresh_btn = gr.Button("刷新成绩")
                results_cards = gr.HTML()
                unsubmitted_md = gr.Markdown()
                gr.Markdown("### 姓名未识别的试卷")
                unassigned_df = gr.Dataframe(
                    headers=["试卷ID", "识别姓名", "学号", "得分"],
                    interactive=False)
                with gr.Row():
                    assign_result_dd = gr.Dropdown(label="未识别的试卷")
                    assign_student_dd = gr.Dropdown(label="指派给学生")
                assign_btn = gr.Button("确认指派")
                assign_status = gr.Markdown()
                gr.Markdown("### 导出与分析")
                export_btn = gr.Button("导出 Excel 成绩表", variant="primary")
                export_file = gr.File(label="下载")
                export_status = gr.Markdown()
                analysis_btn = gr.Button("生成班级分析")
                analysis_text = gr.Markdown()
                dist_plot = gr.Plot(label="分数段分布")
                perq_plot = gr.Plot(label="每题正确率（最差的在前）")
                wrong_df = gr.Dataframe(headers=["错词", "错的人数"],
                                        interactive=False)
                gr.Markdown("### 学生个人档案")
                with gr.Row():
                    hist_class_tb = gr.Textbox(label="班级")
                    hist_name_tb = gr.Textbox(label="学生姓名")
                hist_btn = gr.Button("查历次成绩")
                curve_plot = gr.Plot(label="成绩曲线")
                hist_df = gr.Dataframe(
                    headers=["日期", "测验", "得分", "正确率", "错题数"],
                    interactive=False)
                hist_wrong_df = gr.Dataframe(headers=["错词", "错的次数"],
                                             interactive=False)
                gr.Markdown("### 班级纵向走势")
                trend_class_tb = gr.Textbox(label="班级")
                trend_btn = gr.Button("看班级走势")
                trend_plot = gr.Plot(label="班级走势")
                trend_df = gr.Dataframe(
                    headers=["日期", "测验", "人数", "平均分", "平均正确率",
                             "及格率"],
                    interactive=False)
                gr.Markdown("### 历史备份")
                backup_class_tb = gr.Textbox(
                    label="班级（留空导出全部班级）")
                backup_btn = gr.Button("导出历史成绩备份包")
                backup_file = gr.File(label="下载")
                backup_status = gr.Markdown()

            with gr.Tab("4 复核") as tab_review:
                gr.Markdown("一屏一条：看手写原图裁剪，点“判对”或“判错”。")
                review_quiz = gr.Dropdown(label="选择小测", choices=choices)
                load_review_btn = gr.Button("加载待复核队列")
                review_status_md = gr.Markdown()
                review_crop = gr.Image(label="手写原图裁剪")
                review_detail = gr.Markdown()
                review_batch_md = gr.Markdown()
                with gr.Row():
                    correct_btn = gr.Button("✓ 判对", variant="primary")
                    wrong_btn = gr.Button("✗ 判错", variant="stop")
                    skip_btn = gr.Button("跳过")
                with gr.Row():
                    batch_correct_btn = gr.Button("本班这道题全部判对")
                    batch_wrong_btn = gr.Button("本班这道题全部判错")
                review_state = gr.State({"queue": [], "index": 0,
                                         "quiz_id": None})
                correct_state = gr.State(True)
                wrong_state = gr.State(False)

        # 事件绑定
        review_outputs = [review_state, review_status_md, review_crop,
                          review_detail, review_batch_md]
        create_btn.click(
            create_quiz,
            inputs=[title_tb, class_tb, paper_radio, word_start, word_end,
                    use_phrase, phrase_start, phrase_end, answers_tb,
                    points_num, mode_radio, partial_cb, roster_file,
                    template_tb],
            outputs=[create_status, scan_quiz, results_quiz, review_quiz])
        scan_quiz.change(select_quiz, inputs=[scan_quiz], outputs=[scan_info])
        load_btn.click(load_model, outputs=[model_md])
        grade_btn.click(grade_images,
                        inputs=[files, scan_quiz, fallback_cb],
                        outputs=[grade_progress, grade_cards, grade_hint])
        results_outputs = [results_cards, unsubmitted_md, unassigned_df,
                           assign_result_dd, assign_student_dd]
        refresh_btn.click(refresh_results, inputs=[results_quiz],
                          outputs=results_outputs)
        assign_btn.click(assign_student,
                         inputs=[assign_result_dd, assign_student_dd],
                         outputs=[assign_status]).then(
            refresh_results, inputs=[results_quiz], outputs=results_outputs)
        export_btn.click(do_export_excel, inputs=[results_quiz],
                         outputs=[export_file, export_status])
        analysis_btn.click(do_analysis, inputs=[results_quiz],
                           outputs=[analysis_text, dist_plot, perq_plot,
                                    wrong_df])
        hist_btn.click(do_student_history,
                       inputs=[hist_class_tb, hist_name_tb],
                       outputs=[curve_plot, hist_df, hist_wrong_df])
        trend_btn.click(do_class_trend, inputs=[trend_class_tb],
                        outputs=[trend_plot, trend_df])
        backup_btn.click(do_export_history, inputs=[backup_class_tb],
                         outputs=[backup_file, backup_status])
        load_review_btn.click(load_review_queue, inputs=[review_quiz],
                              outputs=review_outputs)
        correct_btn.click(review_decide,
                          inputs=[review_state, correct_state],
                          outputs=review_outputs)
        wrong_btn.click(review_decide, inputs=[review_state, wrong_state],
                        outputs=review_outputs)
        skip_btn.click(review_skip, inputs=[review_state],
                       outputs=review_outputs)
        batch_correct_btn.click(review_batch,
                                inputs=[review_state, correct_state],
                                outputs=review_outputs)
        batch_wrong_btn.click(review_batch,
                              inputs=[review_state, wrong_state],
                              outputs=review_outputs)
        # 下拉随用随读库：新会话打开页面、切换页签时都重新读一次，
        # 避免启动时算一次导致新会话选不到后来建的小测。
        quiz_dropdowns = [scan_quiz, results_quiz, review_quiz]
        app.load(refresh_quiz_dropdowns, outputs=quiz_dropdowns)
        tab_scan.select(refresh_quiz_dropdowns, outputs=quiz_dropdowns)
        tab_results.select(refresh_quiz_dropdowns, outputs=quiz_dropdowns)
        tab_review.select(refresh_quiz_dropdowns, outputs=quiz_dropdowns)

    return app


if __name__ == "__main__":
    app = build_app()
    port = int(os.environ.get("GRADIO_PORT", "7860"))
    share = os.environ.get("GRADIO_SHARE", "0") == "1"
    user = os.environ.get("GRADIO_USER", "")
    password = os.environ.get("GRADIO_PASS", "")
    if not (user and password):
        # 创空间是公开链接，学生作业是未成年人数据，必须上锁。
        # 未配账号密码时拒绝启动，避免无密码裸奔。
        raise SystemExit(
            "未配置 GRADIO_USER / GRADIO_PASS，拒绝启动："
            "创空间公开可访问，必须设置登录账号密码后再部署。")
    auth = (user, password)
    root_path = os.environ.get("GRADIO_ROOT_PATH", "")
    launch_kwargs = {"server_name": "0.0.0.0", "server_port": port,
                     "share": share, "auth": auth,
                     "allowed_paths": [BASE_DIR]}
    if root_path:
        launch_kwargs["root_path"] = root_path
    app.launch(**launch_kwargs)
