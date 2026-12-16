#!/bin/bash
# 启动脚本：一键起 vLLM 服务（后台）+ Gradio 应用（前台）。
# 用法：在代码目录里跑：bash run.sh [--share]
#   --share  开 Gradio share 临时公网链接（备选；默认不开）
# 启动前检查：venv 存在、模型目录存在、GPU 可用。
# 退出时（Ctrl+C）自动停掉后台的 vLLM 服务。
# 手机接入（首选 DSW 端口代理）：在 DSW 实例内检测到 JUPYTER_NAME 时，
# 自动设 GRADIO_ROOT_PATH=/${JUPYTER_NAME}/proxy/7860/，老师手机打开
# JupyterLab 地址 + 该路径即可用（可收藏）。详见 README“老师手机打开方式”。
# 环境变量（可选）：
#   MODEL_PATH  模型目录，默认 /mnt/workspace/models/Qwen2.5-VL-7B-Instruct
#   GRADIO_PORT Gradio 端口，默认 7860
#   GRADIO_SHARE 设为 1 时生成 gradio.live 临时分享链接（国内访问不稳，慎用）
#   GRADIO_USER / GRADIO_PASS  都设了才开启登录鉴权（默认不鉴权）

set -u

# 参数解析：--share 开 Gradio share 临时公网链接（默认不开）
SHARE=0
for arg in "$@"; do
    case "$arg" in
        --share) SHARE=1 ;;
        *) echo "未知参数：$arg（可用参数：--share）"; exit 1 ;;
    esac
done
if [ "$SHARE" = "1" ]; then
    export GRADIO_SHARE=1
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
WORKSPACE="/mnt/workspace"
VENV="$WORKSPACE/venv"
MODEL_PATH="${MODEL_PATH:-$WORKSPACE/models/Qwen2.5-VL-7B-Instruct}"
MODEL_NAME="${MODEL_NAME:-Qwen2.5-VL-7B-Instruct}"
VLLM_PORT="${VLLM_PORT:-8000}"
GRADIO_PORT="${GRADIO_PORT:-7860}"
LOG_DIR="$WORKSPACE/logs"
VLLM_LOG="$LOG_DIR/vllm.log"

echo "===== 启动前检查 ====="
if [ ! -x "$VENV/bin/python" ]; then
    echo "错误：虚拟环境不存在：$VENV"
    echo "请先跑：bash setup.sh"
    exit 1
fi
echo "[通过] 虚拟环境：$VENV"
if ! ls "$MODEL_PATH"/model-*.safetensors >/dev/null 2>&1; then
    echo "错误：模型目录里没有权重文件：$MODEL_PATH"
    echo "请先跑：bash setup.sh（会下载模型）"
    exit 1
fi
echo "[通过] 模型目录：$MODEL_PATH（$(du -sh "$MODEL_PATH" | cut -f1)）"
if ! "$VENV/bin/python" -c "import torch; assert torch.cuda.is_available()" 2>/dev/null; then
    echo "错误：GPU 不可用（torch.cuda.is_available() 为假）。"
    echo "请确认启动的是 GPU 实例，不是 CPU 实例。"
    exit 1
fi
echo "[通过] GPU 可用：$(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>/dev/null || echo 未知)"
mkdir -p "$LOG_DIR"

VLLM_PID=""
cleanup() {
    echo ""
    echo "正在停止后台服务……"
    if [ -n "$VLLM_PID" ] && kill -0 "$VLLM_PID" 2>/dev/null; then
        kill "$VLLM_PID"
        wait "$VLLM_PID" 2>/dev/null
        echo "vLLM 服务已停止。"
    fi
}
trap cleanup EXIT INT TERM

echo ""
echo "===== 启动 vLLM 服务（后台，端口 $VLLM_PORT）====="
# 如果端口已被占用（上次没停干净），先复用，不重复起
if curl -s -m 3 "http://127.0.0.1:$VLLM_PORT/v1/models" >/dev/null 2>&1; then
    echo "端口 $VLLM_PORT 上已有 vLLM 服务在跑，直接复用。"
else
    nohup "$VENV/bin/python" -m vllm.entrypoints.openai.api_server \
        --model "$MODEL_PATH" \
        --served-model-name "$MODEL_NAME" \
        --host 127.0.0.1 --port "$VLLM_PORT" \
        --max-model-len 4096 \
        --gpu-memory-utilization 0.90 \
        --limit-mm-per-prompt '{"image": 1}' \
        > "$VLLM_LOG" 2>&1 &
    # 注（2026-11-14 实测）：实例重启后 vLLM 用 4096/0.85 启动失败（KV cache 不足，4096 需 0.22 GiB、可
    # 用仅 0.2 GiB），按 vLLM 报错提示改 3072/0.90 后成功。3072 对批改足够（提示约 1200–1700 token
    # + 输出约 300–500 token）。
    VLLM_PID=$!
    echo "vLLM 进程已起（PID $VLLM_PID），日志：$VLLM_LOG"
    echo "等待模型加载（约 1–2 分钟）……"
    READY=0
    for i in $(seq 1 60); do
        if curl -s -m 3 "http://127.0.0.1:$VLLM_PORT/v1/models" >/dev/null 2>&1; then
            READY=1
            break
        fi
        if ! kill -0 "$VLLM_PID" 2>/dev/null; then
            echo "vLLM 进程退出了，启动失败。日志最后 30 行："
            tail -30 "$VLLM_LOG"
            break
        fi
        sleep 10
    done
    if [ "$READY" = "1" ]; then
        echo "[通过] vLLM 服务已就绪。"
    else
        echo "警告：vLLM 服务未在 10 分钟内就绪，Gradio 将改用进程内加载模式。"
        echo "（进程内模式首次批改时加载模型，同样能用，只是多占一次启动时间。）"
        if [ -n "$VLLM_PID" ] && kill -0 "$VLLM_PID" 2>/dev/null; then
            kill "$VLLM_PID" 2>/dev/null
            VLLM_PID=""
        fi
        export VLLM_BASE_URL=""
    fi
fi
if [ -z "${VLLM_BASE_URL:-}" ] && curl -s -m 3 "http://127.0.0.1:$VLLM_PORT/v1/models" >/dev/null 2>&1; then
    export VLLM_BASE_URL="http://127.0.0.1:$VLLM_PORT/v1"
fi

# DSW 端口代理（手机接入首选）：检测到 JUPYTER_NAME 说明在 DSW 实例内，
# 自动设 GRADIO_ROOT_PATH，Gradio 挂在 JupyterLab 的 /proxy/7860/ 下。
if [ -n "${JUPYTER_NAME:-}" ]; then
    export GRADIO_ROOT_PATH="/${JUPYTER_NAME}/proxy/7860/"
    echo ""
    echo "[端口代理] 检测到 DSW 环境（JUPYTER_NAME=$JUPYTER_NAME），已启用代理模式。"
    echo "[端口代理] GRADIO_ROOT_PATH=$GRADIO_ROOT_PATH"
fi

echo ""
echo "===== 启动 Gradio 应用（端口 $GRADIO_PORT）====="
IP_ADDR="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo "访问地址："
echo "  本机：http://127.0.0.1:$GRADIO_PORT"
if [ -n "$IP_ADDR" ]; then
    echo "  内网：http://$IP_ADDR:$GRADIO_PORT"
fi
if [ -n "${JUPYTER_NAME:-}" ]; then
    echo "  手机（DSW 端口代理，首选）：在魔塔 → 我的 Notebook → 打开 JupyterLab，"
    echo "    把地址栏改成：<JupyterLab 地址>/${JUPYTER_NAME}/proxy/7860/"
    echo "    （链接可收藏，下次直接点开就是应用）"
fi
if [ "$SHARE" = "1" ]; then
    echo "  已开 --share：Gradio 启动后会打印一条 gradio.live 临时链接（国内访问不稳，备选）。"
else
    echo "  备选：如果端口代理打不开，可用 bash run.sh --share 再启动（临时链接）。"
fi
echo "按 Ctrl+C 停止（会自动停掉后台的 vLLM 服务）。"
echo "用完请在魔塔页面手动关闭实例，否则空闲 1 小时才自动关，白烧 GPU 额度。"
echo ""
cd "$SCRIPT_DIR"
export GRADIO_PORT
# 允许 Gradio 在成绩卡里显示 /mnt/workspace/data 下的裁剪图
export GRADIO_ALLOWED_PATHS="$WORKSPACE/data"
# 不用 exec：exec 会替换 bash，EXIT/INT/TERM trap 不再执行，
# 后台 vLLM 无人清理。bash 等待子进程，退出后 trap 停 vLLM。
"$VENV/bin/python" -u app.py
