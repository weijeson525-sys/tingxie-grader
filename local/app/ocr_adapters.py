# -*- coding: utf-8 -*-
"""识别引擎适配层：统一接口，多引擎可插拔。

接口：transcribe(image_path, keys=None) -> {题号: 识别文本}
keys 为本次小测的标准答案 {题号: 答案} 时，经典引擎用闭集切分
（app/segmentation.py，按答案序列对齐）返回逐题文本；keys 为空时
回落到旧的圈号解析（兼容演示与测试）。所有引擎在 transcribe 后把
原始文本存在 self.last_raw，供界面显示核对。

引擎一览：
- CachedTranscriptionEngine：读已有的转写输出文件（实测复现用，不跑模型）。
- PaddleOCRVLAdapter：调 llama-cli 跑 PaddleOCR-VL-1.6-GGUF（0.9B，BF16，
  1.82GB），纯 CPU 可跑。注意：它是视觉语言模型，会悄悄改学生拼写错误
  （实测：encuragen→encourage、be difference from→be different from），
  不能单独作为判分依据，必须配逐字核验或改用逐字 OCR。
- ClassicPaddleOCRAdapter：经典 PaddleOCR（逐字 OCR，无语言模型）——
  本产品的主引擎。默认 PP-OCRv6 medium（ONNX 引擎；实测逐字 40/45、
  零改错、最快，见 research_notes/ocr-engine-survey-20261114.md）。
  旧的圈号解析是 2026-11-15 00:12 老板实测“全部答案错误、其余无法识别”
  的根因（圈号常读错、多题合并成行导致错位覆盖），已废弃，改走闭集切分。
  环境变量可切回 v5：PADDLE_OCR_VERSION=PP-OCRv5（默认模型
  en_PP-OCRv5_mobile_rec，实测逐字 35/45）。

替换引擎只需在 app.py 的 ENGINE 选项里换一行，不动判分与界面代码。

共享实例（2026-11-15 界面换云端底版后加）：get_shared_paddle 按配置
缓存 PaddleOCR 实例，识别（ClassicPaddleOCRAdapter）与题号锚点裁图
（app/ocr.py 的 _paddle_text_boxes）共用，避免每张卷重复初始化
（每次约 9 秒＋模型加载）；predict 不是线程安全的，统一走
predict_with_lock。
"""

import os
import re
import subprocess
import threading

CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
CIRCLED_MAP = {c: i + 1 for i, c in enumerate(CIRCLED)}

# 共享 PaddleOCR 实例缓存：key=(ocr_version, det_model, rec_model, engine)。
_SHARED_OCR = {}
_SHARED_LOCK = threading.RLock()


def get_shared_paddle(ocr_version="PP-OCRv6", det_model="", rec_model="",
                      engine="onnxruntime"):
    """进程内共享的 PaddleOCR 实例（按配置缓存，懒创建）。"""
    key = (ocr_version, det_model, rec_model, engine)
    with _SHARED_LOCK:
        if key not in _SHARED_OCR:
            # PaddleX 健康检查超时只有 1 秒，慢网下会把可用源误判为不可用，
            # 关掉它（走 HuggingFace 下载实测可通）。
            os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK",
                                  "True")
            from paddleocr import PaddleOCR
            kwargs = {"lang": "en", "ocr_version": ocr_version}
            if rec_model:
                kwargs["text_recognition_model_name"] = rec_model
            if det_model:
                kwargs["text_detection_model_name"] = det_model
            if engine:
                kwargs["engine"] = engine
            _SHARED_OCR[key] = PaddleOCR(**kwargs)
        return _SHARED_OCR[key]


def predict_with_lock(ocr, image_path):
    """线程安全地跑一次 predict（与共享实例配套）。"""
    with _SHARED_LOCK:
        return ocr.predict(image_path)


def parse_ministral_text(text):
    """解析 Ministral 格式：每行 "N. 内容"。"""
    out = {}
    for line in text.splitlines():
        m = re.match(r"\s*(\d+)[.、．]\s*(.*)", line)
        if m:
            out[int(m.group(1))] = m.group(2).strip()
    return out


def parse_paddle_text(text):
    """解析 PaddleOCR-VL 格式：圈号 ①-⑮ 分隔，多题可能同行。

    注意 A 张输出里 "⑤" 出现两次（第一次后面是空行换行，第二次才有内容），
    取内容非空的最后一次。
    """
    # 先把圈号统一换成 "\nN. " 再按行解析
    for c, n in CIRCLED_MAP.items():
        text = text.replace(c, "\n%d. " % n)
    out = {}
    for line in text.splitlines():
        m = re.match(r"\s*(\d+)[.、．]\s*(.*)", line)
        if m:
            no, content = int(m.group(1)), m.group(2).strip()
            if content:  # 空内容不覆盖已有内容
                out[no] = content
            elif no not in out:
                out[no] = ""
    return out


class CachedTranscriptionEngine:
    """读已有转写文件的引擎（实测复现、演示用，不跑模型）。

    file_map: {sheet_id: 输出文件路径}，fmt: 'ministral' | 'paddle'
    """

    def __init__(self, file_map, fmt):
        self.file_map = file_map
        self.fmt = fmt
        self.name = "cached-%s" % fmt
        self.last_raw = ""

    def transcribe(self, image_path, keys=None):
        sheet = os.path.basename(image_path).split("-")[0]
        path = self.file_map.get(sheet)
        if not path or not os.path.exists(path):
            raise FileNotFoundError("no cached transcription for %s" % sheet)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.last_raw = text
        if self.fmt == "ministral":
            return parse_ministral_text(text)
        return parse_paddle_text(text)


class PaddleOCRVLAdapter:
    """实时跑 PaddleOCR-VL-1.6-GGUF（llama-cli，纯 CPU）。

    模型路径默认指向实测目录；部署时改成部署指南里的路径。
    单张耗时：本机弱虚拟机（1.5 核）约 285 秒；4 核笔记本预计 2-3 分钟。
    """

    def __init__(self, llama_cli, model, mmproj, threads=2, timeout=1200):
        self.llama_cli = llama_cli
        self.model = model
        self.mmproj = mmproj
        self.threads = threads
        self.timeout = timeout
        self.name = "paddleocr-vl-0.9b"
        self.last_raw = ""

    def transcribe(self, image_path, keys=None):
        cmd = [self.llama_cli, "-m", self.model, "--mmproj", self.mmproj,
               "-t", str(self.threads), "-c", "4096", "--temp", "0",
               "-s", "42", "-p", "OCR:", "--image", image_path]
        proc = subprocess.run(cmd, input="/exit\n", capture_output=True,
                              text=True, timeout=self.timeout)
        self.last_raw = proc.stdout
        if proc.returncode != 0:
            raise RuntimeError(
                "llama-cli 识别失败（exit %d）：%s"
                % (proc.returncode, (proc.stderr or "").strip()[-500:]))
        return parse_paddle_text(proc.stdout)


class ClassicPaddleOCRAdapter:
    """经典 PaddleOCR（逐字 OCR，无语言模型）——本产品主引擎。

    默认 PP-OCRv6 medium（ONNX 引擎）：2026-11-15 实测（弱虚拟机）
    逐字转写 40/45（A 11、B 15、C 14），B-10 encuragen 与 C-15
    be difference from 两处关键拼写错误原样保留、零改错；单张
    predict 约 18-23 秒（模型已缓存），init 约 9 秒。
    切分走 app/segmentation.py 的闭集切分（transcribe 须传 keys）。

    实现照 run-ppocr.py 的 ONNX 路子：PaddlePaddle 3.3.1 的 PIR 执行器
    在经典检测模型上必崩（NotImplementedError，
    ConvertPirAttribute2RuntimeAttribute，疑似 FPN 上采样 interpolate
    算子），故默认走 PaddleX 官方支持的 ONNX Runtime——模型仍是官方
    导出的同一套权重（_onnx 版），只换推理后端。

    环境变量：
      PADDLE_OCR_VERSION：PP-OCRv6（默认）或 PP-OCRv5；
      PADDLE_DET_MODEL / PADDLE_REC_MODEL：指定检测/识别模型名
        （v6 默认 PP-OCRv6_medium_det / PP-OCRv6_medium_rec；
         v5 默认不指定、走 paddleocr 内置默认，即
         PP-OCRv5_mobile_det / en_PP-OCRv5_mobile_rec）；
      PADDLE_ENGINE：默认 onnxruntime，空字符串 = Paddle 原生引擎。

    v5 回退实测（同切分）：逐字 35/45，A 11/15、B 5/15、C 9/15 自动分，
    弱于 v6（A 13、B 7、C 12），只作 v6 不可用时的备选。
    """

    # 各版本默认模型（paddleocr 3.7.0 注册表实测存在；v5 用空串走内置默认）。
    VERSION_DEFAULTS = {
        "PP-OCRv6": ("PP-OCRv6_medium_det", "PP-OCRv6_medium_rec"),
        "PP-OCRv5": ("", ""),
    }

    def __init__(self, raw_dir=None, engine=None, det_model="",
                 rec_model="", ocr_version=None):
        if ocr_version is None:
            ocr_version = os.environ.get("PADDLE_OCR_VERSION", "PP-OCRv6")
        self.ocr_version = ocr_version
        self.name = "classic-paddleocr-%s" % ocr_version.lower()
        self._ocr = None
        self.last_raw = ""
        self.last_lines = []
        self.last_boxes = []  # [(识别文本, 检测框四点坐标或 None)]，锚点裁图共用
        # 推理引擎：默认 onnxruntime；环境变量 PADDLE_ENGINE 可覆盖，
        # 空字符串表示用 Paddle 原生引擎。
        if engine is None:
            engine = os.environ.get("PADDLE_ENGINE", "onnxruntime")
        self.engine = engine
        defaults = self.VERSION_DEFAULTS.get(ocr_version, ("", ""))
        self.det_model = (det_model or os.environ.get("PADDLE_DET_MODEL", "")
                          or defaults[0])
        self.rec_model = (rec_model or os.environ.get("PADDLE_REC_MODEL", "")
                          or defaults[1])
        if raw_dir is None:
            base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            raw_dir = os.path.join(base, "data", "classic-raw")
        self.raw_dir = raw_dir

    def _ensure(self):
        """懒加载 PaddleOCR（import 只在第一次 transcribe 时发生；
        实例进程内共享，见 get_shared_paddle）。"""
        if self._ocr is not None:
            return
        self._ocr = get_shared_paddle(self.ocr_version, self.det_model,
                                      self.rec_model, self.engine)

    def transcribe(self, image_path, keys=None):
        self._ensure()
        results = predict_with_lock(self._ocr, image_path)
        lines = []
        boxes = []
        for r in results:
            d = r.json if hasattr(r, "json") else dict(r)
            # PaddleOCR 3.x 把 OCR 负载嵌在 d['res'] 下，顶层作回落
            payload = d.get("res", d) if isinstance(d, dict) else d
            texts = payload.get("rec_texts", []) or []
            # 检测框：旧版结果对象挂 .dt_polys 属性；paddleocr 3.7 的
            # OCRResult 是类 dict 对象，框在 json['res']['dt_polys'] 里
            # （rec_polys 与之同值，作回落）。两路都取不到时框为 None，
            # 锚点裁图退化为行带兜底。
            polys = getattr(r, "dt_polys", None) or []
            if not polys and isinstance(payload, dict):
                polys = (payload.get("dt_polys")
                         or payload.get("rec_polys") or [])
            lines.extend(texts)
            for i, t in enumerate(texts):
                boxes.append((t, polys[i] if i < len(polys) else None))
        text = "\n".join(lines)
        self.last_raw = text
        self.last_lines = lines
        self.last_boxes = boxes
        # 原始行文本存盘备查（判分只用解析结果，原文另存不丢）。
        try:
            os.makedirs(self.raw_dir, exist_ok=True)
            stem = os.path.splitext(os.path.basename(image_path))[0]
            with open(os.path.join(self.raw_dir, stem + ".txt"),
                      "w", encoding="utf-8") as f:
                f.write(text)
                if text:
                    f.write("\n")
        except OSError:
            pass
        # 有标准答案时走闭集切分（按答案序列对齐）；没有时回落旧的圈号解析。
        if keys:
            from app.segmentation import segment
            return segment(text, keys)
        return parse_paddle_text(text)
