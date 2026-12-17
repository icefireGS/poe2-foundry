#!/usr/bin/env python3
"""只读查询 P2F 上游发布信息。定制版由维护者评估后手动合入。"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent
VERSION_FILE = ROOT / "VERSION"
GITHUB_REPO = "11wonder/poe2-foundry"
LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"

UPDATE_DISABLED = "定制版已禁用直接更新。上游改动由维护者评估后合入 custom 分支。"

HEADERS = {
    "User-Agent": "PoE2-Foundry-Updater/1.0",
    "Accept": "application/vnd.github+json",
}


def get_local_version() -> str:
    if VERSION_FILE.exists():
        v = VERSION_FILE.read_text(encoding="utf-8").strip()
        if v:
            return v.lstrip("vV")
    return "0.1.0"


def parse_version(v: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", (v or "").strip())]
    return tuple(nums) if nums else (0,)


def check_for_update(timeout: int = 12) -> dict:
    """检查 GitHub 最新 Release 版本。"""
    current = get_local_version()
    try:
        req = urllib.request.Request(LATEST_RELEASE_API, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {
            "ok": False,
            "current_version": current,
            "error": f"GitHub API HTTP {e.code}（可能触发限流，请稍后再试）",
        }
    except Exception as e:
        return {
            "ok": False,
            "current_version": current,
            "error": f"无法连接 GitHub（{e}）",
        }

    tag = (data.get("tag_name") or "").strip()
    latest = tag.lstrip("vV") or current
    has_update = parse_version(latest) > parse_version(current)

    return {
        "ok": True,
        "current_version": current,
        "latest_version": latest,
        "tag_name": tag or f"v{latest}",
        "has_update": has_update,
        "release_name": data.get("name") or tag or f"v{latest}",
        "release_notes": (data.get("body") or "").strip(),
        "release_url": data.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases",
        "can_apply": False,
        "published_at": data.get("published_at") or "",
    }


def apply_update(
    download_url: str | None = None,
    preserve_user_files: bool = True,
    on_status: Callable[[str], None] | None = None,
) -> dict:
    """兼容旧调用方，拒绝所有原地更新请求。"""
    raise PermissionError(UPDATE_DISABLED)
