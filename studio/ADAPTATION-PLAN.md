# 听写批改 Studio 适配方案（ADAPTATION-PLAN.md）

> 状态：草稿已验稿补完，可部署待 xGPU。最后更新 2026-11-15。
> 基线：DSW 版 `~/workspace/projects/tingxie/`（2026-11-15 19:38 重批验证通过，
> 成绩 id 14/15/16：11.0 / 7.0 / 9.0，锚点裁图 7/18）。
> 部署目标：魔塔创空间（Gradio + xGPU），老师唯一入口，一个固定链接，
> 拍照上传 → 后台批改 → 出成绩，全程无感。

## 0. 结论先行

- Studio 版 = DSW 版原样 + 6 处适配改动（见第 1 节），判分、识别、裁图、
  成绩卡、复核、导出逻辑与 DSW 版逐行一致。
- 本地已验证：全部 8 个 Python 文件 `py_compile` 通过；跨模块引用全对；
  冒烟测试 6/6 通过（省略号修复、判分、数据库、花名册、锚点解析、模块导入）。
- **部署前置条件（缺一不可）**：① xGPU 资格获批（组织审批进行中，见第 8 节）；
  ② 创空间 Secrets 里配好 `GRADIO_USER` / `GRADIO_PASS`（未配拒绝启动）；
  ③ 创建时 `sdk_version` 选 6.29.1，与 `requirements.txt` 的 pin 一致；
  ④ 用 `probe.py` 确认底座 torch 版本后再定 vllm 钉版（见第 3 节）。
- 未验证项（必须在创空间上实测，见第 9 节）：构建是否成功、冷启动时长、
  休眠唤醒后数据是否还在、密码锁是否生效、xGPU 上 vLLM 加载是否成功。

## 1. 相对 DSW 版的改动（app.py 仅 6 处，其余文件逐字节一致）

`diff` 钉死：Studio 版 `app.py`（893 行）与 DSW 版 `app.py`（846 行）之间
只有以下 6 处差异，其余全部逐行一致。

| # | 位置 | 改动 | 原因 |
|---|------|------|------|
| 1 | 文件头 docstring | 改为 Studio 版说明 | 部署方式、环境变量口径不同 |
| 2 | 导入 | 增加 `import glob` | `ensure_model_files` 查权重文件用 |
| 3 | 新增 `ensure_model_files()` | 首次启动从魔塔下载 Qwen2.5-VL-7B-Instruct 权重到持久盘（只下一次，之后复用） | 创空间没有 DSW 那种预置模型目录，权重须首次启动时自取 |
| 4 | `model_status()` | 文案增加首次下载说明（约 16GB，3–6 分钟） | 老师点“加载模型”时知道要等多久 |
| 5 | `load_model()` | 先调 `ensure_model_files()` 确保权重在盘，再 `ensure_loaded()` | 权重不到位时给明确提示，不直接报加载失败 |
| 6 | `__main__` 启动块 | `GRADIO_USER` / `GRADIO_PASS` 未配时 `SystemExit` 拒绝启动；`launch` 增加 `allowed_paths=[BASE_DIR]` | 创空间是公开链接，学生作业是未成年人数据，必须上锁；`allowed_paths` 让成绩卡里的裁图（`/file=` 绝对路径）能正常显示 |

其余模块（`analysis.py`、`db.py`、`export_excel.py`、`grader.py`、`ocr.py`、
`roster.py`）与 DSW 版**逐字节一致**（md5 见第 10 节），未做任何改动。
判分规则、识别流程、锚点裁图、成绩卡、复核队列、Excel 导出全部沿用
DSW 已验证通过的版本。

### 草稿抢救记录（2026-11-15 验稿时发现并修复）

首版草稿 `app.py`（850 行）有两类硬伤，已废弃，原文件保留为
`app.py.draft-20261115.bak`（部署时不用上传，仅作审计留底）：

1. **缩进被剥离，无法编译**：第 239–366 行（`select_quiz`、
   `refresh_quiz_dropdowns`、`model_status`、`load_model`、`_save_crops`、
   `_result_card_html`、`render_score_cards`）函数体缩进全丢，
   `py_compile` 报 `IndentationError`。
2. **大面积编造 API，与 DSW 模块对不上**：草稿调用了 db.py / analysis.py /
   export_excel.py / roster.py / ocr.py / grader.py 里根本不存在的函数与字段，
   例如 `db.list_result_cards`、`db.get_result_card`、`db.count_results`、
   `db.list_unassigned_results`、`db.assign_result_student`、
   `db.list_review_queue`、`db.apply_review_decision`、
   `analysis.analyze_quiz`、`analysis.student_history`、
   `match_student(name, roster)`（实为三参）、
   `recognize(path, standards, sections)`（实为 `recognize(quiz, image_path)`）、
   `grade_paper(quiz, recog)`（实为 `grade_paper(answers, standards)`）、
   `recog.get("crops")`（识别结果里没有 `crops` 键）、
   `quiz["standards"]`（实为 `quiz["answers"]`）、`student_id`（实为 `student_no`）。
   按草稿部署会在运行时处处报 `AttributeError` / `KeyError` / `TypeError`。

修复方法：以 DSW 版 `app.py` 为底重建，只保留草稿中正确的 Studio 增量
（docstring、`ensure_model_files`、`model_status`/`load_model` 的 Studio 文案、
`__main__` 密码锁 + `allowed_paths`），其余一律以 DSW 版为准。
重建后 `diff` 仅含上述 6 处改动，跨模块引用经 AST 检查全部对得上。

## 2. 两个关键修复已带入（DSW 2026-11-15 实测结论）

### 2.1 判分省略号修复（grader.py，md5 `929ad3812716accb43bfdc3794c57192`）

`normalize()` 原来只把全角省略号 `…`（U+2026）当占位符去掉，
ASCII `...` 没处理，导致 `Protect... from...`、`Too... to...` 全判错。
修复：`normalize` 增加 `re.sub(r"\.{2,}", " ", s)`（grader.py 第 89 行）。
DSW 重批验证：Q3、Q14 由错翻正，三张卷分数 9.0/6.0/8.0 → 11.0/7.0/9.0。

### 2.2 题号锚点修复（ocr.py，md5 `33493b52c5cc08902b1be90718a217f8`）

两个根因，两个修复（DSW 2026-11-15 16:15 验证通过）：

1. **引擎**：paddle 3.3.1 的静态推理器与 paddlex 不兼容
   （`NotImplementedError: ConvertPirAttribute2RuntimeAttribute`），
   三处 `PaddleOCR(...)` 构造均改加 `engine="paddle_dynamic"`。
2. **解析**：paddleocr 3.7 / paddlex 3.7.2 的 `OCRResult` 是 dict 子类且无
   `__getattr__` 兜底，`getattr(page, "rec_texts")` 恒为 `None`，解析恒返回空。
   新增 `_ocr_page_texts_polys(page)`（ocr.py 第 493 行），按
   字典 → `page.json["res"]` → 属性的顺序兼容取值，三处解析点改用它。

修复后 DSW 实测锚点：图1 6 个、图2 6 个、图3 4 个（共 15 题）；
重批裁图 18 张中 7 张为锚点裁图、11 张仍为行带兜底（题号未检出的题）。
锚点覆盖不全是 OCR 检出率问题，不是代码 bug；有锚点的题裁图能对上题号，
没检出的走行带兜底，批分不受影响。

## 3. 依赖钉版与依据（requirements.txt）

| 依赖 | 钉版 | 依据 |
|------|------|------|
| gradio | `==6.29.1` | **平台实测版本**：2026-11-15 测试创空间（modelscope.cn/studios/<your-modelscope-account>/test-xgpu-check）实测运行 Gradio 6.29.1。6.32.0 是 PyPI 最新版，但未在创空间上验证过，且草稿称“与 DSW 一致”无实测记录支撑。创建创空间时 `sdk_version` 也选 6.29.1，保持 pin 与 `sdk_version` 一致，避免构建时 pip 重装另一版。若部署时创建页提供更新的 `sdk_version`，把 pin 与 `sdk_version` 一起升到该版本。 |
| vllm | `==0.32.0` | DSW 实测组合；vLLM 只兼容特定 torch，0.32.0 对应 torch 2.13.x。torch 不在这里钉版，复用创空间底座镜像预装的 torch。 |
| paddleocr / paddlex / paddlepaddle | `==3.7.0` / `==3.7.2` / `==3.3.1` | DSW 实测组合。paddleocr 3.x 不会自动拉 paddlepaddle，必须显式装 CPU 版（只装 paddleocr 会报 RuntimeError、锚点检出 0）。换 paddle 版本前先确认 `engine="paddle_dynamic"` 绕过仍有效（见第 2.2 节）。 |
| transformers / accelerate / qwen-vl-utils / openai / openpyxl / pypinyin / pillow / opencv-python-headless / matplotlib / modelscope | 不钉版 | 由 pip 按 vllm 等主依赖的版本约束解析；均为稳定依赖，DSW 同款组合已验证。 |

### torch 探针（部署前必做）

创空间建好后、正式部署前，在创空间终端跑：

```
python probe.py
```

输出 Python / torch / CUDA / GPU / Gradio 版本与 `/mnt/workspace` 可写性、
剩余空间。若 torch 不是 2.13.x，按探针结果调整 `requirements.txt` 里的
vllm 版本（vLLM 官方兼容表：每个 vllm 版本对应一个 torch 版本范围），
改完再部署。`probe.py` 只读检查，不装包、不下载模型。

## 4. 持久化（数据放哪，重启丢不丢）

官方口径（ModelScope 创空间部署 Skill，2026-11-15 查阅）：
**默认每次重启数据丢失；持久化目录是 `/mnt/workspace`；转移/重命名创空间时
数据仍会丢失。**

本应用的全部落盘路径都在 `/mnt/workspace` 下，休眠唤醒、重启后数据都在：

| 内容 | 路径 | 环境变量 |
|------|------|----------|
| SQLite 成绩库 | `/mnt/workspace/data/tingxie.db` | `TINGXIE_DB` |
| 上传原图 | `/mnt/workspace/data/uploads/<quiz_id>/` | `TINGXIE_DATA` 改根目录 |
| 错题裁图 | `/mnt/workspace/data/crops/<quiz_id>/<stem>/` | 同上 |
| 导出文件 | `/mnt/workspace/data/exports/` | 同上 |
| 模型权重 | `/mnt/workspace/models/Qwen2.5-VL-7B-Instruct` | `MODEL_PATH` |

注意事项：

- 不要把数据写到 `/mnt/workspace` 之外（例如 `/tmp`、应用目录），重启会丢。
  代码里唯一的例外是锚点复核的临时裁图（`anchor_reread/`，写在原图同目录下，
  即持久盘内，无妨；且只是临时文件，丢了也不影响成绩）。
- **不要转移/重命名创空间**，否则持久盘数据丢失。真要迁移时先用“历史备份”
  功能导出 Excel 再重建。
- 磁盘占用估算：权重约 16GB + 每学期试卷照片与裁图（每张原图约 1–3MB，
  裁图很小），免费盘一般够用；`probe.py` 会报剩余空间，部署前看一眼。

## 5. 模型权重缓存（首次下载，之后复用）

- 首次点“加载模型”时，`ensure_model_files()` 检查 `MODEL_PATH` 下有没有
  `model-*.safetensors`；没有就用 `modelscope.snapshot_download` 从魔塔拉
  `Qwen/Qwen2.5-VL-7B-Instruct`（约 16GB，国内 CDN 约 3–6 分钟）到持久盘。
- 下载一次后永久复用：休眠唤醒、重启都不用重新下载（权重在持久盘里）。
- 加载模型本身（vLLM 进程内加载）约 1–2 分钟，之后常驻内存，随到随批。
- 若下载失败（网络问题），页面会明确提示，可重试，或先勾选
  “PaddleOCR 降级识别”用纯 CPU 识别顶着（只能做基础识别，效果不如 VLM）。

## 6. 密码锁（GRADIO_USER / GRADIO_PASS，必填）

- 创空间链接是固定公开链接，学生作业是未成年人数据，必须上锁。
- `app.py` 启动时检查：`GRADIO_USER` 与 `GRADIO_PASS` 任一未配，
  直接 `SystemExit` 拒绝启动，绝不无密码裸奔。
- 配置方法：创空间“设置 → 环境变量”（Secrets）里配好两个变量再部署，
  不要写进代码、不要提交进仓库。
- 老师的使用方式不变：打开链接 → 输入一次账号密码（浏览器可记住）→
  拍照上传 → 出成绩。账号密码由老板定好后告诉老师一人。

## 7. 冷启动说明（老师感知的等待时间）

| 场景 | 老师要等多久 | 说明 |
|------|-------------|------|
| 首次部署后第一次打开 | 约 3–6 分钟下载权重 + 约 1–2 分钟加载模型 | 只发生一次；建议老板先自己打开一遍，把模型下载并加载好，老师再用就是热的 |
| 平时打开（创空间运行中） | 秒开，模型已加载 | 直接上传批改 |
| 闲置休眠后打开 | 平台自动唤醒（约 1–3 分钟，平台行为）+ 模型重新加载约 1–2 分钟 | 权重在持久盘，不用重新下载；页面加载后点“加载模型”等一两分钟即可 |
| 换一台设备打开 | 同上 | 状态在服务端，与设备无关 |

给老师的口径一句话：第一次用之前老板会先打开一遍预热好；
平时打开就能用；如果很久没人用，第一次打开多等两三分钟唤醒。

## 8. 部署前置：xGPU 审批（当前卡点）

- 真正的听写应用必须跑在 GPU 上：Qwen2.5-VL-7B 进程内 vLLM 需要显存，
  免费 CPU（2v CPU / 8G 内存）跑不动 7B 模型，只能跑 PaddleOCR 降级识别。
- xGPU 资格申请中：已提交加入 `xGPU-Explorers` 组织申请（2026-11-15，
  状态“审批中”），另有“应用搭子 LV2”勋章路线（需先验证邮箱 + 加入勋章系统，
  邮箱验证被滑块卡住，待老板手机自验或重派任务）。两条路并行，取先到者。
  审批盯防 cron（`xgpu-approval-watch-daily`，每天约 09:15）正在盯，
  7 天（到 2026-11-22）未批会报一次。
- **获批之前不要部署真应用**：CPU 上部署只能验证界面走通，跑不了 VLM 批改，
  反而容易让老师误以为能用。获批后按第 9 节清单部署。

## 9. 部署清单（xGPU 获批后按序执行）

1. 创建创空间（Gradio 类型，`sdk_version` 选 6.29.1，云资源选 xGPU，
   镜像用平台推荐版；先设为非公开，跑通后再决定是否公开）。
2. 在创空间终端跑 `python probe.py`，确认 torch 版本与显存：
   torch 是 2.13.x 则直接用当前 `requirements.txt`；不是则先调整 vllm 钉版。
3. 在创空间 Secrets 里配 `GRADIO_USER` / `GRADIO_PASS`（值由老板定，
   不要写进代码或聊天记录）。
4. 上传全部文件：`app.py`、`analysis.py`、`db.py`、`export_excel.py`、
   `grader.py`、`ocr.py`、`roster.py`、`requirements.txt`、`probe.py`
   （`ADAPTATION-PLAN.md` 可一并上传作文档；`app.py.draft-20261115.bak`
   不用上传）。
5. 部署，确认状态“运行中”，打开链接验证：密码锁生效 → 建一次小测 →
   上传一张试卷 → 点“加载模型”（首次含下载，约 3–6 分钟）→ 批改出成绩卡 →
   成绩页、复核页、导出 Excel 各点一遍。
6. 实测三项待验证点并记录：① 冷启动时长（休眠后唤醒 + 模型加载）；
   ② 休眠唤醒后成绩数据是否还在；③ 密码锁在老师手机浏览器上是否正常。
7. 跑通后把链接给老师，并把账号密码单独告诉她。

## 10. 文件清单与校验

| 文件 | 行数 | md5 / 说明 |
|------|------|-----------|
| `app.py` | 893 | Studio 版（DSW 版 + 第 1 节 6 处改动） |
| `analysis.py` | 206 | 与 DSW 版逐字节一致（`c2beafae3ef7039f4130b4d5fc8c65fd`） |
| `db.py` | 555 | 与 DSW 版逐字节一致（`3bc4ee65d6e1bfeebc68a1c3dad50801`） |
| `export_excel.py` | 268 | 与 DSW 版逐字节一致（`4b522e85a09a4a7a16439615d72b8f1f`） |
| `grader.py` | 311 | 与 DSW 版逐字节一致（`929ad3812716accb43bfdc3794c57192`，含省略号修复） |
| `ocr.py` | 795 | 与 DSW 版逐字节一致（`33493b52c5cc08902b1be90718a217f8`，含锚点修复） |
| `roster.py` | 185 | 与 DSW 版逐字节一致（`a6e8dbd106e49c76788a82861cb6f4b9`） |
| `probe.py` | 66 | 新增：底座探针（部署前在创空间终端跑） |
| `requirements.txt` | 51 | 重写：Gradio 钉 6.29.1，paddle 三件套钉 DSW 实测组合 |
| `ADAPTATION-PLAN.md` | 本文件 | 适配方案 |
| `app.py.draft-20261115.bak` | 850 | 首版草稿（无法编译 + 编造 API，已废弃，仅审计留底，不部署） |

本地验证（2026-11-15）：`py_compile` 8 个 Python 文件全过；
跨模块引用 AST 检查全过（`db.*` / `analysis.*` / `ocr.*` 等调用均有定义）；
冒烟测试 6/6 通过（省略号归一化、判分端到端、数据库建测验、花名册匹配、
锚点解析兼容、模块导入）。Gradio 本机未装，`app.py` 无法在本机 import，
以 `py_compile` + AST 检查 + 与 DSW 已部署版 `diff` 仅 6 处改动为准。

## 11. DSW 遗留问题（与 Studio 适配无关，照单带入）

- 成绩卡多一行“词组 0/15.0”空小节（模板固定显示，不影响总分），DSW 侧已知，
  待修不紧急。
- 图3 第 15 题 `be different from` 看似与标准答案一致却判错（置信度“中”，
  疑原文有不可见字符差异），DSW 侧待 repr 查证；判分逻辑本身与 Studio 无关，
  查清后若需改 `grader.py`，两边同步更新。
- 三人姓名均未确认、图3 姓名未识别、Q9 两处待复核、第 5 题 `(in)` 口径——
  均为老师复核事项，不是代码问题。
