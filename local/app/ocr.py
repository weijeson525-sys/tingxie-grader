# -*- coding: utf-8 -*-
"""本地识别封装：经典 PP-OCRv6（ONNX）+ 闭集切分。

本模块复用隔壁云端版 ocr.py 里的本地 CV 部分（图片预处理、透视纠正、
行带估算、题号锚点定位与裁图、结果归一化），去掉云端 VLM 部分
（VLRecognizer / vLLM / Prompt 构造），识别器换成本地
LocalRecognizer（PP-OCRv6 逐字识别 + app/segmentation.py 闭集切分）。
降级识别 paddle_fallback_recognize 切到 PP-OCRv5（与主引擎同一切分）。

与云端版的关键差异（本地适配）：
- 题号锚点与行带检测用的 PaddleOCR 实例改走共享 v6 ONNX 实例
  （ocr_adapters.get_shared_paddle）：云端版每次新建原生 PaddleOCR，
  Mac CPU 上原生 PIR 执行器会崩；共享实例还避免每张卷重复初始化。
- 识别器跑完 predict 后把 (文本, 框) 登记进 _PREDICT_CACHE，锚点裁图
  同一张图直接复用，不重复跑识别（grade_images 里识别与裁图用的是
  同一张预处理图）。
"""

import json
import math
import os
import re

MAX_EDGE = 2000  # 预处理后图片长边上限（像素）

# 印卷默认模板：相对坐标 [x0, y0, x1, y1]，按 2026-11-14 样张版式标定
DEFAULT_PRINT_TEMPLATE = {
    "name": [0.02, 0.01, 0.35, 0.08],    # 左上角姓名+号数
    "word": [0.34, 0.05, 0.66, 0.98],    # 中栏单词手写答案
    "phrase": [0.67, 0.05, 0.99, 0.98],  # 右栏词组/句子手写答案
}


def preprocess_image(src_path, dst_path=None):
    """图片预处理：EXIF 纠正方向、转 RGB、自动对比度、长边压到 2000。

    返回处理后图片的路径（默认覆盖原图同目录加 _prep 后缀）。
    """
    from PIL import Image, ImageOps

    if dst_path is None:
        base, ext = os.path.splitext(src_path)
        dst_path = base + "_prep" + (ext or ".jpg")
    img = Image.open(src_path)
    img = ImageOps.exif_transpose(img).convert("RGB")
    # 本地改动（与云端不同）：autocontrast 不用 cutoff=1。云端 cutoff=1
    # 是给 VLM 看图调的；本地 v6 读手写时它会把细笔画裁掉，实测 A 卷
    # 顶部手写"3号"被裁成"35"（E2E prep 文件 3/3 次稳定复现），导致认人
    # 失败；cutoff=0 时读回"3号"。不要改回 cutoff=1。
    img = ImageOps.autocontrast(img)
    w, h = img.size
    longest = max(w, h)
    if longest > MAX_EDGE:
        scale = MAX_EDGE / longest
        img = img.resize((round(w * scale), round(h * scale)), Image.LANCZOS)
    img.save(dst_path, "JPEG", quality=88)
    return dst_path


def perspective_correct(src_path, dst_path=None):
    """透视纠正：找最大四边形轮廓（纸面），拉正后保存。

    成功返回处理后路径；缺 cv2 或没找到四边形时返回 False，调用方用原图。
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return False
    img = cv2.imread(src_path)
    if img is None:
        return False
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(gray, 50, 150)
    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL,
                                   cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return False
    contours = sorted(contours, key=cv2.contourArea, reverse=True)
    quad = None
    for cnt in contours[:5]:
        peri = cv2.arcLength(cnt, True)
        approx = cv2.approxPolyDP(cnt, 0.02 * peri, True)
        if len(approx) == 4:
            quad = approx.reshape(4, 2).astype("float32")
            break
    if quad is None:
        return False
    # 四个角按左上、右上、右下、左下排序
    s = quad.sum(axis=1)
    d = np.diff(quad, axis=1).ravel()
    ordered = np.zeros((4, 2), dtype="float32")
    ordered[0] = quad[np.argmin(s)]
    ordered[2] = quad[np.argmax(s)]
    ordered[1] = quad[np.argmin(d)]
    ordered[3] = quad[np.argmax(d)]
    w_top = np.linalg.norm(ordered[1] - ordered[0])
    w_bot = np.linalg.norm(ordered[2] - ordered[3])
    h_left = np.linalg.norm(ordered[3] - ordered[0])
    h_right = np.linalg.norm(ordered[2] - ordered[1])
    width = int(max(w_top, w_bot))
    height = int(max(h_left, h_right))
    if width < 100 or height < 100:
        return False
    dst = np.array([[0, 0], [width - 1, 0], [width - 1, height - 1],
                    [0, height - 1]], dtype="float32")
    matrix = cv2.getPerspectiveTransform(ordered, dst)
    warped = cv2.warpPerspective(img, matrix, (width, height))
    if dst_path is None:
        base, ext = os.path.splitext(src_path)
        dst_path = base + "_flat" + (ext or ".jpg")
    cv2.imwrite(dst_path, warped)
    return dst_path


def normalize_ocr_result(raw, standards):
    """把识别输出归一化为 {name, student_no, answers: {题号: {text, confidence}}}。

    兼容中英键名、high/medium/low 置信度写法；清单里有但识别没给的题
    补空文本 + 置信度“低”，保证判分时每题都有记录。
    """
    conf_map = {"high": "高", "medium": "中", "low": "低",
                "高": "高", "中": "中", "低": "低"}
    result = {"name": "", "student_no": "", "answers": {}}
    if not isinstance(raw, dict):
        raw = {}
    name = raw.get("姓名") or raw.get("name") or ""
    no = raw.get("学号") or raw.get("student_no") or raw.get("no") or ""
    result["name"] = str(name).strip()
    result["student_no"] = str(no).strip()
    items = raw.get("答案") or raw.get("answers") or []
    for it in items:
        if not isinstance(it, dict):
            continue
        qnum = it.get("题号", it.get("num", it.get("qnum")))
        try:
            qnum = int(qnum)
        except (TypeError, ValueError):
            continue
        text = it.get("文本", it.get("text", ""))
        conf = it.get("置信度", it.get("confidence", "中"))
        conf = conf_map.get(str(conf).strip().lower(), "中")
        result["answers"][qnum] = {"text": str(text).strip(),
                                   "confidence": conf}
    for s in standards:
        qnum = s["num"]
        if qnum not in result["answers"]:
            result["answers"][qnum] = {"text": "", "confidence": "低"}
    return result


# ---------------------------------------------------------------------------
# 识别结果缓存：同一张图只跑一次 predict（识别与锚点裁图共用）。
# key: (图片绝对路径, mtime_ns, size)，value: [(识别文本, 检测框四点坐标)]
# ---------------------------------------------------------------------------
_PREDICT_CACHE = {}


def _cache_key(image_path):
    abs_path = os.path.abspath(image_path)
    try:
        st = os.stat(abs_path)
        return (abs_path, st.st_mtime_ns, st.st_size)
    except OSError:
        return (abs_path, 0, 0)


def _remember_predict(image_path, boxes):
    """识别器跑完 predict 后把 (文本, 框) 登记进缓存，供锚点裁图复用。"""
    _PREDICT_CACHE[_cache_key(image_path)] = list(boxes)


def _paddle_text_boxes(image_path):
    """PaddleOCR 全图检测，返回 [(文本, (x0,y0,x1,y1), (cx,cy))]。

    只用检测框与识别文本做题号定位，不用它读手写答案。
    优先复用识别器同一张图的 predict 结果（LocalRecognizer 登记的缓存）；
    缓存未命中时用共享 v6 ONNX 实例跑一次。PaddleOCR 不可用或检测失败
    时返回 []。
    """
    abs_path = os.path.abspath(image_path)
    key = _cache_key(abs_path)
    cached = _PREDICT_CACHE.get(key)
    if cached is not None:
        raw = cached
    else:
        try:
            from .ocr_adapters import get_shared_paddle, predict_with_lock
            ocr = get_shared_paddle()
            result = predict_with_lock(ocr, abs_path)
        except Exception:
            return []
        raw = []
        for page in result or []:
            texts = getattr(page, "rec_texts", None) or []
            polys = getattr(page, "dt_polys", None) or []
            for i, text in enumerate(texts):
                raw.append((str(text),
                            polys[i] if i < len(polys) else None))
        _PREDICT_CACHE[key] = raw
    boxes = []
    for text, poly in raw:
        if poly is None:
            continue
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
        boxes.append((str(text), (x0, y0, x1, y1),
                      ((x0 + x1) / 2.0, (y0 + y1) / 2.0)))
    return boxes


def estimate_row_bands(image_path, n_questions):
    """估算作业本每题所在的行带（y0, y1 相对坐标），供错题裁图用。

    PaddleOCR 可用时按文字框 y 分组（gap 8 像素），去掉首行姓名行；
    不可用时按等分兜底（首行占 8% 高度）。
    （本地版：检测走 _paddle_text_boxes 共享 ONNX 实例，分组逻辑与云端版一致。）
    """
    from PIL import Image

    img = Image.open(image_path)
    w, h = img.size
    bands = []
    try:
        boxes = _paddle_text_boxes(image_path)
        ys = sorted((box[1], box[3]) for _t, box, _c in boxes)
        groups = []
        for y0, y1 in ys:
            if groups and y0 - groups[-1][1] <= 8:
                groups[-1][1] = max(groups[-1][1], y1)
            else:
                groups.append([y0, y1])
        # 首行一般是姓名+号数，去掉
        if len(groups) > n_questions:
            groups = groups[1:]
        for y0, y1 in groups[:n_questions]:
            bands.append((max(0, y0 - 4) / h, min(h, y1 + 4) / h))
    except Exception:
        bands = []
    if len(bands) < n_questions:
        # 等分兜底：首行 8% 为姓名行，剩余高度 n 等分
        top = 0.08
        step = (1.0 - top) / max(n_questions, 1)
        bands = [(top + i * step, top + (i + 1) * step)
                 for i in range(n_questions)]
    return bands[:n_questions]


def crop_row(image_path, band, dst_path):
    """按行带裁全宽一条，返回裁图路径。band 为 (y0, y1) 相对坐标。"""
    from PIL import Image

    img = Image.open(image_path)
    w, h = img.size
    y0, y1 = band
    img.crop((0, int(h * y0), w, int(h * y1))).save(dst_path, "JPEG", quality=92)
    return dst_path


# ---------------------------------------------------------------------------
# 题号锚点机制：只认题号，跟着题号找答案。
# 学生不严格按一题一行/一列排版，行带等分裁图会切错题。改为：
# 1) PaddleOCR 定位带圈题号 ①-⑮（只认题号，不认手写内容）；
# 2) 题号按数值顺序连成阅读路径，文字框按到路径段的投影归属到题号；
# 3) 每题的答案区 = 题号框 + 归属文字框的外包框，裁图与重读都用它。
# （与云端版同实现，仅 _paddle_text_boxes 的引擎来源不同，见上。）
# ---------------------------------------------------------------------------

# 带圈数字 ①-⑳（U+2460-U+2473）→ 题号
CIRCLED_DIGITS = {chr(0x2460 + i): i + 1 for i in range(20)}

# 锚点缓存：同一张图只定位一次（识别与裁图共用）。
# key: (图片绝对路径, mtime_ns, size)，value: (anchors, boxes)
_ANCHOR_CACHE = {}

_LEADING_NUM_RE = re.compile(r"^\s*[（(\[]?(\d{1,3})\s*[.)、．:：)]")


def _extract_number(text):
    """从一串识别文本里抽题号。带圈数字优先，其次行首数字。

    带圈数字是强信号（学生手写题号基本都带圈）；行首数字只在
    整页找不到带圈数字时才用，避免把学号误认成题号。
    返回 (题号, 是否带圈)，抽不到返回 (None, False)。
    """
    for ch in text:
        if ch in CIRCLED_DIGITS:
            return CIRCLED_DIGITS[ch], True
    m = _LEADING_NUM_RE.match(text)
    if m:
        return int(m.group(1)), False
    return None, False


def locate_number_anchors(image_path):
    """定位题号锚点：返回 ({题号: (cx, cy, box)}, 全部文字框)。

    先找带圈数字；带圈锚点少于 2 个时，再补行首数字锚点。
    结果按图片路径 + mtime + 大小缓存。
    """
    key = _cache_key(image_path)
    if key in _ANCHOR_CACHE:
        return _ANCHOR_CACHE[key]
    boxes = _paddle_text_boxes(image_path)
    circled = {}
    plain = {}
    for text, box, center in boxes:
        num, is_circled = _extract_number(text)
        if num is None or num < 1 or num > 60:
            continue
        target = circled if is_circled else plain
        if num not in target:
            target[num] = (center[0], center[1], box)
    anchors = dict(circled)
    if len(anchors) < 2:
        for num, val in plain.items():
            anchors.setdefault(num, val)
    _ANCHOR_CACHE[key] = (anchors, boxes)
    return anchors, boxes


def anchor_regions(image_path, n_questions):
    """跟着题号找答案区：返回 {题号: (x0,y0,x1,y1) 相对坐标}。

    不假设任何版式（不按行、不按列、不等分）：每个文字框归属离它
    最近的题号——答案总是紧跟在自己的题号后面，离自己的题号最近；
    每题的答案区 = 题号框 + 归属文字框的外包框（留白 12px）。
    离所有题号都太远的框（杂写/划痕）跳过；锚点少于 2 个时返回 {}，
    调用方回退行带裁图。
    """
    from PIL import Image

    img = Image.open(image_path)
    w, h = img.size
    anchors, boxes = locate_number_anchors(image_path)
    nums = sorted(anchors)
    if len(nums) < 2:
        return {}
    pts = [(anchors[n][0], anchors[n][1]) for n in nums]
    seg_lens = [math.hypot(pts[i + 1][0] - pts[i][0],
                           pts[i + 1][1] - pts[i][1])
                for i in range(len(pts) - 1)]
    seg_lens_sorted = sorted(seg_lens)
    median_seg = seg_lens_sorted[len(seg_lens_sorted) // 2]
    max_dist = max(median_seg * 1.5, 60.0)
    assigned = {n: [] for n in nums}
    for text, box, center in boxes:
        num, _ = _extract_number(text)
        if num is not None:
            continue  # 题号框本身不参与归属
        best_n, best_d = None, float("inf")
        for n in nums:
            ax, ay, _ = anchors[n]
            d = math.hypot(center[0] - ax, center[1] - ay)
            if d < best_d:
                best_n, best_d = n, d
        if best_n is None or best_d > max_dist:
            continue  # 离所有题号都太远，视为杂写/划痕
        assigned[best_n].append(box)
    regions = {}
    for n in nums:
        cx, cy, abox = anchors[n]
        xs = [abox[0], abox[2]]
        ys = [abox[1], abox[3]]
        for (x0, y0, x1, y1) in assigned[n]:
            xs.extend([x0, x1])
            ys.extend([y0, y1])
        pad = 12
        rx0 = max(0, min(xs) - pad) / w
        ry0 = max(0, min(ys) - pad) / h
        rx1 = min(w, max(xs) + pad) / w
        ry1 = min(h, max(ys) + pad) / h
        if rx1 - rx0 < 0.01 or ry1 - ry0 < 0.005:
            continue
        regions[n] = (rx0, ry0, rx1, ry1)
    return regions


def crop_region(image_path, region, dst_path):
    """按相对坐标区裁图，返回裁图路径。region 为 (x0,y0,x1,y1)。"""
    from PIL import Image

    img = Image.open(image_path)
    w, h = img.size
    x0, y0, x1, y1 = region
    img.crop((int(w * x0), int(h * y0),
              int(w * x1), int(h * y1))).save(dst_path, "JPEG", quality=92)
    return dst_path


# ---------------------------------------------------------------------------
# 本地识别器：PP-OCRv6（ONNX）+ 闭集切分，替代云端 VLRecognizer。
# ---------------------------------------------------------------------------

_NO_RE = re.compile(r"(\d{1,3})\s*号")
_NAME_STRIP = set("·•.。,，、；;：:（）()[]")


def _parse_name_no(raw_text):
    """从 OCR 原始文本里抽学生姓名与学号。

    演示卷首行是 "1号"/"2号"/"3号"；真实卷首行常是"张三 12号"。
    学号取第一个 "N号" 里的 N；姓名取该行去掉学号与杂字符后的剩余文本
    （含中文或字母才算，没有则为空，由花名册学号匹配认人）。
    """
    lines = [ln.strip() for ln in (raw_text or "").splitlines() if ln.strip()]
    for ln in lines:
        m = _NO_RE.search(ln)
        if not m:
            continue
        no = m.group(1)
        name = (ln[:m.start()] + ln[m.end():]).strip()
        name = "".join(c for c in name
                       if c not in CIRCLED_DIGITS and c not in _NAME_STRIP
                       and not c.isspace())
        if name and not re.search(r"[\u4e00-\u9fffA-Za-z]", name):
            name = ""
        return name, no
    return "", ""


class LocalRecognizer:
    """本地 PP-OCRv6 识别器，与云端 VLRecognizer 同接口。

    - ensure_loaded()：初始化共享 v6 ONNX 引擎（首次会下载模型约 133MB）；
    - recognize(quiz, image_path)：按纸型分派，返回 normalize_ocr_result 结构
      {"name", "student_no", "answers": {题号: {"text", "confidence"}}}，
      另附 "raw_text"（OCR 原始文本，供界面显示与入库备查）。
    - 作业本：整页 v6 逐字识别 + 闭集切分（app/segmentation.py）；
      印卷：按模板裁三区分别识别后合并。
    置信度：切分出的答案为"中"（逐字 OCR 不改错，可信度由判分复核兜底）；
    未切分出的题由 normalize_ocr_result 补空文本 + "低"。
    """

    def __init__(self):
        self._adapter = None
        self._loaded = False

    @property
    def mode(self):
        """当前模式：本地（纯 CPU，PP-OCRv6 ONNX）。"""
        return "本地"

    @property
    def is_loaded(self):
        return self._loaded

    def ensure_loaded(self):
        """确保 v6 引擎可用（初始化共享实例，首次下载模型）。"""
        if self._loaded:
            return self.mode
        from .ocr_adapters import ClassicPaddleOCRAdapter
        self._adapter = ClassicPaddleOCRAdapter()
        self._adapter._ensure()
        self._loaded = True
        return self.mode

    def _recognize_text(self, image_path, standards):
        """跑一次 v6 + 闭集切分，返回 (answers, raw_text)。

        standards: [{"num", "text", "variants"}]；切分 keys 用标准答案文本。
        """
        self.ensure_loaded()
        keys = {int(s["num"]): s.get("text", "") for s in standards}
        segments = self._adapter.transcribe(image_path, keys=keys)
        _remember_predict(image_path, self._adapter.last_boxes)
        raw_text = self._adapter.last_raw
        answers = {}
        for num, text in segments.items():
            answers[int(num)] = {"text": text, "confidence": "中"}
        return answers, raw_text

    def recognize_homework(self, image_path, standards):
        """作业本整页识别，返回归一化结果。"""
        answers, raw_text = self._recognize_text(image_path, standards)
        name, no = _parse_name_no(raw_text)
        merged = {"姓名": name, "学号": no,
                  "答案": [{"题号": n, "文本": a["text"], "置信度": a["confidence"]}
                          for n, a in sorted(answers.items())]}
        result = normalize_ocr_result(merged, standards)
        result["raw_text"] = raw_text
        return result

    def recognize_printed(self, image_path, standards, template=None):
        """印卷三区识别：按模板裁三区分别识别后合并，按题号排序。

        裁图存到图片同目录的 zones/ 子目录，方便事后核对。
        template 为相对坐标 dict，默认 DEFAULT_PRINT_TEMPLATE。
        """
        from PIL import Image

        template = template or DEFAULT_PRINT_TEMPLATE
        img = Image.open(image_path)
        w, h = img.size
        zones_dir = os.path.join(os.path.dirname(os.path.abspath(image_path)),
                                 "zones")
        os.makedirs(zones_dir, exist_ok=True)
        base = os.path.splitext(os.path.basename(image_path))[0]

        def _crop(zone):
            x0, y0, x1, y1 = template[zone]
            path = os.path.join(zones_dir, "%s_%s.jpg" % (base, zone))
            img.crop((int(w * x0), int(h * y0),
                      int(w * x1), int(h * y1))).save(path, "JPEG", quality=92)
            return path

        self.ensure_loaded()
        name_path = _crop("name")
        self._adapter.transcribe(name_path)
        _remember_predict(name_path, self._adapter.last_boxes)
        name, no = _parse_name_no(self._adapter.last_raw)
        merged = {"姓名": name, "学号": no, "答案": []}
        raw_parts = [self._adapter.last_raw]
        kind_to_zone = {"单词": "word", "词组": "phrase"}
        zone_of = {}
        for s in standards:
            zone_of.setdefault(kind_to_zone.get(s.get("kind"), "word"),
                               []).append(s)
        for zone, zone_standards in zone_of.items():
            if not zone_standards:
                continue
            answers, raw_text = self._recognize_text(_crop(zone),
                                                     zone_standards)
            raw_parts.append(raw_text)
            merged["答案"].extend(
                {"题号": n, "文本": a["text"], "置信度": a["confidence"]}
                for n, a in sorted(answers.items()))
        merged["答案"].sort(key=lambda it: it["题号"])
        result = normalize_ocr_result(merged, standards)
        result["raw_text"] = "\n".join(p for p in raw_parts if p)
        return result

    def recognize(self, quiz, image_path):
        """按小测纸型分派识别。quiz 为 db.get_quiz 返回的 dict。"""
        standards = quiz.get("answers") or quiz.get("standards") or []
        if isinstance(standards, str):
            standards = json.loads(standards)
        if quiz.get("paper_type") == "印卷":
            template = quiz.get("print_template") or None
            if isinstance(template, str):
                template = json.loads(template)
            return self.recognize_printed(image_path, standards, template)
        return self.recognize_homework(image_path, standards)


def paddle_fallback_recognize(image_path, standards):
    """v5 降级识别：主引擎 v6 不可用时的备选（PP-OCRv5 + 闭集切分）。

    与云端版同接口同返回结构；云端版是"模型不可用时用 PaddleOCR"，
    本地版主引擎已是 PaddleOCR v6，降级即切到 v5（实测弱于 v6，
    只作备选）。姓名/学号与置信度口径与 LocalRecognizer 一致。
    """
    from .ocr_adapters import ClassicPaddleOCRAdapter
    adapter = ClassicPaddleOCRAdapter(ocr_version="PP-OCRv5")
    keys = {int(s["num"]): s.get("text", "") for s in standards}
    segments = adapter.transcribe(image_path, keys=keys)
    _remember_predict(image_path, adapter.last_boxes)
    raw_text = adapter.last_raw
    name, no = _parse_name_no(raw_text)
    merged = {"姓名": name, "学号": no,
              "答案": [{"题号": int(n), "文本": t, "置信度": "中"}
                      for n, t in sorted(segments.items())]}
    result = normalize_ocr_result(merged, standards)
    result["raw_text"] = raw_text
    return result
