"""创空间底座探针：在创空间终端里跑，部署前确认环境。

用法（创空间建好后、正式部署前，在创空间终端执行）：

    python probe.py

输出：Python 版本、torch 版本与 CUDA 可用性、GPU 型号与显存、
Gradio 版本、/mnt/workspace 可写性与剩余空间。
根据 torch 版本决定 requirements.txt 里的 vllm 钉版
（见 ADAPTATION-PLAN.md 第 3 节）：vllm 0.32.0 对应 torch 2.13.x，
torch 不是 2.13.x 时按探针结果调整 vllm 版本后再部署。
本脚本只读检查，不装包、不下载模型、不改任何文件（除 /mnt/workspace
下的一个临时可写性探针文件，写完立即删除）。
"""

import os
import shutil
import sys
import tempfile


def main():
    print("python:", sys.version.split()[0])
    print("executable:", sys.executable)
    try:
        import torch

        print("torch:", torch.__version__)
        print("torch cuda available:", torch.cuda.is_available())
        if torch.cuda.is_available():
            print("cuda device count:", torch.cuda.device_count())
            for i in range(torch.cuda.device_count()):
                props = torch.cuda.get_device_properties(i)
                print("gpu %d: %s, %.1f GB" % (
                    i, props.name, props.total_memory / 1024 ** 3))
    except ImportError as e:
        print("torch: NOT INSTALLED (%s)" % e)
    try:
        import gradio

        print("gradio:", gradio.__version__)
    except ImportError as e:
        print("gradio: NOT INSTALLED (%s)" % e)
    try:
        import vllm

        print("vllm:", vllm.__version__)
    except ImportError:
        print("vllm: NOT INSTALLED (expected before requirements install)")
    ws = "/mnt/workspace"
    print("workspace exists:", os.path.isdir(ws))
    if os.path.isdir(ws):
        total, used, free = shutil.disk_usage(ws)
        print("workspace disk: total %.1f GB, free %.1f GB" % (
            total / 1024 ** 3, free / 1024 ** 3))
        # 唯一临时文件：固定名会覆盖/删除同名已有文件
        probe_path = None
        try:
            fd, probe_path = tempfile.mkstemp(
                dir=ws, prefix=".write_probe_")
            with os.fdopen(fd, "w") as f:
                f.write("ok")
            print("workspace writable: yes")
        except Exception as e:
            print("workspace writable: NO (%s)" % e)
        finally:
            if probe_path and os.path.exists(probe_path):
                os.remove(probe_path)


if __name__ == "__main__":
    main()
