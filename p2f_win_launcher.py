#!/usr/bin/env python3
"""
PoE2 Foundry Windows 抗更新永久启动器：
- 不修改官方 web_ui.py，以后 P2F 任意在线更新都不会覆盖失效
- 以 python.exe + CREATE_NO_WINDOW + 有效 stdout/stderr 启动 web_ui.py，
  彻底规避 pythonw.exe 下 sys.stderr is None 导致 http.server 崩溃的 bug，且保持 0 黑框
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.request
import webbrowser
from pathlib import Path

if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

ROOT = Path(__file__).resolve().parent
WEB_UI = ROOT / "p2f_start.py"
LOG_FILE = ROOT / "p2f_server.log"


def is_p2f_alive(port: int = 8765) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config", timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return isinstance(data, dict) and "version" in data
    except Exception:
        return False


def main() -> int:
    port = int(os.environ.get("PORT", "8765"))
    url = f"http://127.0.0.1:{port}"
    if is_p2f_alive(port):
        webbrowser.open(url)
        return 0

    # 强制使用同目录的 python.exe（而非 pythonw.exe），配合 CREATE_NO_WINDOW 做到 0 黑框且 stdout/stderr 永远有效
    py_exe = Path(sys.executable).with_name("python.exe")
    if not py_exe.exists():
        py_exe = Path(sys.executable)

    CREATE_NO_WINDOW = 0x08000000
    DETACHED_PROCESS = 0x00000008
    flags = CREATE_NO_WINDOW | DETACHED_PROCESS

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    log_f = open(LOG_FILE, "a", encoding="utf-8", errors="replace")
    subprocess.Popen(
        [str(py_exe), "-u", str(WEB_UI), "--install"],
        cwd=str(ROOT),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=log_f,
        stderr=log_f,
        creationflags=flags,
        close_fds=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
