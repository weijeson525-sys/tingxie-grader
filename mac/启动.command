#!/bin/bash
# 听写批改（本地版）启动：双击运行，服务真正起来后浏览器自动打开 http://127.0.0.1:7860
# 停止服务：在这个终端窗口按 Ctrl-C。
cd "$(dirname "$0")" || { echo "无法进入程序目录"; exit 1; }
# 清掉代理变量：带方括号的 IPv6 项会让 gradio 依赖的 httpx 报 InvalidURL
unset no_proxy NO_PROXY http_proxy https_proxy HTTP_PROXY HTTPS_PROXY all_proxy ALL_PROXY
if [ ! -x "venv/bin/python" ]; then
  echo "还没安装：先双击 install.command 完成安装，再双击这个文件启动。"
  exit 1
fi

# 服务已经在跑就不用再起一个（之前双击过、终端还开着时常见）
if curl -s -o /dev/null --max-time 2 "http://127.0.0.1:7860/"; then
  echo "服务已经在运行，直接打开浏览器..."
  open "http://127.0.0.1:7860"
  exit 0
fi

# 预检：gradio 能不能 import（装依赖时出问题会在这里现形）
if ! ./venv/bin/python -c "import gradio; print('Gradio', gradio.__version__)" 2>server-error.log; then
  echo "启动失败：Gradio 导入出错（依赖可能没装全）。错误如下："
  cat server-error.log
  echo "可以重双击 install.command 补装依赖；还不行就把上面这段发给二号。"
  exit 1
fi

echo "正在启动听写批改（本地版），首次启动要等十几秒，请稍等..."
echo "（要停止服务：在这个窗口按 Ctrl-C。服务日志在 server.log 里。）"
./venv/bin/python -m app.app >server.log 2>&1 &
PID=$!
# 等服务真正起来再开浏览器（最多等 120 秒）；旧版是固定 5 秒就开浏览器，
# 服务还没起来，Safari 不会自动重试，就会看到“无法连接服务器”。
for i in $(seq 1 120); do
  if ! kill -0 $PID 2>/dev/null; then
    echo "启动失败：服务进程退出了。最后 30 行日志："
    tail -30 server.log
    echo "把上面这段发给二号。"
    exit 1
  fi
  if curl -s -o /dev/null --max-time 2 "http://127.0.0.1:7860/"; then
    echo "服务已起来，正在打开浏览器：http://127.0.0.1:7860"
    open "http://127.0.0.1:7860"
    wait $PID
    exit 0
  fi
  sleep 1
done
echo "等了 120 秒服务还没起来。最后 30 行日志："
tail -30 server.log
kill $PID 2>/dev/null
echo "把上面这段发给二号。"
exit 1
