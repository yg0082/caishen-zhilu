#!/usr/bin/env python3
"""ssbox 新 app.py (调度器加载器) —— 部署到 /home/container/app.py。

只干一件事: 从 Drive 下 scheduler_app_ssbox.py 并执行。
调度器本身是常驻进程 (永不退出), 重训节奏、重启安全、交付都在它里面。

部署: 把这个文件传到面板 Files, 覆盖 /home/container/app.py,
再 Start 服务器。不要在当前训练跑着的时候覆盖 (等它跑完)。

注意: 这个文件取代旧 loader (旧 loader 每次启动就训一次, 服务器一重启
就重训, 是 bug)。新 loader 启动的是调度器, 调度器按 train_state.json
判断满 10 天才训, 重启不训。
不含任何密钥 / UUID / 订阅链接。
"""
import subprocess
import sys
import time
import urllib.request

SCHEDULER_DRIVE_ID = "1P0Bappdn5OdhXLf6M1tzCEcGDMvN0Br_"
SCHEDULER_NAME = "scheduler_app_ssbox.py"


def _is_python(data):
    head = data[:200].lstrip().lower()
    return not head.startswith((b"<!doctype html", b"<html"))


def main():
    url = "https://drive.google.com/uc?export=download&id=" + SCHEDULER_DRIVE_ID
    print("[app] downloading scheduler ...", flush=True)
    data = None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=120) as r:
            data = r.read()
    except Exception as e:
        print(f"[app] download failed: {e}", flush=True)
    if data and _is_python(data):
        with open(SCHEDULER_NAME, "wb") as f:
            f.write(data)
        print(f"[app] scheduler downloaded {len(data)} bytes", flush=True)
    elif data:
        print("[app] download returned HTML (not shared?); trying local copy", flush=True)
        data = None
    if not data:
        try:
            with open(SCHEDULER_NAME, "rb") as f:
                data = f.read()
            if not _is_python(data):
                raise RuntimeError("local scheduler copy is not Python")
            print(f"[app] using local scheduler copy ({len(data)} bytes)", flush=True)
        except Exception as e:
            print(f"[app] FATAL: no scheduler available ({e}); "
                  "sleeping 60s before exit so the panel does not hot-loop restarts",
                  flush=True)
            time.sleep(60)
            return 1
    print("[app] starting scheduler (long-running, never exits on purpose) ...", flush=True)
    r = subprocess.run([sys.executable, SCHEDULER_NAME])
    print(f"[app] scheduler exited with code {r.returncode} "
          "(it should never exit; sleeping 60s before exit so the panel "
          "does not hot-loop restarts)", flush=True)
    time.sleep(60)
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
