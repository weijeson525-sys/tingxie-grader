# 端到端实测报告：本地批改产品（3 张真实听写纸）

测试卷：15 题词组听写；3 名学生（A=3号、B=2号、C=1号）；
地面真值：A 14/15、B 7/15、C 12/15（作者亲读照片逐字抄录，
见 app/quiz_data.py）。标准答案重建方法见该文件头注释。

## 结论先行

- **判分引擎本身是对的**：逐字输入时，自动判定 43/43（100.0%），
  复核后 45/45（100.0%）——引擎＋复核能把拼写错误全部抓出来，
  前提是转写逐字不改。
- **PaddleOCR-VL 0.9B＋判分**：自动判定 39/42（92.9%），3 题进复核，
  复核后 42/45（93.3%）。
- **Ministral 3B＋判分**：自动判定 38/43（88.4%），2 题进复核，
  复核后 40/45（88.9%）。
- **关键发现：两处自动改错（B-10 encuragen、C-15 be difference from）在两家 VLM 转写里都被改对了，判分引擎无能为力**——转写层把证据销毁了，判分层看不到错误。这是转写层缺陷，不是判分层缺陷；产品主引擎必须用逐字 OCR（经典 PaddleOCR），VLM 只能做结构/兜底。
- **经典 PaddleOCR PP-OCRv5＋判分**：自动判定 14/45（31.1%），0 题进复核，复核后 14/45（31.1%）。

## 各引擎逐张得分（引擎分 / 真实分 / 复核后分）

| 引擎 | A | B | C |
|---|---|---|---|
| 逐字输入 | 14 / 14 / 14 | 7 / 7 / 7 | 12 / 12 / 12 |
| Ministral 3B | 13 / 14 / 13 | 8 / 7 / 8 | 13 / 12 / 13 |
| PaddleOCR-VL 0.9B | 13 / 14 / 13 | 7 / 7 / 8 | 13 / 12 / 13 |
| 经典 PP-OCRv5 | 1 / 14 / 1 | 0 / 7 / 0 | 1 / 12 / 1 |

## 逐字输入（引擎隔离测试）：自动判定错误 0 处

无自动判定错误。


进复核 2 题：
- B-9：疑似笔误：need → needs（差1个字母）；识别为“meet the need”，标准答案“meet the needs”，老师应判错
- C-9：疑似笔误：need → needs（差1个字母）；识别为“meet the need”，标准答案“meet the needs”，老师应判错

## Ministral 3B 转写：自动判定错误 5 处

- A-2（判对/实错）：识别为“be made of”，标准答案“be made of”
- A-5（判错/实对）：识别为“spend time doing sth”，标准答案“spend (in) doing sth”
- A-11（判错/实对）：识别为“create solve the problem”，标准答案“solve the problem”
- B-10（判对/实错）：识别为“encourage sb. to do sth”，标准答案“encourage sb. to do sth”
- C-15（判对/实错）：识别为“be different from”，标准答案“be different from”

进复核 2 题：
- B-9：疑似笔误：need → needs（差1个字母）；识别为“meet the need”，标准答案“meet the needs”，老师应判错
- C-9：疑似笔误：need → needs（差1个字母）；识别为“meet the need”，标准答案“meet the needs”，老师应判错

## PaddleOCR-VL 0.9B 转写：自动判定错误 3 处

- A-11（判错/实对）：识别为“cause the problem”，标准答案“solve the problem”
- B-10（判对/实错）：识别为“encourage sb. to do sth”，标准答案“encourage sb. to do sth”
- C-15（判对/实错）：识别为“be different from”，标准答案“be different from”

进复核 3 题：
- B-7：疑似笔误：look → lock（差1个字母）；识别为“look the door.”，标准答案“lock the door”，老师应判对
- B-9：疑似笔误：need → needs（差1个字母）；识别为“meet the need”，标准答案“meet the needs”，老师应判错
- C-9：疑似笔误：need → needs（差1个字母）；识别为“meet the need”，标准答案“meet the needs”，老师应判错

## 经典 PP-OCRv5 转写：自动判定错误 31 处

- A-3（判错/实对）：识别为“”，标准答案“protect ... from”
- A-4（判错/实对）：识别为“”，标准答案“get wet”
- A-5（判错/实对）：识别为“be different from”，标准答案“spend (in) doing sth”
- A-6（判错/实对）：识别为“look up  lock the door  support sb.to dosth”，标准答案“look up”
- A-7（判错/实对）：识别为“”，标准答案“lock the door”
- A-8（判错/实对）：识别为“”，标准答案“support sb. to do sth”
- A-9（判错/实对）：识别为“”，标准答案“meet the needs”
- A-10（判错/实对）：识别为“”，标准答案“encourage sb. to do sth”
- A-11（判错/实对）：识别为“”，标准答案“solve the problem”
- A-12（判错/实对）：识别为“”，标准答案“cause sb. to do sth”
- A-13（判错/实对）：识别为“”，标准答案“show great interest in”
- A-14（判错/实对）：识别为“”，标准答案“too ... to”
- A-15（判错/实对）：识别为“”，标准答案“be different from”
- B-2（判错/实对）：识别为“be different from”，标准答案“be made of”
- B-3（判错/实对）：识别为“”，标准答案“protect ... from”
- B-4（判错/实对）：识别为“”，标准答案“get wet”
- B-7（判错/实对）：识别为“”，标准答案“lock the door”
- B-11（判错/实对）：识别为“”，标准答案“solve the problem”
- B-12（判错/实对）：识别为“”，标准答案“cause sb. to do sth”
- B-15（判错/实对）：识别为“”，标准答案“be different from”
- C-1（判错/实对）：识别为“meet the need”，标准答案“be good at”
- C-2（判错/实对）：识别为“”，标准答案“be made of”
- C-3（判错/实对）：识别为“”，标准答案“protect ... from”
- C-5（判错/实对）：识别为“be difference from”，标准答案“spend (in) doing sth”
- C-6（判错/实对）：识别为“”，标准答案“look up”
- C-7（判错/实对）：识别为“lock the door  support sb.to do sth”，标准答案“lock the door”
- C-8（判错/实对）：识别为“”，标准答案“support sb. to do sth”
- C-10（判错/实对）：识别为“”，标准答案“encourage sb. to do sth”
- C-11（判错/实对）：识别为“”，标准答案“solve the problem”
- C-12（判错/实对）：识别为“”，标准答案“cause sb. to do sth”
- C-14（判错/实对）：识别为“”，标准答案“too ... to”

进复核 0 题：
无。


## 耗时

- 判分引擎（纯规则）：每张 <10ms（3 张实测见 e2e_results.json）。
- PaddleOCR-VL 转写（本机弱虚拟机 1.5 核）：exit=0 elapsed=543s 2026-11-14T12:55:11Z；exit=0 elapsed=285s 2026-11-14T13:00:17Z；exit=0 elapsed=283s 2026-11-14T13:07:07Z。
  注：A 张 543 秒含约 4-5 分钟交互提示符空闲，真实计算约 285 秒。
- Ministral 转写：约 7-9 分钟/张（本机弱虚拟机，见 A/B/C-out.txt mtime 12:24/12:35/12:44）。
- 经典 PaddleOCR PP-OCRv5（弱虚拟机实测，ONNX 引擎，模型已缓存）：predict 约 20-24 秒/张（A 24.2s / B 20.1s / C 20.6s）、init 约 10 秒；“3-5 秒/张”是旧预期，已证伪。

## 自检与导出

- 分區计分自检通过（单词 1/2、词组 1/2，复核后总分 2/4）。
- Excel 导出冒烟：/home/hatch/workspace/projects/tingxie-local/tests/e2e-成绩表.xlsx（三表已生成）。
