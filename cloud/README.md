# 初中英语听写小测自动批改

给初中英语老师用的课堂听写小测自动批改工具：老师建测验、手机扫卷，系统自动打分，
输出每人姓名、得分、错题；50 人班从扫卷到出成绩全程 15 分钟内。

核心设计：闭集匹配——标准答案老师提前就知道，识别时让模型做“最接近匹配”而非开放识别，
手写体容错率大幅提升。产品设计见《初中英语听写小测自动批改-产品设计-20261114.md》，
实施方案见《初中英语听写小测自动批改-实施方案-20261114.md》。

---

## 一、运行环境（亲验）

- 平台：魔塔 ModelScope Notebook，GPU 实例。
- 规格：8 核 CPU、32GB 内存、24GB 显存、100GB 持久盘（`/mnt/workspace`）。
  点启动就是 24GB 显存那档，实时界面里没有档位可选，不用选。
- 镜像：`ubuntu22.04-cuda13.0.3-py312-torch2.13.0-1.40.1`，
  已预装 Python 3.12 与 torch 2.13.0（CUDA 13.0）。
- GPU 免费额度：36 小时一次性额度（2026-11-14 亲验，老板号剩 36小时0分钟，满的），
  不是每月补；每次小测 GPU 开机约 10 分钟，一学期每周 3–5 场约用 9–15 小时。
- 免费档规则：单次运行最长 10 小时；闲置超 1 小时自动关闭；
  只有 `/mnt/workspace` 持久，其他路径实例一关就清空。

---

## 二、部署（三步，在实例里做）

```bash
# 第 1 步：传代码到实例，放到持久盘
# 把 tingxie 整个目录传到 /mnt/workspace/tingxie（用 Notebook 的上传功能或 git 都行）

# 第 2 步：装环境、下模型（约 10–20 分钟，只需做一次）
cd /mnt/workspace/tingxie
bash setup.sh

# 第 3 步：启动（一键起 vLLM 服务 + Gradio 应用）
bash run.sh
```

setup.sh 做四件事，可重复跑（已有东西自动跳过）：

1. 建虚拟环境 `/mnt/workspace/venv`（`--system-site-packages`，复用镜像预装的 torch 2.13.0，不重装）。
2. 装依赖（清华/阿里镜像）：vLLM、transformers、Gradio、openpyxl、PaddleOCR 等。
   vLLM 钉死 `0.32.0`——它是与 torch 2.13 兼容的版本线，0.33 起钉 torch 2.14，
   装 latest 会把预装 torch 换掉，所以不要升级。
3. 用 modelscope 从魔塔 CDN 下载 Qwen2.5-VL-7B-Instruct 到
   `/mnt/workspace/models/Qwen2.5-VL-7B-Instruct`（约 16.6GB，约 3 分钟，不走 HuggingFace）。
4. 自检：逐项检查 import、torch 版本、CUDA、模型文件、代码语法，失败项会列出来。

run.sh 启动前检查 venv、模型目录、GPU 三项，缺任何一项都拒绝启动并说明原因；
启动后先起 vLLM 服务（后台，端口 8000），等模型加载好再起 Gradio 应用（端口 7860）。
按 Ctrl+C 停止时会自动停掉后台的 vLLM 服务。

### 手机接入方式（只推荐 DSW 端口代理，部署时实测确认）

DSW 自带端口代理。run.sh 在 DSW 实例内检测到 `JUPYTER_NAME` 时自动启用，
Gradio 挂在 JupyterLab 的 `/proxy/7860/` 下，全程魔塔域名、国内直连、不用翻墙、不花钱。
老师手机打开方式：魔塔 → 我的 Notebook → 启动 GPU 实例 → 打开 JupyterLab →
把地址栏改成 run.sh 启动时打印的代理链接（形如
`<JupyterLab 地址>/${JUPYTER_NAME}/proxy/7860/`），收藏这个链接，下次直接点开就是应用。
老师手机须登录老板魔塔号（登一次记住）。
代理写法来自 TensorBoard 代理与 LLaMA Factory 同款 `GRADIO_ROOT_PATH` 写法，
部署时第一次要实测确认能打开。

不采用 Gradio share：`bash run.sh --share` 开关保留（默认关闭），但老师不能翻墙，
share 链接走美国隧道，国内访问不稳，不采用。

登录密码（可选）：如需给应用加一层登录密码，启动前设
`GRADIO_USER=老师 GRADIO_PASS=密码 bash run.sh`，打开要输用户名密码；
不设就不鉴权。端口代理本身走魔塔登录态，一般不用另设。

另：Notebook 的端口映射功能部署时顺手确认是否可用（只作验证，不作推荐用法）。

---

## 三、老师操作说明（一页）

```
启动实例 → 打开应用 → 建测验 → 扫卷 → 出分 → 复核 → 导 Excel → 关实例
```

1. **启动实例**：打开魔塔 Notebook，点“启动”，等实例跑起来。
2. **打开应用**：在实例终端里跑 `cd /mnt/workspace/tingxie && bash run.sh`，
   等出现访问地址，手机打开代理链接（魔塔 → 我的 Notebook → 打开 JupyterLab →
   地址栏改成打印出来的代理路径，收藏后下次直接点开）。
3. **建测验**（课前 1 分钟）：第 1 页填标题、班级，选纸型（作业本/印卷），
   粘贴答案清单（每行一题，如 `1 apple`），点“创建小测”。
   花名册 CSV（姓名，学号）首次使用上传一次，之后不用再传。
4. **扫卷**（课后 5 分钟）：第 2 页上传试卷照片（可多选），点“开始批改”，
   改完一张出一张成绩，第一张约 10 秒就出。
5. **看成绩**：第 3 页看成绩卡（错题红色、对题绿勾、拿不准的黄问号），
   点“导出 Excel 成绩表”下载，点“生成班级分析”看分布图和高频错词。
6. **复核**：第 4 页一屏一条，看手写原图，点“✓ 判对”或“✗ 判错”，1 秒一条；
   同一道题全班都错的，可以一键全改。
7. **关实例**：用完一定在魔塔页面手动关闭实例！不然空闲 1 小时才自动关，白烧 GPU 额度。

学生写法（开学讲一次）：首行写姓名 + 号数；答案按题号一题一行；词组内部一个空格隔开。

---

## 四、文件清单

| 文件 | 作用 |
|---|---|
| `app.py` | Gradio 应用：建测验 / 扫描批改 / 成绩 / 复核，四页 |
| `ocr.py` | vLLM 推理封装：作业本整页识别、印卷三区识别、闭集匹配 Prompt、PaddleOCR 降级、行裁剪 |
| `grader.py` | 判分引擎：标准化、单词/词组判分、宽松复核、部分分、分区计分 |
| `roster.py` | 花名册匹配：CSV 导入、姓名模糊匹配（编辑距离/拼音）、学号二次确认 |
| `export_excel.py` | openpyxl 导出三表：成绩排名 / 逐题矩阵 / 班级简报 |
| `analysis.py` | 班级分析：分数段分布、每题正确率、高频错词、成绩曲线（matplotlib） |
| `db.py` | SQLite 成绩库：小测、花名册、成绩、逐题明细、复核队列、历史查询 |
| `setup.sh` | 部署脚本：建 venv、装依赖、下模型、自检 |
| `run.sh` | 启动脚本：一键起 vLLM 服务 + Gradio 应用 |
| `README.md` | 本文件 |

数据与文件位置（全部在持久盘）：

| 内容 | 路径 |
|---|---|
| 虚拟环境 | `/mnt/workspace/venv` |
| 模型 | `/mnt/workspace/models/Qwen2.5-VL-7B-Instruct` |
| 数据库 | `/mnt/workspace/data/tingxie.db` |
| 试卷原图 | `/mnt/workspace/data/uploads/` |
| 错题裁剪图 | `/mnt/workspace/data/crops/` |
| Excel 导出 | `/mnt/workspace/data/exports/` |
| 服务日志 | `/mnt/workspace/logs/` |

---

## 五、常见问题

- **setup.sh 报错说 torch 版本不对**：venv 必须用 `--system-site-packages` 建，
  才能看到镜像预装的 torch 2.13.0。删掉 `/mnt/workspace/venv` 重新跑 `bash setup.sh`。
- **vLLM 起不来**：看 `/mnt/workspace/logs/vllm.log` 最后几十行；
  常见原因是显存被别的进程占了，重启实例再试。
- **run.sh 说 GPU 不可用**：确认启动的是 GPU 实例，不是 CPU 实例；确认 nvidia-smi 有输出。
- **手机打不开代理链接**：先确认实例还在跑、run.sh 没停；还不行就用电脑浏览器打开应用操作，
  或等部署时确认端口映射是否可用。
- **Gradio 打开是英文或排版怪**：换个浏览器试试；手机建议用 Safari/Chrome 打开。
- **图表里的中文显示为方框**：实例里没有中文字体。找一个中文字体 .ttf 文件
  （如 Noto Sans CJK SC），放到 `/mnt/workspace/fonts/`，重启应用即可。
- **识别准确率低**：先确认照片拍清楚了（不糊、不反光、整页入镜）；
  第一阶段先用 10–20 张干净卷实测，准确率低于 80% 就停下来调 Prompt 和阈值，
  不要硬上全班。
- **GPU 额度用完了**：批改页勾选“降级模式”，改用 PaddleOCR（CPU，长期免费），
  准确率会低很多，复核量上升，只应急用。
- **实例用着用着断了**：单次运行最长 10 小时、闲置 1 小时自动关是免费档规则；
  数据都在持久盘里，重开实例再跑 `bash run.sh` 即可，成绩不会丢。

---

## 六、隐私说明

学生姓名、成绩、试卷照片只存在老师自己的魔塔账号下（`/mnt/workspace`），不上传任何第三方；
不做人脸识别；导出 Excel 时不含照片原图。照片保留期限建议 1 学期，
到期后手动清理 `/mnt/workspace/data/uploads/` 即可（成绩与错题文字记录保留在数据库里）。
