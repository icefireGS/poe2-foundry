"""Resolve per-model local context budgets, without making extra network requests."""
import hashlib
import json
import re
from urllib.parse import urlsplit

from agent_demo import context_budget, estimate_messages_tokens, estimate_tokens, shrink_messages_to_budget

_limits = {}


def identity(url, model, key):
    return url.rstrip("/"), model, hashlib.sha256(key.encode()).digest()


def remember(url, key, models):
    for row in models:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        for name in ("context_length", "context_window", "max_context_length"):
            value = row.get(name)
            if type(value) is int and 2000 <= value <= 2_000_000:
                _limits[identity(url, row["id"], key)] = value
                break


def window(settings, url, model, key):
    advertised = _limits.get(identity(url, model, key))
    if (not advertised and urlsplit(url).hostname == "api.deepseek.com"
            and model in ("deepseek-v4-pro", "deepseek-flash")):
        advertised = 1_000_000
    manual = settings.get("expert_context_window", 0)
    if manual and manual < 2000:
        manual = 2000
    if advertised:
        return min(advertised, manual or advertised)
    return manual or settings["context_window"]


def budget(size, reserve, tools):
    overhead = estimate_tokens(json.dumps(tools, ensure_ascii=False)) if tools else 0
    return max(1024, context_budget(size, reserve) - overhead)


def pack_reports(reports, space):
    """Share spare capacity from short reports before clipping long ones."""
    result = list(reports)
    sizes = list(map(estimate_tokens, result))
    for n, i in enumerate(sorted(range(len(result)), key=sizes.__getitem__)):
        cap = max(0, space // (len(result) - n))
        if sizes[i] > cap:
            text = result[i]
            lo, hi = 0, min(len(text), 3 * cap)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if estimate_tokens(text[:mid]) <= cap - 10:
                    lo = mid
                else:
                    hi = mid - 1
            result[i] = text[:lo] + "…（报告已裁剪）"
        space -= estimate_tokens(result[i])
    return "\n\n".join(result)


def request(call, url, key, model, messages, tools, mode, size, reserve):
    """Retry only an explicit context rejection. Never execute a tool twice."""
    size = min(size, _limits.get(identity(url, model, key), size))
    cap = budget(size, reserve, tools)
    # Preserve all of the current turn even when it contains chained tool calls.
    shrink_messages_to_budget(messages, cap)
    while estimate_messages_tokens(messages) > cap:
        users = [i for i, m in enumerate(messages) if m["role"] == "user"]
        if len(users) < 2:
            break
        del messages[users[0]:users[1]]
    try:
        return call(url, key, model, messages, tools, tool_choice=mode)
    except RuntimeError as error:
        text = str(error).lower()
        if not any(v in text for v in ("context_length_exceeded", "maximum context length",
                                       "context window exceeded", "input is too long")):
            raise
        match = re.search(r"maximum context length (?:is |of )?([0-9,]+) tokens", text)
        limit = int(match[1].replace(",", "")) if match else size // 2
        if limit < 2000:
            raise
        limit = min(limit, size)
        cap = min(budget(limit, reserve, tools), int(estimate_messages_tokens(messages) * .8))
        trimmed = shrink_messages_to_budget(list(messages), cap)
        # Drop only complete older turns, never orphan an assistant tool call.
        while estimate_messages_tokens(trimmed) > cap:
            users = [i for i, m in enumerate(trimmed) if m["role"] == "user"]
            if len(users) < 2:
                raise
            del trimmed[users[0]:users[1]]
        result = call(url, key, model, trimmed, tools, tool_choice=mode)
        _limits[identity(url, model, key)] = limit
        messages[:] = trimmed
        return result
