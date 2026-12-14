#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""预热经典 OCR：初始化一次 PP-OCRv6（ONNX），把模型下好，并跑一张演示卷验证。

install.command 第二段调用（模型约 133MB，提前下好，免得首次批改现下载
等两分钟）。失败也不阻塞安装——首次批改时会自动下载。
用法：./venv/bin/python tools/warmup_classic.py [图片路径，默认 demo/A-rot.jpg]
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")

from app.ocr_adapters import ClassicPaddleOCRAdapter


def main():
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    img = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        base, "demo", "A-rot.jpg")
    if not os.path.exists(img):
        print("演示图片不存在：%s，跳过预热。" % img)
        return 0
    ad = ClassicPaddleOCRAdapter()
    ad.transcribe(img)
    print("预热完成：引擎 %s，识别出 %d 行文本。"
          % (ad.name, len(ad.last_lines)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
