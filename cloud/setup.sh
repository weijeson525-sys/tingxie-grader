#!/bin/bash
# 部署脚本：在魔塔 Notebook GPU 实例上装好听写批改应用。
# 用法：把 tingxie 代码目录传到实例的 /mnt/workspace/tingxie 后，在代码目录里跑：
#   bash setup.sh
# 做四件事：建 venv（在持久盘）、装依赖（国内镜像）、下模型（魔塔 CDN）、自检。
# 注意：venv、模型、数据全部放在 /mnt/workspace（持久盘），实例关闭不清空。
#
# 实例镜像亲验信息（2026-11-14 登老板号查看）：
#   镜像 ubuntu22.04-cuda13.0.3-py312-torch2.13.0-1.40.1，
#   已预装 Python 3.12 与 torch 2.13.0（CUDA 13.0）。
#   因此 venv 用 --system-site-packages 复用系统预装的 torch，能用就不重装；
#   vLLM 必须钉 0.32.0——它是与 torch 2.13 兼容的版本线，
#   0.33 起钉 torch 2.14，装 latest 会把预装 torch 换掉，千万不要装 latest。
# 实例规格：8 核 32GB 内存，24GB 显存，100GB 持久盘；点启动就是 24GB 那档，
# 实时界面里没有档位可选。

set -u
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
WORKSPACE="/mnt/workspace"
VENV="$WORKSPACE/venv"
MODEL_DIR="$WORKSPACE/models/Qwen2.5-VL-7B-Instruct"
VLLM_VERSION="0.32.0"  # 与 torch 2.13 兼容；0.33+ 钉 torch 2.14，不要升级
# pip 国内镜像：先清华，不通换阿里
PIP_INDEX="https://pypi.tuna.tsinghua.edu.cn/simple"
PIP_INDEX_FALLBACK="https://mirrors.aliyun.com/pypi/simple/"

pass_count=0
fail_count=0

step() { echo ""; echo "===== $1 ====="; }
ok()   { echo "[通过] $1"; pass_count=$((pass_count + 1)); }
bad()  { echo "[失败] $1"; fail_count=$((fail_count + 1)); }

step "0. 检查持久盘与 Python"
if [ ! -d "$WORKSPACE" ]; then
    echo "错误：$WORKSPACE 不存在。请确认这是在魔塔 Notebook 实例里跑。"
    exit 1
fi
ok "持久盘 $WORKSPACE 存在"
if ! command -v python3 >/dev/null 2>&1; then
    echo "错误：找不到 python3。"
    exit 1
fi
ok "系统 python3：$(python3 --version 2>&1)"
mkdir -p "$WORKSPACE/models" "$WORKSPACE/data" "$WORKSPACE/logs" "$WORKSPACE/fonts"

step "1. 建虚拟环境 $VENV（复用系统预装包）"
# --system-site-packages：venv 能直接用镜像预装的 torch 2.13.0，不用重装 2GB 的 torch。
if [ -x "$VENV/bin/python" ]; then
    if "$VENV/bin/python" -c "import torch" 2>/dev/null; then
        echo "虚拟环境已存在且能用系统 torch，直接复用。"
    else
        echo "已有的虚拟环境看不到系统 torch（建的时候没加 --system-site-packages），重建。"
        rm -rf "$VENV"
        python3 -m venv --system-site-packages "$VENV"
        echo "虚拟环境已重建（--system-site-packages）。"
    fi
else
    python3 -m venv --system-site-packages "$VENV"
    echo "虚拟环境已新建（--system-site-packages）。"
fi
"$VENV/bin/python" -m pip install -q --upgrade pip -i "$PIP_INDEX" \
    || "$VENV/bin/python" -m pip install -q --upgrade pip -i "$PIP_INDEX_FALLBACK"
ok "虚拟环境就绪：$("$VENV/bin/python" --version 2>&1)"

step "2. 检测预装 torch（能用就不重装）"
if command -v nvidia-smi >/dev/null 2>&1; then
    nvidia-smi --query-gpu=name,memory.total --format=csv,noheader || true
    ok "nvidia-smi 可用"
else
    echo "警告：nvidia-smi 不可用（CPU 环境？）。继续装依赖，但 vLLM 推理需要 GPU。"
fi
TORCH_VER="$("$VENV/bin/python" -c "import torch; print(torch.__version__)" 2>/dev/null || echo "")"
if [ -n "$TORCH_VER" ] && "$VENV/bin/python" -c "import torch; assert torch.cuda.is_available()" 2>/dev/null; then
    ok "复用镜像预装 torch $TORCH_VER，CUDA 可用，不重装"
    INSTALL_TORCH=0
elif [ -n "$TORCH_VER" ]; then
    echo "警告：torch $TORCH_VER 已装但 CUDA 不可用。先继续，vLLM 自检会再确认。"
    INSTALL_TORCH=0
else
    echo "venv 里找不到 torch，尝试从国内镜像安装（正常情况下镜像已预装，不会走到这步）。"
    INSTALL_TORCH=1
fi

step "3. 安装依赖（国内镜像，vLLM 钉 $VLLM_VERSION）"
PIP="$VENV/bin/pip"
if [ "$INSTALL_TORCH" = "1" ]; then
    $PIP install -q "torch==2.13.0" torchvision --index-url https://mirrors.aliyun.com/pypi/simple/ \
        || $PIP install -q "torch==2.13.0" torchvision -i "$PIP_INDEX" \
        || echo "警告：torch 安装失败，请手动检查。"
fi
# 核心依赖：vllm 推理（钉 0.32.0，与 torch 2.13 兼容）、transformers、
# gradio 前端（钉 6.32.0：2026-11-14 实测该版不接受 lang 参数，
# app.py 已去掉 lang；不钉版则重装可能装到行为不同的版本）、
# openpyxl 导出、paddleocr 降级识别、pypinyin 姓名拼音匹配、
# matplotlib 画图、opencv 透视纠正、modelscope 下模型、qwen-vl-utils 视觉工具
DEPS="vllm==$VLLM_VERSION transformers gradio==6.32.0 openpyxl paddleocr pypinyin matplotlib pillow opencv-python-headless modelscope qwen-vl-utils accelerate"
$PIP install -q $DEPS -i "$PIP_INDEX" \
    || $PIP install -q $DEPS -i "$PIP_INDEX_FALLBACK"
ok "依赖安装完成"
# 装完再确认一次：pip 有没有偷偷把 torch 换掉
TORCH_VER_AFTER="$("$VENV/bin/python" -c "import torch; print(torch.__version__)" 2>/dev/null || echo "")"
if [ -n "$TORCH_VER_AFTER" ]; then
    echo "安装后 torch 版本：$TORCH_VER_AFTER"
fi

step "4. 下载模型 Qwen2.5-VL-7B-Instruct（魔塔 CDN，不走 HuggingFace）"
if ls "$MODEL_DIR"/model-*.safetensors >/dev/null 2>&1; then
    echo "模型文件已存在，跳过下载：$MODEL_DIR"
else
    "$VENV/bin/python" -c "
from modelscope import snapshot_download
snapshot_download('Qwen/Qwen2.5-VL-7B-Instruct', local_dir='$MODEL_DIR')
print('模型下载完成')
"
fi
if ls "$MODEL_DIR"/model-*.safetensors >/dev/null 2>&1; then
    ok "模型就绪：$MODEL_DIR（$(du -sh "$MODEL_DIR" | cut -f1)）"
else
    bad "模型目录里没有权重文件：$MODEL_DIR"
fi

step "5. 自检"
check_import() {
    if "$VENV/bin/python" -c "import $1" 2>/dev/null; then
        ok "import $1"
    else
        bad "import $1"
    fi
}
check_import torch
check_import vllm
check_import transformers
check_import gradio
check_import openpyxl
check_import paddleocr
check_import pypinyin
check_import matplotlib
check_import PIL
check_import cv2
check_import modelscope
TORCH_VER_FINAL="$("$VENV/bin/python" -c "import torch; print(torch.__version__)" 2>/dev/null || echo "未知")"
case "$TORCH_VER_FINAL" in
    2.13*) ok "torch 版本 $TORCH_VER_FINAL（与镜像预装一致）" ;;
    *) bad "torch 版本 $TORCH_VER_FINAL（期望 2.13.x，vLLM 0.32.0 只兼容 torch 2.13）" ;;
esac
VLLM_VER="$("$VENV/bin/python" -c "import vllm; print(vllm.__version__)" 2>/dev/null || echo "未知")"
if [ "$VLLM_VER" = "$VLLM_VERSION" ]; then
    ok "vllm 版本 $VLLM_VER"
else
    bad "vllm 版本 $VLLM_VER（期望 $VLLM_VERSION）"
fi
if "$VENV/bin/python" -c "import torch; assert torch.cuda.is_available()" 2>/dev/null; then
    ok "torch.cuda.is_available()"
else
    bad "torch.cuda.is_available()（无 GPU 或驱动问题）"
fi
cd "$SCRIPT_DIR"
for f in app.py ocr.py grader.py roster.py export_excel.py analysis.py db.py; do
    if "$VENV/bin/python" -m py_compile "$f" 2>/dev/null; then
        ok "py_compile $f"
    else
        bad "py_compile $f"
    fi
done
if command -v nvidia-smi >/dev/null 2>&1; then
    nvidia-smi --query-gpu=name,memory.total,memory.free --format=csv,noheader || true
fi

echo ""
echo "===== 自检结果：通过 $pass_count 项，失败 $fail_count 项 ====="
if [ "$fail_count" -gt 0 ]; then
    echo "有失败项，请看上面的 [失败] 行处理。模型缺失或 GPU 不可用时，run.sh 会拒绝启动。"
    exit 1
fi
echo "全部通过。下一步跑：bash run.sh"
