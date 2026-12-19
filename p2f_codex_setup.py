"""Register this checkout with Codex and provision a separate work folder."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
SCRIPT = ROOT / "p2f_codex.py"


def register():
    cli = shutil.which("codex")
    if not cli:
        raise SystemExit("请先安装 Codex CLI 或桌面版并将 codex 加入 PATH")
    args = [cli, "mcp"]
    servers = json.loads(subprocess.check_output(args + ["list", "--json"]))
    found = next((s for s in servers if s["name"] == "p2f"), None)
    if found:
        transport = found["transport"]
        if (transport.get("args") != ["-u", str(SCRIPT)] or
                transport.get("command") != sys.executable or not found.get("enabled")):
            raise SystemExit("已有另一项或已停用的 p2f 注册，请先核对 codex mcp get p2f")
    else:
        subprocess.run(args + ["add", "p2f", "--env", "PYTHONUTF8=1", "--",
                               sys.executable, "-u", str(SCRIPT)], check=True)
    config = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
    old = config.read_bytes()
    text = old.decode("utf8")
    match = re.search(r"(?m)^\[mcp_servers\.p2f\]\r?\n", text)
    if not match:
        raise SystemExit("未发现本地 p2f 配置节")
    body = text[match.end():].split("\n[", 1)[0]
    extra = "".join(f"{k} = {v}\n" for k, v in (("startup_timeout_sec", 30), ("tool_timeout_sec", 900))
                    if not re.search(rf"(?m)^\s*{k}\s*=", body))
    if extra:
        updated = text[:match.end()] + extra + text[match.end():]
        if sys.version_info >= (3, 11):
            import tomllib
            tomllib.loads(updated)
        with tempfile.NamedTemporaryFile(dir=config.parent, delete=False) as f:
            f.write(updated.encode("utf8"))
        tmp = Path(f.name)
        try:
            if old != config.read_bytes():
                raise SystemExit("配置已变更，请重试")
            tmp.replace(config)
        finally:
            tmp.unlink(missing_ok=True)
    subprocess.run(args + ["get", "p2f", "--json"], check=True, stdout=subprocess.DEVNULL)


def provision(folder):
    folder.mkdir(parents=True, exist_ok=True)
    files = {p.name: p.read_bytes() for p in (ROOT / "codex_workspace").glob("*.md")}
    if os.name == "nt":
        for name, cmd in (("打开采购面板", "panel"), ("P2F 工具", "%*")):
            lines = ["@echo off", "chcp 65001 >nul", "setlocal", "set PYTHONUTF8=1"]
            if cmd == "%*":
                lines += [f'if "%~1"=="" (', f'  "{sys.executable}" "{SCRIPT}" status',
                          "  pause", "  exit /b", ")"]
            lines += [f'"{sys.executable}" "{SCRIPT}" {cmd}', "if errorlevel 1 pause", ""]
            files[name + ".cmd"] = "\r\n".join(lines).encode("utf8")
    for name, blob in files.items():
        path = folder / name
        if path.exists() and path.read_bytes() != blob:
            print("保留已存在的文件", path)
            continue
        path.write_bytes(blob)
    print("P2F", folder)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--folder", type=Path, default=Path.home() / "Documents" / "Codex" / "P2F")
    dest = parser.parse_args().folder
    subprocess.run([sys.executable, str(SCRIPT), "status"], check=True)
    register()
    provision(dest)
