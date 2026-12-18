#!/usr/bin/env python3
"""
OpenAI 官方 Sign in with ChatGPT (SIWC) 集成模块（零第三方依赖，Python 3.9+ 标准库）。

参考官方文档：
- https://developers.openai.com/cookbook/articles/sign-in-with-chatgpt
- https://developers.openai.com/siwc/token-sharing-open-source
- https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference

核心流程：
1. 首次登录使用 client_id=dynamic_agent_client + 持久化 ext_agent_host_id + agent_name_hint，
   通过 PKCE + 本地回环回调动态注册并获取签发的 client_id（如 oaiapp_...）。
2. 后续重登与刷新沿用已保存的 client_id，使用 refresh_token 自动续期。
3. 推理调用公开 Responses API（POST https://api.openai.com/v1/responses，stream=true, store=false），
   并将结果转换为与 Chat Completions 兼容的格式供现有 Agent 循环无缝复用。
"""
from __future__ import annotations

import base64
import hashlib
import html as html_mod
import json
import os
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OAUTH_STATE_PATH = ROOT / "output" / "chatgpt_oauth.json"

SIWC_SENTINEL = "__chatgpt_oauth__"
AGENT_NAME_HINT = "PoE2 Foundry"

AUTHORIZE_URL = "https://auth.openai.com/api/accounts/authorize"
TOKEN_URL = "https://auth.openai.com/api/accounts/oauth/token"
REVOKE_URL = "https://auth.openai.com/api/accounts/oauth/revoke"
OIDC_DISCOVERY_URL = "https://auth.openai.com/.well-known/openid-configuration"

OPENAI_API_BASE = "https://api.openai.com/v1"
RESPONSES_URL = f"{OPENAI_API_BASE}/responses"
MODELS_URL = f"{OPENAI_API_BASE}/models"

SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"

_STATE_LOCK = threading.Lock()
_PENDING_LOCK = threading.Lock()
_PENDING_FLOW: dict | None = None


# ---------------------------------------------------------------------------
# 1. 本地凭证与 Host ID 持久化
# ---------------------------------------------------------------------------
def _load_store() -> dict:
    with _STATE_LOCK:
        if OAUTH_STATE_PATH.exists():
            try:
                data = json.loads(OAUTH_STATE_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {}


def _save_store(data: dict) -> None:
    with _STATE_LOCK:
        OAUTH_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        OAUTH_STATE_PATH.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        try:
            os.chmod(OAUTH_STATE_PATH, 0o600)
        except Exception:
            pass


def _ensure_host_id(store: dict) -> str:
    host_id = (store.get("ext_agent_host_id") or "").strip()
    if not host_id:
        host_id = f"urn:uuid:{uuid.uuid4()}"
        store["ext_agent_host_id"] = host_id
        _save_store(store)
    return host_id


def _decode_jwt_claims(token: str) -> dict:
    """仅做本地展示用：base64url 解码 id_token/access_token payload。"""
    if not token or token.count(".") < 2:
        return {}
    try:
        payload_b64 = token.split(".")[1]
        padding = "=" * (-len(payload_b64) % 4)
        raw = base64.urlsafe_b64decode(payload_b64 + padding)
        obj = json.loads(raw.decode("utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _extract_account_info(id_token: str, access_token: str = "") -> dict:
    claims = _decode_jwt_claims(id_token) or _decode_jwt_claims(access_token)
    if not claims:
        return {}
    info = {}
    for k in ("email", "name", "sub"):
        if claims.get(k):
            info[k] = claims[k]
    return info


def get_oauth_status() -> dict:
    store = _load_store()
    with _PENDING_LOCK:
        pending = bool(_PENDING_FLOW and _PENDING_FLOW.get("pending"))
        last_error = (_PENDING_FLOW or {}).get("error", "")
    has_refresh = bool((store.get("refresh_token") or "").strip())
    has_access = bool((store.get("access_token") or "").strip())
    expires_at = float(store.get("expires_at") or 0)
    logged_in = has_refresh or (has_access and expires_at > time.time())
    return {
        "logged_in": logged_in,
        "account": store.get("account") or {},
        "client_id": store.get("client_id") or "",
        "expires_at": expires_at,
        "pending": pending,
        "error": last_error,
    }


def is_logged_in() -> bool:
    return bool(get_oauth_status().get("logged_in"))


# ---------------------------------------------------------------------------
# 2. PKCE + 动态客户端注册 + 本地回环回调
# ---------------------------------------------------------------------------
def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _post_form(url: str, form_data: dict, timeout: float = 20.0) -> dict:
    encoded = urllib.parse.urlencode(form_data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=encoded,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"OAuth 接口错误 HTTP {e.code}: {body}") from e


def _callback_html(ok: bool, title: str, detail: str) -> bytes:
    color = "#78B886" if ok else "#E06C75"
    script = "<script>setTimeout(function(){try{window.close();}catch(e){}},1200);</script>" if ok else ""
    doc = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>{html_mod.escape(title)}</title>
<style>
  body{{background:#121316;color:#ECEEF2;font-family:-apple-system,BlinkMacSystemFont,sans-serif;
       display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;}}
  .card{{background:#1B1D22;border:1px solid #2E323B;border-radius:12px;padding:28px 34px;max-width:440px;text-align:center;}}
  h1{{color:{color};font-size:20px;margin:0 0 10px;}}
  p{{color:#A8AFBC;font-size:14px;line-height:1.6;margin:0;}}
</style></head>
<body><div class="card"><h1>{html_mod.escape(title)}</h1><p>{html_mod.escape(detail)}</p></div>{script}</body></html>"""
    return doc.encode("utf-8")


def _stop_pending_server() -> None:
    with _PENDING_LOCK:
        flow = _PENDING_FLOW
        if flow and flow.get("server"):
            try:
                flow["server"].shutdown()
                flow["server"].server_close()
            except Exception:
                pass
            flow["server"] = None


def start_oauth_flow() -> dict:
    """启动本地回环监听并构造 Sign in with ChatGPT 授权 URL（支持动态注册 client_id）。"""
    _stop_pending_server()

    store = _load_store()
    host_id = _ensure_host_id(store)
    saved_client_id = (store.get("client_id") or "").strip()

    code_verifier, code_challenge = _pkce_pair()
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)

    flow_ctx = {
        "pending": True,
        "error": "",
        "state": state,
        "code_verifier": code_verifier,
        "redirect_uri": "",
        "saved_client_id": saved_client_id,
        "server": None,
    }

    class CallbackHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/auth/callback":
                self.send_error(404)
                return
            qs = urllib.parse.parse_qs(parsed.query)
            err = (qs.get("error") or [""])[0]
            err_desc = (qs.get("error_description") or [""])[0]
            cb_state = (qs.get("state") or [""])[0]
            code = (qs.get("code") or [""])[0]
            issued_client_id = (qs.get("client_id") or [""])[0].strip()

            if err:
                msg = f"{err}: {err_desc}".strip(": ")
                with _PENDING_LOCK:
                    flow_ctx["pending"] = False
                    flow_ctx["error"] = msg
                body = _callback_html(False, "授权失败", msg)
                self.send_response(400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                threading.Thread(target=_stop_pending_server, daemon=True).start()
                return

            if cb_state != flow_ctx["state"] or not code:
                msg = "回调 state 校验失败或缺少 authorization code"
                with _PENDING_LOCK:
                    flow_ctx["pending"] = False
                    flow_ctx["error"] = msg
                body = _callback_html(False, "授权校验失败", msg)
                self.send_response(400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                threading.Thread(target=_stop_pending_server, daemon=True).start()
                return

            effective_client_id = issued_client_id or flow_ctx["saved_client_id"] or "dynamic_agent_client"
            try:
                tok = _post_form(
                    TOKEN_URL,
                    {
                        "grant_type": "authorization_code",
                        "client_id": effective_client_id,
                        "code": code,
                        "code_verifier": flow_ctx["code_verifier"],
                        "redirect_uri": flow_ctx["redirect_uri"],
                        "resource": OPENAI_API_BASE,
                    },
                )
                cur = _load_store()
                if issued_client_id:
                    cur["client_id"] = issued_client_id
                elif effective_client_id != "dynamic_agent_client":
                    cur["client_id"] = effective_client_id
                cur["access_token"] = tok.get("access_token", "")
                if tok.get("refresh_token"):
                    cur["refresh_token"] = tok["refresh_token"]
                if tok.get("id_token"):
                    cur["id_token"] = tok["id_token"]
                expires_in = float(tok.get("expires_in") or 3600)
                cur["expires_at"] = time.time() + expires_in
                cur["account"] = _extract_account_info(
                    cur.get("id_token", ""),
                    cur.get("access_token", ""),
                )
                _save_store(cur)

                with _PENDING_LOCK:
                    flow_ctx["pending"] = False
                    flow_ctx["error"] = ""

                acct_label = (cur.get("account") or {}).get("email") or (cur.get("account") or {}).get("name") or "ChatGPT"
                body = _callback_html(True, "登录成功", f"已连接 {acct_label}，可以关闭此页面并返回 PoE2 Foundry。")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:
                msg = str(exc)
                with _PENDING_LOCK:
                    flow_ctx["pending"] = False
                    flow_ctx["error"] = msg
                body = _callback_html(False, "换取 Token 失败", msg)
                self.send_response(500)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            finally:
                threading.Thread(target=_stop_pending_server, daemon=True).start()

    server = HTTPServer(("127.0.0.1", 0), CallbackHandler)
    port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{port}/auth/callback"
    flow_ctx["redirect_uri"] = redirect_uri
    flow_ctx["server"] = server

    with _PENDING_LOCK:
        global _PENDING_FLOW
        _PENDING_FLOW = flow_ctx

    def _serve():
        try:
            server.serve_forever()
        except Exception:
            pass

    threading.Thread(target=_serve, daemon=True).start()

    # 超时自动关闭回环监听（5 分钟）
    def _timeout_close():
        time.sleep(300)
        with _PENDING_LOCK:
            if _PENDING_FLOW is flow_ctx and flow_ctx.get("pending"):
                flow_ctx["pending"] = False
                flow_ctx["error"] = "登录超时（5 分钟内未完成浏览器授权）"
        _stop_pending_server()

    threading.Thread(target=_timeout_close, daemon=True).start()

    params = {
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": SCOPES,
        "resource": OPENAI_API_BASE,
        "state": state,
        "nonce": nonce,
        "code_challenge_method": "S256",
        "code_challenge": code_challenge,
    }
    if saved_client_id:
        params["client_id"] = saved_client_id
    else:
        params["client_id"] = "dynamic_agent_client"
        params["ext_agent_host_id"] = host_id
        params["agent_name_hint"] = AGENT_NAME_HINT

    auth_url = f"{AUTHORIZE_URL}?{urllib.parse.urlencode(params)}"
    return {"auth_url": auth_url, "redirect_uri": redirect_uri}


# ---------------------------------------------------------------------------
# 3. Token 刷新与登出
# ---------------------------------------------------------------------------
def get_valid_access_token() -> str:
    store = _load_store()
    access_token = (store.get("access_token") or "").strip()
    refresh_token = (store.get("refresh_token") or "").strip()
    expires_at = float(store.get("expires_at") or 0)
    client_id = (store.get("client_id") or "").strip()

    if access_token and expires_at - 60 > time.time():
        return access_token

    if not refresh_token:
        raise RuntimeError("尚未登录 ChatGPT，请先在「设置中心 → 模型与 API」点击 Sign in with ChatGPT")
    if not client_id:
        raise RuntimeError("缺少动态注册的 client_id，请重新点击 Sign in with ChatGPT 登录")

    tok = _post_form(
        TOKEN_URL,
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
            "resource": OPENAI_API_BASE,
        },
    )
    store["access_token"] = tok.get("access_token", "")
    if tok.get("refresh_token"):
        store["refresh_token"] = tok["refresh_token"]
    if tok.get("id_token"):
        store["id_token"] = tok["id_token"]
    store["expires_at"] = time.time() + float(tok.get("expires_in") or 3600)
    store["account"] = _extract_account_info(store.get("id_token", ""), store.get("access_token", ""))
    _save_store(store)
    if not store["access_token"]:
        raise RuntimeError("刷新 ChatGPT OAuth Token 失败，请重新登录")
    return store["access_token"]


def logout() -> None:
    _stop_pending_server()
    store = _load_store()
    client_id = (store.get("client_id") or "").strip()
    for tok_key in ("refresh_token", "access_token"):
        tok = (store.get(tok_key) or "").strip()
        if tok and client_id:
            try:
                _post_form(REVOKE_URL, {"token": tok, "client_id": client_id}, timeout=8.0)
            except Exception:
                pass
    for k in ("access_token", "refresh_token", "id_token", "expires_at", "account"):
        store.pop(k, None)
    _save_store(store)


# ---------------------------------------------------------------------------
# 4. 模型列表与公开 Responses API 适配层
# ---------------------------------------------------------------------------
def list_siwc_models(timeout: float = 20.0) -> list[str]:
    token = get_valid_access_token()
    req = urllib.request.Request(
        MODELS_URL,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"拉取模型列表失败 HTTP {e.code}: {body}") from e

    # 官方 SIWC 文档格式：{models: [{slug, visibility, display_name}]}；兼容标准 {data: [{id}]}
    if isinstance(raw.get("models"), list):
        listed = [
            (m.get("slug") or m.get("id"))
            for m in raw["models"]
            if isinstance(m, dict) and (m.get("visibility") in (None, "list")) and (m.get("slug") or m.get("id"))
        ]
        if listed:
            return listed
        return [
            (m.get("slug") or m.get("id"))
            for m in raw["models"]
            if isinstance(m, dict) and (m.get("slug") or m.get("id"))
        ]
    return sorted({m["id"] for m in (raw.get("data") or []) if isinstance(m, dict) and m.get("id")})


def convert_chat_messages_to_responses_input(messages: list[dict]) -> tuple[str, list[dict]]:
    """将 Chat Completions messages 转换为 Responses API 的 (instructions, input_items)。"""
    instructions_parts: list[str] = []
    input_items: list[dict] = []

    for msg in messages or []:
        role = msg.get("role")
        if role == "system":
            content = msg.get("content")
            if isinstance(content, str) and content.strip():
                instructions_parts.append(content.strip())
            continue
        if role == "user":
            input_items.append({"role": "user", "content": msg.get("content") or ""})
            continue
        if role == "assistant":
            content = msg.get("content")
            if isinstance(content, str) and content:
                input_items.append({"role": "assistant", "content": content})
            for tc in msg.get("tool_calls") or []:
                fn = tc.get("function") or {}
                input_items.append({
                    "type": "function_call",
                    "call_id": tc.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                    "name": fn.get("name") or "",
                    "arguments": fn.get("arguments") or "{}",
                })
            continue
        if role == "tool":
            input_items.append({
                "type": "function_call_output",
                "call_id": msg.get("tool_call_id") or "",
                "output": str(msg.get("content") or ""),
            })

    return "\n\n".join(instructions_parts), input_items


def convert_chat_tools_to_responses_tools(tools: list[dict] | None) -> list[dict]:
    out: list[dict] = []
    for t in tools or []:
        if not isinstance(t, dict):
            continue
        if t.get("type") == "function" and isinstance(t.get("function"), dict):
            fn = t["function"]
            item = {
                "type": "function",
                "name": fn.get("name", ""),
                "description": fn.get("description", ""),
                "parameters": fn.get("parameters") or {"type": "object", "properties": {}},
            }
            if "strict" in fn:
                item["strict"] = fn["strict"]
            out.append(item)
        elif t.get("type") == "function" and t.get("name"):
            out.append(t)
    return out


def parse_responses_sse_lines(lines) -> dict:
    """解析 Responses API SSE 事件流并组装为 Chat Completions 兼容响应 dict。"""
    completed_response: dict | None = None
    text_deltas: list[str] = []
    done_items: list[dict] = []

    event_name = ""
    data_lines: list[str] = []

    def _flush():
        nonlocal completed_response, event_name, data_lines
        if not data_lines:
            event_name = ""
            return
        raw_data = "\n".join(data_lines).strip()
        cur_event = event_name
        event_name = ""
        data_lines = []
        if not raw_data or raw_data == "[DONE]":
            return
        try:
            obj = json.loads(raw_data)
        except Exception:
            return
        ev_type = obj.get("type") or cur_event
        if ev_type in ("response.failed", "error"):
            err = obj.get("error") or (obj.get("response") or {}).get("error") or obj
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise RuntimeError(f"Responses API 错误: {msg}")
        if ev_type == "response.output_text.delta":
            delta = obj.get("delta")
            if isinstance(delta, str):
                text_deltas.append(delta)
        elif ev_type == "response.output_item.done":
            item = obj.get("item")
            if isinstance(item, dict):
                done_items.append(item)
        elif ev_type == "response.completed":
            resp_obj = obj.get("response")
            if isinstance(resp_obj, dict):
                completed_response = resp_obj

    for raw_line in lines:
        line = raw_line.decode("utf-8", errors="replace") if isinstance(raw_line, (bytes, bytearray)) else str(raw_line)
        line = line.rstrip("\r\n")
        if not line:
            _flush()
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    _flush()

    output_items = (completed_response or {}).get("output") if completed_response else None
    if not isinstance(output_items, list):
        output_items = done_items

    text_parts: list[str] = []
    tool_calls: list[dict] = []
    for item in output_items:
        if not isinstance(item, dict):
            continue
        itype = item.get("type")
        if itype == "message":
            for part in item.get("content") or []:
                if isinstance(part, dict) and part.get("type") in ("output_text", "text") and part.get("text"):
                    text_parts.append(part["text"])
        elif itype == "function_call":
            tool_calls.append({
                "id": item.get("call_id") or item.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                "type": "function",
                "function": {
                    "name": item.get("name") or "",
                    "arguments": item.get("arguments") or "{}",
                },
            })

    final_text = "".join(text_parts) if text_parts else "".join(text_deltas)
    msg: dict = {"role": "assistant", "content": final_text}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {"choices": [{"message": msg}]}


def call_responses_api(
    model: str,
    messages: list,
    tools: list | None = None,
    tool_choice: str = "auto",
    max_tokens: int | None = None,
    temperature: float | None = None,
    timeout: float = 120.0,
) -> dict:
    token = get_valid_access_token()
    instructions, input_items = convert_chat_messages_to_responses_input(messages)
    resp_tools = convert_chat_tools_to_responses_tools(tools)

    payload: dict = {
        "model": model,
        "input": input_items,
        "stream": True,
        "store": False,
    }
    if instructions:
        payload["instructions"] = instructions
    if resp_tools:
        payload["tools"] = resp_tools
        if tool_choice:
            payload["tool_choice"] = tool_choice
    if max_tokens and max_tokens > 0:
        payload["max_output_tokens"] = max_tokens
    if temperature is not None:
        payload["temperature"] = temperature

    def _do_request(body_dict: dict) -> dict:
        req = urllib.request.Request(
            RESPONSES_URL,
            data=json.dumps(body_dict, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "Authorization": f"Bearer {token}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return parse_responses_sse_lines(resp)

    try:
        return _do_request(payload)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        # 部分推理模型（如 o3/o4）不支持 temperature，自动去掉后重试一次
        if e.code == 400 and "temperature" in payload and "temperature" in body.lower():
            retry_payload = dict(payload)
            retry_payload.pop("temperature", None)
            try:
                return _do_request(retry_payload)
            except urllib.error.HTTPError as e2:
                body = e2.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"API 请求失败 HTTP {e2.code}: {body}") from e2
        raise RuntimeError(f"API 请求失败 HTTP {e.code}: {body}") from e
    except (TimeoutError, socket.timeout) as e:
        raise RuntimeError(
            f"请求超时（{timeout}s 内模型没有返回）：推理模型 + 长上下文常见，"
            "可在 设置中心 → 模型与 API 调大 request_timeout_sec"
        ) from e
    except urllib.error.URLError as e:
        if isinstance(getattr(e, "reason", None), (TimeoutError, socket.timeout)):
            raise RuntimeError(
                f"请求超时（{timeout}s 内模型没有返回）：推理模型 + 长上下文常见，"
                "可在 设置中心 → 模型与 API 调大 request_timeout_sec"
            ) from e
        raise
