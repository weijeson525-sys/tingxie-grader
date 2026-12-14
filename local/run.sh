#!/bin/bash
# 启动本地批改产品：./run.sh  ->  http://127.0.0.1:7860
# 说明：本机（舰队虚拟机）的 no_proxy 环境变量含带方括号的 IPv6 项（如 [::1]），
# httpx 在 gradio import 时会解析它并报 InvalidURL；此处先清掉代理相关变量。
# 普通笔记本上一般没有这些变量，清掉也无影响。
cd "$(dirname "$0")" || exit 1
unset no_proxy NO_PROXY http_proxy https_proxy HTTP_PROXY HTTPS_PROXY all_proxy ALL_PROXY
exec ./venv/bin/python -m app.app
