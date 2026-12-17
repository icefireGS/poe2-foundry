"""Install the single procurement dependency locally, then run the plugin entry point."""
import argparse
import os
import importlib.metadata
import json
import importlib
import subprocess
import sys
import threading
import urllib.request

from p2f_paths import ROOT, POB2_DIR, P2V_ROOT

LIB = ROOT / ".purchase_lib"
REQ = ROOT / "requirements-purchase.txt"


def ready():
    try:
        return ("PuLP==" + importlib.metadata.version("pulp")) == REQ.read_text(encoding="utf8").strip()
    except importlib.metadata.PackageNotFoundError:
        return False


def check():
    import p2f_run_with_plugins as app
    from p2f_purchase_solver import lp

    model = lp.LpProblem("startup", lp.LpMinimize)
    x = lp.LpVariable("selected", cat="Binary")
    model += x
    model += x >= 1
    if model.solve(lp.PULP_CBC_CMD(msg=False, timeLimit=5)) != lp.LpStatusOptimal or x.value() != 1:
        raise RuntimeError("CBC 求解器未通过计算检查")
    ui = app.web_ui
    server, port = ui.create_http_server(0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for path in ["/", "/p2f_bd.js", "/p2f_bd.css", "/api/purchase"]:
            with op.open(f"http://127.0.0.1:{port}{path}", timeout=10) as res:
                body = res.read()
                if not body or (path == "/api/purchase" and "cost" not in json.loads(body)["goals"]):
                    raise RuntimeError(f"页面或接口不可用 {path}")
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    print(f"通过 · Web、BD 静态资源、采购接口、CBC · {len(ui.DB.mods)} 条词缀 · {len(ui.DB.skills)} 个技能")
    pob = sys.platform == "win32" and sys.maxsize > 2**32 and all(
        (POB2_DIR / f).is_file() for f in ("lua51.dll", "HeadlessWrapper.lua", "Data/Gems.lua")
    )
    print("PoB2 ·", "检测到运行文件，尚未进行角色实算" if pob else "缺少 Windows x64 环境或运行文件，无法实算")
    print("P2V ·", "检测到源码" if (P2V_ROOT/"trade_engine.py").is_file() else "未接入，自用库存等联动不可用")
    print("市集 ·", "检测到 Cookie，未联网验证" if (app.p2f_shopping_list._load_vault_config().get("poe_cn") or {}).get("cookie") else "未配置，不可实时比价")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="本地自检后退出")
    parser.add_argument("--install", action="store_true", help="缺少依赖时安装到 .purchase_lib")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if sys.version_info < (3, 10):
        parser.error("插件版需要 Python 3.10 或更高版本")
    if not args.check and not os.environ.pop("P2F_UPDATED_ONCE", ""):
        from updater import update_on_start
        changed, message = update_on_start()
        print("[P2F]", message, flush=True)
        if changed:
            # Reload the updated launcher and its requirements without a second fetch.
            return subprocess.call([sys.executable, str(ROOT / "p2f_start.py"), *sys.argv[1:]],
                                   cwd=ROOT, env={**os.environ, "P2F_UPDATED_ONCE": "1"})
    sys.path.insert(0, str(LIB))
    if not ready() and args.install:
        subprocess.run([sys.executable, "-m", "pip", "install", "--only-binary=:all:", "--upgrade",
                        "--target", str(LIB), "-r", str(REQ)], check=True)
        importlib.invalidate_caches()
    if not ready():
        parser.error("请执行 python p2f_start.py --install 或用 pip 安装 requirements-purchase.txt")
    if args.check:
        check()
        return 0
    args = [sys.executable, "-u", str(ROOT / "p2f_run_with_plugins.py")] + (["--no-browser"] if args.no_browser else [])
    return subprocess.call(args, cwd=ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
