#!/bin/bash
# 听写批改（本地版）Mac 一键安装：双击运行。
# 两段：① 建 venv＋装应用依赖；② 最好努力装经典 OCR 依赖（PP-OCRv6）＋预热模型。
# 全程下载约 0.8GB（应用依赖约 175MB、经典 OCR 约 500MB＋v6 模型约 133MB）。
# （v4 起不再下 VL 模型：新界面没有 VL 引擎入口，下了也用不上。）
set -u
cd "$(dirname "$0")" || { echo "无法进入安装目录"; exit 1; }
ROOT="$PWD"

echo "===== 听写批改（本地版）Mac 安装 ====="
echo "安装目录：$ROOT"
echo ""

# ---------- 第一段：Python 检查＋venv＋应用依赖 ----------
echo "--- 第一段：检查 Python，建虚拟环境，装应用依赖 ---"
if ! command -v python3 >/dev/null 2>&1; then
  echo "未找到 python3。请先安装 Python 3.10 或更新版本："
  echo "  打开 https://www.python.org/downloads/macos/ 下载安装（选 3.12 即可），"
  echo "  装完后重新双击 install.command。"
  exit 1
fi
read PYMAJOR PYMINOR <<PYEOF
$(python3 -c "import sys; print(sys.version_info[0], sys.version_info[1])")
PYEOF
echo "Python 版本：$(python3 --version)"
if [ "$PYMAJOR" -lt 3 ] || { [ "$PYMAJOR" -eq 3 ] && [ "$PYMINOR" -lt 10 ]; }; then
  echo "Python 版本太低（需要 3.10+）。请安装新版 Python："
  echo "  打开 https://www.python.org/downloads/macos/ 下载安装（选 3.12 即可），"
  echo "  装完后重新双击 install.command。"
  exit 1
fi

if [ ! -x "venv/bin/python" ]; then
  echo "创建虚拟环境 venv/ ..."
  python3 -m venv venv || { echo "建 venv 失败，停下。请把上面的报错发给二号。"; exit 1; }
else
  echo "虚拟环境已存在，跳过创建。"
fi

# ---- pip 安装辅助：macOS 上 python.org 版 Python 常缺 CA 证书，
# pip 会报 SSL CERTIFICATE_VERIFY_FAILED。按顺序自动换路，直到装上为止。
# （--trusted-host 只在证书校验实在过不了时用，装的是公开镜像上的包。）
PIP="./venv/bin/python -m pip"
pip_install() {
  # 用法：pip_install <pip 参数...>
  if $PIP install -i https://pypi.tuna.tsinghua.edu.cn/simple "$@"; then return 0; fi
  echo "（清华镜像直连失败，换系统证书再试）"
  if [ -f /etc/ssl/cert.pem ] && $PIP install --cert /etc/ssl/cert.pem -i https://pypi.tuna.tsinghua.edu.cn/simple "$@"; then return 0; fi
  echo "（系统证书也不行，改走免校验再试）"
  if $PIP install --trusted-host pypi.tuna.tsinghua.edu.cn --trusted-host files.pythonhosted.org -i https://pypi.tuna.tsinghua.edu.cn/simple "$@"; then return 0; fi
  echo "（清华镜像免校验也失败，改试官方源）"
  if $PIP install --trusted-host pypi.org --trusted-host files.pythonhosted.org --trusted-host pypi.python.org -i https://pypi.org/simple "$@"; then return 0; fi
  return 1
}

# 有些 Mac 没跑过 Python 自带的装证书脚本，先顺手补一次（没有就跳过，失败也不停）
for CERT_CMD in "/Applications/Python 3.12/Install Certificates.command" "/Applications/Python 3.11/Install Certificates.command" "/Applications/Python 3.13/Install Certificates.command"; do
  if [ -f "$CERT_CMD" ]; then
    echo "发现 Python 自带的装证书脚本，顺手跑一次（修证书问题）..."
    sh "$CERT_CMD" >/dev/null 2>&1 || true
    break
  fi
done

echo "安装应用依赖（Gradio 等，清华镜像，约 160MB）..."
$PIP install --quiet --upgrade pip || true
pip_install -r requirements.txt || {
  echo "应用依赖安装失败，停下。请把上面的报错发给二号。"
  exit 1
}
echo "第一段完成：应用依赖已装好。"
echo ""

# ---------- 第二段：经典 OCR 依赖（最好努力） ----------
echo "--- 第二段：装经典 OCR 依赖（paddleocr，约 500MB；失败不中断） ---"
if pip_install -r requirements-classic.txt; then
  echo "第二段完成：经典 OCR 依赖已装好。"
  # 预热：跑一张演示卷，把 PP-OCRv6 模型（约 133MB）提前下好，
  # 免得首次批改时现下载等两分钟。失败也不中断（首次批改时会自动下载）。
  if [ -f "demo/A-rot.jpg" ] && [ -f "tools/warmup_classic.py" ]; then
    echo "预热经典 OCR（下载 PP-OCRv6 模型，约 133MB）..."
    if PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True ./venv/bin/python tools/warmup_classic.py demo/A-rot.jpg; then
      echo "预热完成。"
    else
      echo "（预热失败，不影响使用，首次批改时会自动下载模型。）"
    fi
  fi
else
  echo "第二段未完成：经典 OCR 依赖安装失败（界面能打开、能建小测，但批改需要它）。"
  echo "  可稍后在终端里手动重试："
  echo "  ./venv/bin/python -m pip install --trusted-host pypi.tuna.tsinghua.edu.cn --trusted-host files.pythonhosted.org -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements-classic.txt"
fi
echo ""

echo "===== 安装结束 ====="
echo "启动方式：双击 启动.command，然后浏览器打开 http://127.0.0.1:7860"
echo "首次使用：打开「1 建测验」，按 demo/实测卷答案.txt 建小测；再到「2 扫描批改」"
echo "点“加载模型”，上传 demo/A-rot.jpg（或 B/C-rot.jpg）点“开始批改”。"
echo "（预期分数 A 12/15、B 6/15、C 10/15。详情见 README-Mac.md。）"
echo "（本窗口可关闭）"
