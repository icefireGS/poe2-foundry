#!/usr/bin/env python3
"""启动时仅快进定制版分支。网页只读监控定制版、上游分支及发布信息。"""
from __future__ import annotations

import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent
VERSION_FILE = ROOT / "VERSION"
FORK = "icefireGS/poe2-foundry"
FORK_URL = f"https://github.com/{FORK}.git"
GITHUB_REPO = "11wonder/poe2-foundry"
LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"

UPDATE_DISABLED = "网页不接受安装请求。请重启定制版检查 custom 更新。"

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


def _release_info(timeout: int = 12) -> dict:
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

def _git(*args, timeout=8):
    return subprocess.run(
        ["git", *args], cwd=ROOT, check=True, capture_output=True,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"},
        timeout=timeout, encoding="utf-8", errors="replace",
    ).stdout.strip()


def _checkout():
    if not (ROOT / ".git").exists():
        return "", "非 Git 安装，请下载定制版 ZIP 后手动更新"
    if Path(_git("rev-parse", "--show-toplevel")).resolve() != ROOT:
        return "", "项目目录与 Git 根目录不一致"
    head = _git("rev-parse", "HEAD")
    if _git("branch", "--show-current") != "custom":
        return head, "当前分支不是 custom，跳过自动更新"
    if _git("remote", "get-url", "origin").removesuffix(".git") not in (
        FORK_URL.removesuffix(".git"), f"git@github.com:{FORK}", f"ssh://git@github.com/{FORK}"
    ):
        return head, "origin 未指向定制仓库，跳过自动更新"
    if os.getenv("P2F_AUTO_UPDATE", "1") == "0":
        return head, "自动更新已关闭"
    if _git("status", "--porcelain", "--untracked-files=no"):
        return head, "有已跟踪文件改动，跳过自动更新"
    git_dir = Path(_git("rev-parse", "--absolute-git-dir"))
    if any((git_dir / name).exists() for name in
           ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-apply", "rebase-merge", "BISECT_START")):
        return head, "Git 操作尚未完成，跳过自动更新"
    return head, ""


def update_on_start():
    """Only the local launcher can fast-forward, never an HTTP request."""
    try:
        head, reason = _checkout()
        if reason:
            return False, reason
        target = "refs/remotes/origin/custom"
        # Fetch exactly the fork branch. Never merge FETCH_HEAD or the default branch.
        _git("fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
             FORK_URL, "refs/heads/custom:" + target, timeout=20)
        new = _git("rev-parse", "--verify", target + "^{commit}")
        if head == new:
            return False, "定制版已是最新 " + head[:8]
        try:
            _git("merge-base", "--is-ancestor", head, new)
        except subprocess.CalledProcessError:
            return False, "本地提交领先或分支已分叉，请手动核对"
        if _checkout() != (head, ""):
            return False, "检查期间本地状态变化，跳过更新"
        _git("merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore", new, timeout=None)
        return True, f"定制版已更新 {head[:8]} → {new[:8]}"
    except (OSError, subprocess.SubprocessError):
        return False, "定制版更新未完成，请检查网络、Git 和本地文件状态"


def _branch(repo, branch, timeout):
    try:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/commits/{branch}", headers=HEADERS)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.load(resp)
        sha = data["sha"]
        if not re.fullmatch("[a-f0-9]{40}", sha):
            raise ValueError()
        return {"sha": sha, "title": data["commit"]["message"].split("\n")[0][:180]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {"error": "查询失败，请检查网络或 GitHub 限流"}


def check_for_update(timeout: int = 12) -> dict:
    """Monitor both heads even when upstream has not tagged a release."""
    with ThreadPoolExecutor(max_workers=3) as pool:
        custom = pool.submit(_branch, FORK, "custom", timeout)
        upstream = pool.submit(_branch, GITHUB_REPO, "main", timeout)
        result = _release_info(timeout)
    try:
        head, reason = _checkout()
    except (OSError, subprocess.SubprocessError):
        head, reason = "", "无法读取本地 Git 状态"
    fork, source = custom.result(), upstream.result()
    if head and source.get("sha"):
        try:
            _git("merge-base", "--is-ancestor", source["sha"], head)
            source["included"] = True
        except (OSError, subprocess.SubprocessError):
            source["included"] = False
    result.update(custom=fork, upstream=source, local_sha=head, skipped=reason, can_apply=False)
    return result
