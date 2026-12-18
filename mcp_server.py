#!/usr/bin/env python3
"""
P2F (PoE2 Foundry) 本地 MCP Server（零第三方依赖，Python 3.9+ 标准库）。

将 P2F 全部确定性 PoE2 离线库工具（暗金、词缀、底材、瓦尔附魔、工艺、技能、机制词典、
升华、涂油、天赋树 BFS 算点与权重概率）通过标准 MCP stdio (JSON-RPC 2.0) 协议暴露给
Codex CLI、Claude Code、Cursor 等官方客户端，支持在合规前提下直接使用客户端自身额度。

用法:
  python mcp_server.py                 # 以 stdio 模式启动 MCP Server
  python mcp_server.py --print-config  # 打印 Codex CLI / MCP 客户端配置片段
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agent_demo  # noqa: E402

SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)

SERVER_INSTRUCTIONS_ZH = (
    "这是 PoE2 Foundry (P2F) 本地离线《流放之路 2》(Path of Exile 2) 数据库 MCP 服务。"
    "严格只回答 PoE2 机制与数据，绝不混入 PoE1 的机制、词缀、升华或装备。"
    "回答 PoE2 装备、暗金、词缀、底材、技能、天赋路线、做装概率前，请先调用对应 P2F 工具查证。"
)
SERVER_INSTRUCTIONS_EN = (
    "This is PoE2 Foundry (P2F), a local offline Path of Exile 2 (PoE2) database MCP server. "
    "Answer strictly about PoE2 mechanics and data — never mix in Path of Exile 1 (PoE1) mechanics, modifiers, ascendancies, or items. "
    "Always query the corresponding P2F tools before answering questions about PoE2 gear, uniques, modifiers, bases, skills, passive paths, or crafting odds."
)
SERVER_INSTRUCTIONS = SERVER_INSTRUCTIONS_ZH


def _read_version() -> str:
    vf = ROOT / "VERSION"
    if vf.exists():
        return vf.read_text(encoding="utf-8").strip() or "0.2.0"
    return "0.2.0"


def _mcp_tools_list(lang: str = "zh") -> list[dict[str, Any]]:
    """将 agent_demo.get_tools(lang) 转换为标准 MCP tools/list 结构。"""
    tools: list[dict[str, Any]] = []
    for item in agent_demo.get_tools(lang):
        fn = item.get("function") or {}
        name = fn.get("name")
        if not name:
            continue
        params = fn.get("parameters") or {"type": "object", "properties": {}}
        tools.append({
            "name": name,
            "description": fn.get("description") or "",
            "inputSchema": params,
            "annotations": {
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        })
    return tools


class P2FMcpServer:
    """无第三方依赖的 MCP JSON-RPC 2.0 处理器。"""

    def __init__(self, db: agent_demo.ModDatabase | None = None, lang: str | None = None):
        if lang is not None:
            self._lang = agent_demo.normalize_lang(lang)
        elif db is not None:
            self._lang = getattr(db, "lang", "zh")
        else:
            env_lang = os.environ.get("P2F_LANG")
            self._lang = agent_demo.normalize_lang(env_lang or agent_demo.load_runtime_settings().get("lang"))
        self._db = db
        self._tools = _mcp_tools_list(self._lang)
        self._tool_names = {t["name"] for t in self._tools}
        self._version = _read_version()
        self._instructions = SERVER_INSTRUCTIONS_EN if self._lang == "en" else SERVER_INSTRUCTIONS_ZH

    def get_db(self) -> agent_demo.ModDatabase:
        if self._db is None:
            # 确保加载期间的任何 print 不会污染 stdout 的 JSON-RPC 流
            with contextlib.redirect_stdout(sys.stderr):
                self._db = agent_demo.ModDatabase(lang=self._lang)
        return self._db

    def handle_request(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(msg, dict):
            return self._error(None, -32600, "Invalid Request")

        req_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}

        # JSON-RPC 通知（无 id）不返回响应
        if req_id is None:
            return None

        if not isinstance(method, str):
            return self._error(req_id, -32600, "Invalid Request: missing method")

        if method == "initialize":
            client_ver = params.get("protocolVersion")
            proto = client_ver if client_ver in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[-1]
            return self._result(req_id, {
                "protocolVersion": proto,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                },
                "serverInfo": {
                    "name": "poe2-foundry",
                    "version": self._version,
                },
                "instructions": self._instructions,
            })

        if method == "ping":
            return self._result(req_id, {})

        if method == "tools/list":
            return self._result(req_id, {"tools": self._tools})

        if method == "tools/call":
            return self._handle_tool_call(req_id, params)

        if method == "resources/list":
            return self._result(req_id, {
                "resources": [
                    {
                        "uri": "p2f://custom-logic",
                        "name": "P2F 自定义 PoE2 构筑逻辑与避坑规则",
                        "description": "output/custom_logic.md 中的个人/默认 PoE2 构筑规则",
                        "mimeType": "text/markdown",
                    },
                    {
                        "uri": "p2f://stats",
                        "name": "P2F 离线数据库统计摘要",
                        "description": "当前已加载的词缀、暗金、技能、底材、天赋等条目数量",
                        "mimeType": "application/json",
                    },
                ]
            })

        if method == "resources/read":
            return self._handle_resource_read(req_id, params)

        return self._error(req_id, -32601, f"Method not found: {method}")

    def _handle_tool_call(self, req_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        args = params.get("arguments") or {}
        if not isinstance(name, str) or name not in self._tool_names:
            return self._result(req_id, {
                "content": [{"type": "text", "text": json.dumps({"error": f"未知工具: {name}"}, ensure_ascii=False)}],
                "isError": True,
            })
        if not isinstance(args, dict):
            return self._result(req_id, {
                "content": [{"type": "text", "text": json.dumps({"error": "arguments 必须是 JSON 对象"}, ensure_ascii=False)}],
                "isError": True,
            })
        try:
            db = self.get_db()
            with contextlib.redirect_stdout(sys.stderr):
                text = agent_demo.dispatch_tool(db, name, args)
            return self._result(req_id, {
                "content": [{"type": "text", "text": text}],
                "isError": False,
            })
        except Exception as exc:  # noqa: BLE001
            return self._result(req_id, {
                "content": [{"type": "text", "text": json.dumps({"error": str(exc)}, ensure_ascii=False)}],
                "isError": True,
            })

    def _handle_resource_read(self, req_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        uri = params.get("uri")
        if uri == "p2f://custom-logic":
            p = ROOT / "output" / "custom_logic.md"
            text = p.read_text(encoding="utf-8") if p.exists() else ""
            return self._result(req_id, {
                "contents": [{"uri": uri, "mimeType": "text/markdown", "text": text}]
            })
        if uri == "p2f://stats":
            db = self.get_db()
            stats = {
                "version": self._version,
                "mods": len(db.mods),
                "mod_categories": len(db.categories),
                "uniques": len(db.uniques),
                "skills": len(db.skills),
                "bases": len(db.bases),
                "vaal_enchants": len(db.vaal_enchants),
                "crafting": len(db.crafting),
                "keywords": len(db.keywords),
                "passives": len(db.passive_nodes),
                "ascendancies": len(db.ascendancies),
                "anoints": len(db.anoints),
            }
            return self._result(req_id, {
                "contents": [{"uri": uri, "mimeType": "application/json", "text": json.dumps(stats, ensure_ascii=False, indent=2)}]
            })
        return self._error(req_id, -32002, f"Resource not found: {uri}")

    @staticmethod
    def _result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _read_message(stream) -> tuple[dict[str, Any] | None, bool]:
    """
    同时兼容标准 MCP 换行分隔 JSON (NDJSON) 与 Content-Length 帧头格式。
    返回 (parsed_msg, use_content_length_reply)。
    """
    while True:
        line = stream.readline()
        if not line:
            return None, False
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith("content-length:"):
            length = int(stripped.split(":", 1)[1].strip())
            while True:
                hdr = stream.readline()
                if not hdr or not hdr.strip():
                    break
            body = stream.read(length)
            if not body:
                return None, True
            return json.loads(body), True
        return json.loads(stripped), False


def _write_message(stream, payload: dict[str, Any], use_content_length: bool) -> None:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if use_content_length:
        encoded = raw.encode("utf-8")
        stream.write(f"Content-Length: {len(encoded)}\r\n\r\n")
        stream.write(raw)
    else:
        stream.write(raw + "\n")
    stream.flush()


def serve_stdio(server: P2FMcpServer | None = None) -> None:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    srv = server or P2FMcpServer()
    while True:
        try:
            msg, framed = _read_message(sys.stdin)
        except json.JSONDecodeError as exc:
            _write_message(sys.stdout, P2FMcpServer._error(None, -32700, f"Parse error: {exc}"), False)
            continue
        except (KeyboardInterrupt, EOFError):
            break
        if msg is None:
            break
        resp = srv.handle_request(msg)
        if resp is not None:
            _write_message(sys.stdout, resp, framed)


def print_config() -> None:
    script_path = str(Path(__file__).resolve())
    py_exe = sys.executable or "python"
    print("# === Codex CLI (~/.codex/config.toml) ===")
    print("[mcp_servers.poe2-foundry]")
    print(f'command = {json.dumps(py_exe)}')
    print(f'args = [{json.dumps(script_path)}]')
    print()
    print("# === Claude Code / Cursor / 通用 MCP 客户端 (mcp.json) ===")
    cfg = {
        "mcpServers": {
            "poe2-foundry": {
                "command": py_exe,
                "args": [script_path],
            }
        }
    }
    print(json.dumps(cfg, ensure_ascii=False, indent=2))


def main() -> None:
    args = sys.argv[1:]
    if "--print-config" in args:
        print_config()
        return
    lang = None
    for i, a in enumerate(args):
        if a == "--lang" and i + 1 < len(args):
            lang = args[i + 1]
        elif a.startswith("--lang="):
            lang = a.split("=", 1)[1]
    serve_stdio(P2FMcpServer(lang=lang))


if __name__ == "__main__":
    main()
