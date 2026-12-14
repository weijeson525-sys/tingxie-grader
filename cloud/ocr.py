"""VLM 识别封装：Qwen2.5-VL-7B + vLLM，闭集匹配写法。

两种走法：
- 作业本整页识别：整页传模型，按行切分、题号对齐；
- 印卷三区识别：姓名区 / 单词区 / 词组区分别裁图识别后合并。
Prompt 把标准答案清单放进去，让模型做最接近匹配而非开放识别。
输出统一结构化 JSON：{姓名, 学号, 答案列表[{题号, 文本, 置信度}]}。

题号锚点机制（2026-11-15 老板令引入）：学生不严格按一题一行/一列
排版，行带等分裁图会切错题。改为只认题号——PaddleOCR 定位带圈题号
①-⑮，文字框归属离它最近的题号（答案总跟在自己题号后面），
每题的答案区 = 题号框 + 归属文字框的外包框。低置信度的题按锚点裁图
单独重读一次；锚点不足时回退到整页识别 + 行带裁图。

降级：模型不可用时可用 paddle_fallback_recognize（PaddleOCR 纯 CPU 识别）。
"""

import base64
import io
import json
import math
import os
import re
import tempfile

from grader import edit_distance
from grader import normalize as _grade_normalize

DEFAULT_MODEL_PATH = "/mnt/workspace/models/Qwen2.5-VL-7B-Instruct"
DEFAULT_SERVED_NAME = "Qwen2.5-VL-7B-Instruct"
MAX_EDGE = 2000  # 预处理后图片长边上限（像素）

# 印卷默认模板：相对坐标 [x0, y0, x1, y1]，按 2026-11-14 样张版式标定
DEFAULT_PRINT_TEMPLATE = {
    "name": [0.02, 0.01, 0.35, 0.08],    # 左上角姓名+号数
    "word": [0.34, 0.05, 0.66, 0.98],    # 中栏单词手写答案
    "phrase": [0.67, 0.05, 0.99, 0.98],  # 右栏词组/句子手写答案
}


def model_path():
    """模型目录：环境变量 MODEL_PATH，默认 /mnt/workspace/models/...。"""
    return os.environ.get("MODEL_PATH", DEFAULT_MODEL_PATH)


def served_model_name():
    """vLLM 服务名：环境变量 MODEL_NAME，默认与模型目录同名。"""
    return os.environ.get("MODEL_NAME", DEFAULT_SERVED_NAME)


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
    img = ImageOps.autocontrast(img, cutoff=1)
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


def _answers_block(standards):
    """标准答案清单转成 Prompt 里的“题号. 答案”逐行文本。"""
    lines = []
    for s in standards:
        variants = s.get("variants") or [s.get("text", "")]
        lines.append("%d. %s" % (s["num"], " / ".join(variants)))
    return "\n".join(lines)


def build_homework_prompt(standards):
    """作业本整页识别 Prompt：闭集匹配，只输出 JSON。"""
    return (
        "这是一张初中英语听写小测的作业本页，学生手写了单词和词组答案。\n"
        "标准答案清单如下（题号. 答案，斜杠分隔的是等价变体）：\n"
        + _answers_block(standards) +
        "\n请按以下要求识别：\n"
        "1. 先读左上角或首行的学生姓名和学号（号数）。\n"
        "2. 再逐题读手写答案：每道题的答案一定是上面清单里对应题号的某个答案"
        "或它的接近写法（学生可能拼错一两个字母），不要凭空编造清单外的单词。\n"
        "3. 看不清的题如实标注置信度为“低”，文本写你最接近的猜测；完全没写的题文本写空字符串。\n"
        "4. 只输出一个 JSON 对象，不要输出任何其他文字，格式如下：\n"
        '{"姓名": "张三", "学号": "12", "答案": ['
        '{"题号": 1, "文本": "apple", "置信度": "高"}, '
        '{"题号": 2, "文本": "get up", "置信度": "中"}]}'
    )


def build_zone_prompt(standards, zone_name):
    """印卷分区识别 Prompt：只识别本区的题。"""
    return (
        "这是印好的听写小测卷子的%s区裁剪图，学生手写了答案。\n"
        "本区标准答案清单如下（题号. 答案，斜杠分隔的是等价变体）：\n"
        % zone_name
        + _answers_block(standards) +
        "\n请逐题读手写答案：每道题的答案一定是上面清单里对应题号的某个答案"
        "或它的接近写法（学生可能拼错一两个字母），不要凭空编造清单外的单词。\n"
        "看不清的题如实标注置信度为“低”，文本写你最接近的猜测；完全没写的题文本写空字符串。\n"
        "只输出一个 JSON 对象，不要输出任何其他文字，格式如下：\n"
        '{"答案": [{"题号": 1, "文本": "apple", "置信度": "高"}]}'
    )


def build_name_prompt():
    """印卷姓名区识别 Prompt：只读姓名和学号。"""
    return (
        "这是印好的听写小测卷子左上角姓名区的裁剪图，学生手写了姓名和学号（号数）。\n"
        "只输出一个 JSON 对象，不要输出任何其他文字，格式如下：\n"
        '{"姓名": "张三", "学号": "12"}'
    )


def build_single_question_prompt(num, standard_text, variants=None):
    """单题锚点重读 Prompt：只读题号 num 后面的手写答案。

    按实际写的读，不要改成标准答案（学生拼错也要如实读出来，
    判分由规则引擎做，不由模型改写）。
    """
    variants = variants or [standard_text]
    return (
        "这是第 %d 题的裁剪图，只包含题号 %d 后面的手写答案。\n"
        "这道题的标准答案是：%s。\n"
        "请读出学生实际写的内容：按手写原样读，学生拼错也如实读出来，"
        "不要改成标准答案；完全没写就写空字符串。\n"
        "看不清就如实标注置信度为“低”。只输出一个 JSON 对象，"
        "不要输出其他文字，格式如下：\n"
        '{"文本": "be good at", "置信度": "高"}'
        % (num, num, " / ".join(variants))
    )


def _extract_json_object(text):
    """从模型输出里抽出第一个完整 JSON 对象。

    处理 ```json 围栏；花括号计数，跳过字符串内的转义字符。
    解析失败返回 None。
    """
    if not text:
        return None
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[start:i + 1])
                except json.JSONDecodeError:
                    return None
    return None


def normalize_ocr_result(raw, standards):
    """把模型输出归一化为 {name, student_no, answers: {题号: {text, confidence}}}。

    兼容中英键名、high/medium/low 置信度写法；清单里有但模型没给的题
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


class VLRecognizer:
    """Qwen2.5-VL-7B 识别器，两种模式：

    - http：连 run.sh 起的 vLLM OpenAI 兼容服务（VLLM_BASE_URL，默认
      http://127.0.0.1:8000/v1），模型常驻、多次调用不重复加载；
    - in_process：vLLM 服务没起来时，进程内直接加载模型兜底。
    """

    def __init__(self, model_dir=None, base_url=None):
        self.model_dir = model_dir or model_path()
        if base_url is None:
            base_url = os.environ.get("VLLM_BASE_URL", "http://127.0.0.1:8000/v1")
        self.base_url = base_url.rstrip("/")
        self._client = None
        self._llm = None
        self._sampling = None

    @property
    def mode(self):
        """当前模式：http（服务可用）或 in_process（进程内兜底）。"""
        if self._llm is not None:
            return "in_process"
        return "http"

    @property
    def is_loaded(self):
        return self._client is not None or self._llm is not None

    def _http_available(self):
        """探一下 vLLM 服务是否活着（/models 200 即活）。"""
        import urllib.request

        try:
            req = urllib.request.Request(self.base_url + "/models",
                                         method="GET")
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status == 200
        except Exception:
            return False

    def ensure_loaded(self):
        """确保模型可用：优先 HTTP 服务，不可用则进程内加载。"""
        if self.is_loaded:
            return self.mode
        if self._http_available():
            from openai import OpenAI

            self._client = OpenAI(base_url=self.base_url, api_key="local")
            return "http"
        from vllm import LLM, SamplingParams

        gpu_util = float(os.environ.get("VLLM_GPU_UTILIZATION", "0.85"))
        max_len = int(os.environ.get("VLLM_MAX_MODEL_LEN", "4096"))
        self._llm = LLM(model=self.model_dir, dtype="bfloat16",
                        gpu_memory_utilization=gpu_util,
                        max_model_len=max_len,
                        limit_mm_per_prompt={"image": 1})
        self._sampling = SamplingParams(temperature=0.0, max_tokens=2048)
        return "in_process"

    def chat(self, image_path, prompt):
        """一图一问，返回模型输出文本。"""
        self.ensure_loaded()
        if self._client is not None:
            with open(image_path, "rb") as f:
                b64 = base64.b64encode(f.read()).decode("ascii")
            resp = self._client.chat.completions.create(
                model=served_model_name(),
                messages=[{"role": "user", "content": [
                    {"type": "image_url", "image_url": {
                        "url": "data:image/jpeg;base64," + b64}},
                    {"type": "text", "text": prompt}]}],
                temperature=0.0, max_tokens=2048)
            return resp.choices[0].message.content or ""
        abs_path = os.path.abspath(image_path)
        outputs = self._llm.chat(
            messages=[{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "file://" + abs_path}},
                {"type": "text", "text": prompt}]}],
            sampling_params=self._sampling)
        return outputs[0].outputs[0].text or ""

    def recognize_homework(self, image_path, standards):
        """作业本整页识别，返回归一化结果。

        先整页读一遍；再走题号锚点复核：置信度低的题按锚点裁图
        单独重读一次，取更接近标准答案的读法。锚点环节任何异常
        都不影响整页结果（直接回退）。
        """
        prompt = build_homework_prompt(standards)
        raw = _extract_json_object(self.chat(image_path, prompt))
        result = normalize_ocr_result(raw, standards)
        try:
            self._anchor_reread(image_path, standards, result)
        except Exception:
            pass
        return result

    def _anchor_reread(self, image_path, standards, result):
        """题号锚点复核：只重读置信度为“低”的题。

        按锚点裁出该题的图单独问模型一次；新读法比整页读法更接近
        标准答案（或其变体）时才替换，避免重读引入新错。
        """
        regions = anchor_regions(image_path, len(standards))
        if not regions:
            return
        std_by_num = {s["num"]: s for s in standards}
        tmp_dir = os.path.join(os.path.dirname(os.path.abspath(image_path)),
                               "anchor_reread")
        os.makedirs(tmp_dir, exist_ok=True)
        base = os.path.splitext(os.path.basename(image_path))[0]
        for num, ans in list(result.get("answers", {}).items()):
            if ans.get("confidence") != "低":
                continue
            region = regions.get(num)
            std = std_by_num.get(num)
            if not region or not std:
                continue
            crop_path = os.path.join(tmp_dir, "%s_q%d.jpg" % (base, num))
            try:
                crop_region(image_path, region, crop_path)
            except Exception:
                continue
            variants = std.get("variants") or [std.get("text", "")]
            prompt = build_single_question_prompt(num, std.get("text", ""),
                                                  variants)
            try:
                raw = _extract_json_object(self.chat(crop_path, prompt))
            except Exception:
                continue
            if not isinstance(raw, dict):
                continue
            new_text = str(raw.get("文本") or raw.get("text") or "").strip()
            new_conf = str(raw.get("置信度") or raw.get("confidence")
                           or "中").strip()
            new_conf = {"high": "高", "medium": "中", "low": "低"}.get(
                new_conf.lower(), new_conf if new_conf in ("高", "中", "低")
                else "中")
            old_text = ans.get("text") or ""
            if not new_text and not old_text:
                continue
            variants_n = [_grade_normalize(v) for v in variants]
            variants_n = [v for v in variants_n if v]
            if not variants_n:
                continue
            d_old = min(edit_distance(_grade_normalize(old_text), v)
                        for v in variants_n) if old_text else 99
            d_new = min(edit_distance(_grade_normalize(new_text), v)
                        for v in variants_n) if new_text else 99
            if d_new < d_old:
                ans["text"] = new_text
                ans["confidence"] = new_conf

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

        name_raw = _extract_json_object(
            self.chat(_crop("name"), build_name_prompt()))
        merged = {"姓名": "", "学号": "", "答案": []}
        if isinstance(name_raw, dict):
            merged["姓名"] = name_raw.get("姓名") or name_raw.get("name") or ""
            merged["学号"] = (name_raw.get("学号") or name_raw.get("student_no")
                             or name_raw.get("no") or "")
        kind_to_zone = {"单词": "word", "词组": "phrase"}
        zone_of = {}
        for s in standards:
            zone_of.setdefault(kind_to_zone.get(s.get("kind"), "word"),
                               []).append(s)
        zone_names = {"word": "单词", "phrase": "词组"}
        for zone, zone_standards in zone_of.items():
            if not zone_standards:
                continue
            raw = _extract_json_object(
                self.chat(_crop(zone),
                          build_zone_prompt(zone_standards,
                                            zone_names.get(zone, zone))))
            if isinstance(raw, dict):
                merged["答案"].extend(raw.get("答案") or raw.get("answers") or [])
        merged["答案"].sort(key=lambda it: int(it.get("题号", it.get("num", 0)))
                            if str(it.get("题号", it.get("num", 0))).isdigit()
                            else 0)
        return normalize_ocr_result(merged, standards)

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


def _ocr_page_texts_polys(page):
    """从 PaddleOCR 单页结果取 (rec_texts, dt_polys)，兼容三种形态。

    paddleocr 3.7 / paddlex 3.7.2 的 OCRResult 是 dict 子类且无 __getattr__ 兜底，
    getattr(page, "rec_texts") 恒为 None；按字典 → page.json["res"] → 属性的顺序取值。
    """
    try:
        texts = page.get("rec_texts")
        polys = page.get("dt_polys")
        if texts is not None or polys is not None:
            return (texts or [], polys or [])
    except Exception:
        pass
    try:
        res = page.json.get("res", {}) if hasattr(page, "json") else {}
        texts = res.get("rec_texts")
        polys = res.get("dt_polys")
        if texts is not None or polys is not None:
            return (texts or [], polys or [])
    except Exception:
        pass
    texts = getattr(page, "rec_texts", None) or []
    polys = getattr(page, "dt_polys", None) or []
    return (texts, polys)


def estimate_row_bands(image_path, n_questions):
    """估算作业本每题所在的行带（y0, y1 相对坐标），供错题裁图用。

    PaddleOCR 可用时按文字框 y 分组（gap 8 像素），去掉首行姓名行；
    不可用时按等分兜底（首行占 8% 高度）。
    """
    from PIL import Image

    img = Image.open(image_path)
    w, h = img.size
    bands = []
    try:
        from paddleocr import PaddleOCR

        ocr = PaddleOCR(use_textline_orientation=True, lang="en",
                        engine="paddle_dynamic")
        result = ocr.predict(image_path)
        boxes = []
        for page in result or []:
            _, polys = _ocr_page_texts_polys(page)
            for poly in polys:
                ys = [p[1] for p in poly]
                boxes.append((min(ys), max(ys)))
        boxes.sort()
        groups = []
        for y0, y1 in boxes:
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
# ---------------------------------------------------------------------------

# 带圈数字 ①-⑳（U+2460-U+2473）→ 题号
CIRCLED_DIGITS = {chr(0x2460 + i): i + 1 for i in range(20)}

# 锚点缓存：同一张图只跑一次 PaddleOCR（识别与裁图共用）。
# key: (图片绝对路径, mtime_ns, size)，value: (anchors, boxes)
_ANCHOR_CACHE = {}

_LEADING_NUM_RE = re.compile(r"^\s*[（(\[]?(\d{1,3})\s*[.)、．:：)]")


def _paddle_text_boxes(image_path):
    """PaddleOCR 全图检测，返回 [(文本, (x0,y0,x1,y1), (cx,cy))]。

    只用检测框与识别文本做题号定位，不用它读手写答案。
    PaddleOCR 不可用或检测失败时返回 []。
    """
    try:
        from paddleocr import PaddleOCR
    except ImportError:
        return []
    try:
        ocr = PaddleOCR(use_textline_orientation=True, lang="en",
                        engine="paddle_dynamic")
        result = ocr.predict(image_path)
    except Exception:
        return []
    boxes = []
    try:
        for page in result or []:
            texts, polys = _ocr_page_texts_polys(page)
            for i, text in enumerate(texts):
                poly = polys[i] if i < len(polys) else None
                if poly is None:
                    continue
                xs = [p[0] for p in poly]
                ys = [p[1] for p in poly]
                x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
                boxes.append((str(text), (x0, y0, x1, y1),
                              ((x0 + x1) / 2.0, (y0 + y1) / 2.0)))
    except Exception:
        return []
    return boxes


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
    abs_path = os.path.abspath(image_path)
    try:
        st = os.stat(abs_path)
        key = (abs_path, st.st_mtime_ns, st.st_size)
    except OSError:
        key = (abs_path, 0, 0)
    if key in _ANCHOR_CACHE:
        return _ANCHOR_CACHE[key]
    boxes = _paddle_text_boxes(abs_path)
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
# PaddleOCR 降级识别（纯 CPU）：模型不可用时的备选。
# 2026-11-16 按 DSW 三张真卷实测重写：旧实现按行顺序硬配题号，
# PaddleOCR 会把 2-4 行手写答案并成一行，导致 42/45 题错配
# （1.0/1.0/0.0 分）。新实现：按题号标记切段 + 文本最佳匹配对题号。
# ---------------------------------------------------------------------------

# 带圈数字正则（①-⑳，U+2460-U+2473；用 \u 转义，勿写字面）
_CIRCLED_NUM_RE = re.compile(r"[\u2460-\u2473]")

# plain 题号：独立的数字词元（行首或空白/括号后，后跟空白/标点/行尾），
# 如 "13"、"8."、"(8)"。方括号用 \u 转义，勿写字面。
_PLAIN_NUM_RE = re.compile(
    r"(?:^|[\s(（\[\u3010])(\d{1,2})(?=[\s.)、．:：)\u3011\]]|$)")

# 文本最佳匹配的接受阈值（标准化编辑距离）：只有近似匹配才覆盖阅读顺序。
# 实测：真实错配修正的距离为 0-9，错误匹配通常 ≥12；取 10。
_MATCH_MAX_DIST = 10

# 文本匹配所需的最少字母数：过短的文本没有匹配信息，直接走顺序。
_MATCH_MIN_ALPHA = 3


def _split_marked_segments(text):
    """把一行 OCR 文本按题号标记切成 [(题号或 None, 文本)]，按出现顺序排列。

    题号标记：带圈数字 ①-⑳，或独立的 plain 数字（"13"、"8."、"(8)"）。
    第一段若无标记则题号为 None（属于上一题号之后的答案，或行首无标记的答案）。
    """
    marks = []  # (正文起始下标, 标记起始下标, 题号)
    for m in _CIRCLED_NUM_RE.finditer(text):
        marks.append((m.end(), m.start(), CIRCLED_DIGITS[m.group(0)]))
    for m in _PLAIN_NUM_RE.finditer(text):
        marks.append((m.end(1), m.start(), int(m.group(1))))
    if not marks:
        return [(None, text)]
    marks.sort(key=lambda t: t[1])
    segments = []
    if marks[0][1] > 0:
        segments.append((None, text[:marks[0][1]].strip()))
    for i, (body_start, _, qnum) in enumerate(marks):
        end = marks[i + 1][1] if i + 1 < len(marks) else len(text)
        segments.append((qnum, text[body_start:end].strip()))
    return segments


def _clean_answer_body(body):
    """清理一段答案文本：去首尾空白与标点、去掉省略号占位符。

    省略号是学生写短语时的正常记号（Protect... from...），判分标准化
    本来就把它当占位符去掉；这里先去掉，避免判分器的占位符预检
    （含 … 直接判错）误伤。只去掉省略号与首尾标点，不动其他内容。
    """
    s = (body or "").strip()
    s = s.replace("…", " ")
    s = re.sub(r"\.{2,}", " ", s)
    s = s.strip(" \t\r\n.)、．:：)]}")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _parse_name_line(text):
    """解析姓名行，返回 (姓名, 学号)。

    "李华 3号" -> ("李华", "3")；"3号" -> ("", "3")；
    "李华 3" -> ("李华", "3")；"李华" -> ("李华", "")。
    只有座号时姓名留空，不把座号当姓名。
    """
    t = (text or "").strip()
    m = re.search(r"(\d{1,3})\s*\u53f7\s*$", t)
    if m:
        return t[:m.start()].strip(), m.group(1)
    m = re.search(r"(\d{1,3})\s*$", t)
    if m:
        return t[:m.start()].strip(), m.group(1)
    return t, ""


def _downscale_for_ocr(image_path):
    """防御性缩放：长边超过 MAX_EDGE（2000）时先压到 2000 再 OCR。

    18MP 原图会让 PaddleOCR 内存暴涨约 56GB、被 nohang 击杀；
    生产流程喂的 _prep 图已是小图，此处只防直接传入原图的情况。
    返回 (ocr 用路径, 临时文件路径或 None)，调用方负责删临时文件。
    """
    from PIL import Image

    try:
        with Image.open(image_path) as img:
            w, h = img.size
    except Exception:
        return image_path, None
    if max(w, h) <= MAX_EDGE:
        return image_path, None
    scale = MAX_EDGE / max(w, h)
    tmp_path = None
    try:
        tmp_fd, tmp_path = tempfile.mkstemp(suffix=".jpg", prefix="tingxie_ocr_")
        os.close(tmp_fd)
        with Image.open(image_path) as img:
            img.convert("RGB").resize(
                (round(w * scale), round(h * scale)), Image.LANCZOS).save(
                tmp_path, "JPEG", quality=92)
    except Exception:
        # mkstemp/save may fail (e.g. sandbox write wave): degrade to the
        # original path instead of crashing the whole fallback.
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        return image_path, None
    return tmp_path, tmp_path


def _best_match_qnum(body, std_by_qnum, assigned, last, marker=None):
    """歧义/无标记段的题号：文本与未分配标准答案的最佳匹配。

    标准化编辑距离 <= _MATCH_MAX_DIST 接受；否则按阅读顺序取 last 之后
    第一个未分配题号；再没有则取最小的未分配题号；都不行返回 None。
    文本太短（<3 个字母）时不做文本匹配，直接走顺序。
    距离相同时优先：标记+10（如 ① 可能是 ⑪ 误读）> 标记本身 > 顺序下一题。
    """
    cands = [n for n in std_by_qnum if n not in assigned]
    if not cands:
        return None

    def _rank(n):
        if marker is not None and n == marker + 10:
            return 0
        if marker is not None and n == marker:
            return 1
        if n == last + 1:
            return 2
        return 3

    alpha = sum(1 for ch in body if ch.isalpha())
    if alpha >= _MATCH_MIN_ALPHA:
        body_n = _grade_normalize(body)
        best = None  # ((距离, 偏好), 题号)
        for n in cands:
            std = std_by_qnum[n]
            variants = std.get("variants") or [std.get("text", "")]
            d = min(edit_distance(body_n, _grade_normalize(v))
                    for v in variants)
            key = (d, _rank(n))
            if best is None or key < best[0]:
                best = (key, n)
        if best is not None and best[0][0] <= _MATCH_MAX_DIST:
            return best[1]
    later = sorted(n for n in cands if n > last)
    if later:
        return later[0]
    return min(cands)


def paddle_fallback_recognize(image_path, standards):
    """PaddleOCR 纯 CPU 降级识别：模型不可用时的备选。

    做法（2026-11-16 按 DSW 三张真卷实测重写）：
    1) 防御性缩放：长边超 2000 先压到 2000（18MP 原图会 OOM 被击杀）；
    2) 首行解析姓名/学号（"李华 3号" → 姓名李华、学号 3；只有 "3号"
       时姓名留空）；首行若混入第一题答案，先按题号切开；
    3) 其余行按题号标记（带圈数字 ①-⑳、plain 数字）切段，每段归属
       自己的题号——OCR 常把 2-4 题答案并成一行，切段是关键修复；
    4) 标记歧义（不前进/重复/越界）或无标记的段，用文本与未分配
       标准答案的最佳匹配定题号，否则按阅读顺序取下一题。
       行带裁切重读未采用：行带由同一批并行的检测框导出，同样错乱，
       且等分假设学生一题一行（实测不成立）。
    置信度按与标准答案的编辑距离定：0 为高，<=2 为中，否则为低（与旧逻辑一致）。
    """
    from paddleocr import PaddleOCR

    ocr_path, tmp_path = _downscale_for_ocr(image_path)
    try:
        ocr = PaddleOCR(use_textline_orientation=True, lang="en",
                        engine="paddle_dynamic")
        result = ocr.predict(ocr_path)
        lines = []
        for page in result or []:
            texts, polys = _ocr_page_texts_polys(page)
            for i, text in enumerate(texts):
                y = min(p[1] for p in polys[i]) if i < len(polys) else 0
                lines.append((y, text))
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    lines.sort(key=lambda t: t[0])
    merged = {"姓名": "", "学号": "", "答案": []}
    if not lines:
        return normalize_ocr_result(merged, standards)
    std_by_qnum = {s["num"]: s for s in standards}
    # 首行：姓名行（可能混入第一题答案，先按题号切开）
    first_segs = _split_marked_segments(lines[0][1])
    segments = []
    if first_segs and first_segs[0][0] is None:
        name_part = first_segs[0][1]
        segments.extend(first_segs[1:])
        if name_part.strip():
            name, no = _parse_name_line(name_part)
            merged["姓名"] = name
            merged["学号"] = no
    else:
        segments.extend(first_segs)
    for _, text in lines[1:]:
        segments.extend(_split_marked_segments(text))
    # 逐段定题号：标记清晰直 assign；歧义/无标记走文本最佳匹配或顺序
    assigned = {}
    last = 0
    for marker, body in segments:
        body = _clean_answer_body(body)
        if not body:
            continue
        qnum = None
        if (marker is not None and marker in std_by_qnum
                and marker not in assigned and marker > last):
            qnum = marker
        else:
            qnum = _best_match_qnum(body, std_by_qnum, assigned, last,
                                    marker=marker)
        if qnum is None or qnum in assigned:
            continue
        std = std_by_qnum[qnum]
        variants = std.get("variants") or [std.get("text", "")]
        dist = min(edit_distance(body.lower(), v.lower()) for v in variants)
        conf = "高" if dist == 0 else ("中" if dist <= 2 else "低")
        assigned[qnum] = {"题号": qnum, "文本": body, "置信度": conf}
        last = max(last, qnum)
    merged["答案"] = [assigned[n] for n in sorted(assigned)]
    return normalize_ocr_result(merged, standards)
