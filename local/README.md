# 听写批改（本地版）——改卷子赛马本方向的一条龙交付

纯 CPU、不联网、数据只存本地的初中英语听写小测自动批改产品原型。
8GB 内存普通笔记本可跑。

## 快速开始

```bash
cd tingxie-local
python3 -m venv venv && source venv/bin/activate
pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements-classic.txt  # 主引擎 PP-OCRv6
python -m app.app
# 打开 http://127.0.0.1:7860
```

详见 `docs/部署指南.md`。

## 目录

- `docs/解决方案.md`——设计＋架构＋部署＋成本＋与云端路线对比
- `docs/部署指南.md`——8GB 笔记本从零装到跑起来
- `app/`——应用代码
  - `app.py`：Gradio 四页签（1 建测验 / 2 扫描批改 / 3 成绩 / 4 复核，
    以云端版为底版原样采用，只换引擎层）
  - `grading.py`：闭集匹配判分引擎（纯规则）
  - `grader.py`：云端兼容判分接口（sb.→someone、...占位符已对齐）
  - `ocr.py`：本地识别器（PP-OCRv6＋闭集切分）＋题号锚点裁图
  - `ocr_adapters.py`：PaddleOCR 适配（v6 主引擎，ONNX；v5 可降级）
  - `segmentation.py`：闭集切分（答案序列模糊对齐＋锚点切分）
  - `db.py`：SQLite（小测/花名册/成绩/复核）
  - `roster.py`：花名册匹配
  - `analysis.py`：班级分析图表
  - `export_excel.py`：Excel 三表导出
  - `quiz_data.py`：实测卷标准答案与地面真值
- `tests/`——端到端实测
  - `smoke_test.py`：功能冒烟（`./venv/bin/python -m tests.smoke_test`）
  - `e2e_v6_test.py`：v6 全流程实测（须用带 paddleocr 的环境跑）
  - `test_segmentation.py`：切分单元验证（用已保存的 OCR 输出，不调模型）
  - `e2e_report.md`：旧实测报告（VLM 对照，历史数据）
  - `e2e_results.json`：实测数字
  - `e2e-成绩表.xlsx`：导出冒烟产物
- `data/`——本地数据（tingxie.db、上传照片、复核裁剪图、原始转写）

## 实测结论（3 张真实听写纸，45 题）

| 引擎（转写＋判分） | 自动判定 | 复核后 |
|---|---|---|
| 逐字输入（引擎隔离测试） | 43/43（100%） | 45/45（100%） |
| **经典 PP-OCRv6＋闭集切分（主引擎）** | **43/43（100%）** | **45/45（100%）** |
| PaddleOCR-VL 0.9B | 39/42（92.9%） | 42/45（93.3%） |
| Ministral 3B | 38/43（88.4%） | 40/45（88.9%） |

关键发现：两个视觉语言模型都会悄悄改学生拼写错误（encuragen→encourage、
be difference from→be different from），主引擎必须用逐字 OCR（经典 PaddleOCR）。
2026-11-15：切分已打通，v6 实测自动分 A 12/15、B 6/15、C 10/15，与真值完全一致；
VL 引擎已从应用移除，只留研究数据。
