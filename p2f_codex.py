"""P2F for Codex. stdio by default, optional local panel and one-shot CLI."""
from __future__ import annotations

import argparse
import contextlib
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", default="stdio")
    parser.add_argument("--skill")
    parser.add_argument("--args", help="JSON object, or - to read from stdin")
    opts = parser.parse_args()
    os.chdir(ROOT)
    os.environ["P2F_CODEX"] = "1"
    sys.path.insert(0, str(ROOT / ".purchase_lib"))
    if opts.command == "panel":
        import webbrowser
        from p2f_win_launcher import is_p2f_alive
        port = int(os.environ.get("PORT", "8765"))
        if is_p2f_alive(port):
            webbrowser.open(f"http://127.0.0.1:{port}")
            return 0
        import p2f_run_with_plugins as app
        return app.web_ui.main()

    with contextlib.redirect_stdout(sys.stderr):
        import p2f_run_with_plugins  # register desktop experts and panel
        import mcp_server
        from p2f_workbench import Workbench
        server = Workbench()
    if opts.command == "stdio":
        mcp_server.serve_stdio(server)
        return 0
    if opts.command == "tools":
        print("\n".join(sorted(server.specs)))
        return 0
    name = "p2f_status" if opts.command == "status" else opts.command
    args = json.loads(sys.stdin.read() if opts.args == "-" else opts.args or "{}")
    if opts.skill:
        args["skill"] = opts.skill
    res = server.handle_request(dict(id=1, method="tools/call", params=dict(name=name, arguments=args)))
    if "error" in res:
        parser.error(res["error"]["message"])
    print(res["result"]["content"][0]["text"])
    return int(res["result"]["isError"])


if __name__ == "__main__":
    raise SystemExit(main())
