#!/usr/bin/env python3
"""P2F 国服实时角色快照工具。

用途：直接向 WeGame 公开分享接口现场抓取当前角色（装备/技能/天赋/珠宝/面板/DPS），
保存带时间戳的历史快照，并在第二次开始输出与上次快照的差异。

这不是 P2V 的扫仓缓存，也不是 P2F 的 last_my_character 缓存；每次运行都是实时拉取。
仓库内容不在 WeGame 公开分享接口里，所以本工具只做角色快照。

示例：
    python p2f_live_snapshot.py
    python p2f_live_snapshot.py --watch 20
    python p2f_live_snapshot.py --share-url "https://www.wegame.com.cn/helper/poe2/#/share/..."
    python p2f_live_snapshot.py --json
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import json
import os
import pathlib
import sys
import time
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import p2f_wegame_importer as wgi

_ORIGINAL_POST_WEGAME = wgi._post_wegame
DEFAULT_OUT_DIR = ROOT / "character_snapshots"
CACHE_FILE = ROOT / "my_cn_character.json"
SOURCE_NAME = "wegame_public_share_live"


def _share_from_cache() -> str:
    if not CACHE_FILE.exists():
        return ""
    try:
        data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return ""
    ov = data.get("overview") if isinstance(data, dict) else {}
    if not isinstance(ov, dict):
        return ""
    return str(ov.get("share_url") or ov.get("share_code") or "").strip()


def resolve_share(arg: str) -> str:
    share = (arg or "").strip()
    if not share:
        share = str(os.environ.get("P2F_SHARE_URL") or "").strip()
    if not share:
        share = _share_from_cache()
    if not share:
        raise SystemExit(
            "未找到分享链接：请用 --share-url 传入游戏内『一键分享』的 WeGame 链接，"
            "或先让 P2F 导入一次角色（生成 my_cn_character.json）。"
        )
    return share


def install_retry(retries: int, delay: float, quiet: bool) -> None:
    """WeGame 详细接口偶发 WG_COMM_ERR_SEND / RequestFail；对每个接口单独重试，避免整轮白跑。"""
    # 始终基于原始函数包装，避免 --watch 多次 fetch 把重试层嵌套起来。
    original = _ORIGINAL_POST_WEGAME
    attempts = max(1, retries + 1)

    def wrapped(endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        last: Exception | None = None
        for i in range(attempts):
            try:
                return original(endpoint, payload)
            except Exception as exc:  # noqa: BLE001
                last = exc
                if i + 1 >= attempts:
                    raise
                if not quiet:
                    print(
                        f"  ! {endpoint} 偶发失败，{delay:g}s 后重试 ({i + 2}/{attempts})",
                        file=sys.stderr,
                        flush=True,
                    )
                time.sleep(delay)
        raise last if last else RuntimeError("WeGame 接口未知错误")

    wgi._post_wegame = wrapped  # type: ignore[assignment]


def fetch_live(
    share: str,
    *,
    retries: int,
    retry_delay: float,
    rounds: int,
    quiet: bool,
    save_as_mine: bool = False,
) -> dict[str, Any]:
    install_retry(retries, retry_delay, quiet)
    last: Exception | None = None
    for rd in range(1, max(1, rounds) + 1):
        try:
            return wgi.fetch_and_parse_wegame_character(share, save_as_mine=save_as_mine)
        except Exception as exc:  # noqa: BLE001
            last = exc
            if rd >= rounds:
                break
            if not quiet:
                print(f"  ! 整轮抓取失败，{retry_delay * 2:g}s 后重试 ({rd + 1}/{rounds})：{exc}", file=sys.stderr, flush=True)
            time.sleep(retry_delay * 2)
    assert last is not None
    raise last


def strip_for_signature(parsed: dict[str, Any]) -> dict[str, Any]:
    c = copy.deepcopy(parsed)
    c.pop("markdown", None)
    ov = c.get("overview")
    if isinstance(ov, dict):
        ov.pop("fetched_at", None)
        # 分享链接/分享码不参与快照签名：同一角色重新分享后签名应保持不变。
        ov.pop("share_url", None)
        ov.pop("share_code", None)
    return c


def character_signature(parsed: dict[str, Any]) -> str:
    raw = json.dumps(strip_for_signature(parsed), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def redact_share(parsed: dict[str, Any]) -> dict[str, Any]:
    c = copy.deepcopy(parsed)
    ov = c.get("overview")
    if isinstance(ov, dict):
        ov.pop("share_url", None)
        ov.pop("share_code", None)
    return c


def character_summary(parsed: dict[str, Any]) -> dict[str, Any]:
    ov = parsed.get("overview") or {}
    pt = parsed.get("passive_tree") or {}
    return {
        "name": ov.get("name"),
        "account": ov.get("account"),
        "level": ov.get("level"),
        "class": ov.get("class"),
        "league": ov.get("league"),
        "fetched_at": ov.get("fetched_at"),
        "equipped_items": len(parsed.get("equipped_items") or []),
        "skill_groups": len(parsed.get("skill_groups") or []),
        "tree_nodes": pt.get("total_allocated_nodes") or len(pt.get("node_ids") or []),
        "jewels": len(parsed.get("jewels") or []),
        "ingame_dps": parsed.get("ingame_dps") or [],
    }


def _short_list(items: list[str], limit: int = 6) -> str:
    if not items:
        return ""
    shown = ", ".join(items[:limit])
    if len(items) > limit:
        shown += f" …(+{len(items) - limit})"
    return shown


def diff_characters(prev: dict[str, Any] | None, cur: dict[str, Any]) -> list[str]:
    if not prev:
        return []
    out: list[str] = []
    ov0 = prev.get("overview") or {}
    ov1 = cur.get("overview") or {}
    for key, label in (("level", "等级"), ("class", "职业"), ("league", "赛季"), ("name", "角色名")):
        if ov0.get(key) != ov1.get(key):
            out.append(f"{label}: {ov0.get(key)} → {ov1.get(key)}")

    st0 = prev.get("stats") or {}
    st1 = cur.get("stats") or {}
    stat_changes = [f"{k}: {st0.get(k)} → {st1.get(k)}" for k in st1 if st0.get(k) != st1.get(k)]
    if stat_changes:
        out.append("面板: " + "; ".join(stat_changes))

    e0 = {str(it.get("slot") or ""): it for it in (prev.get("equipped_items") or []) if isinstance(it, dict)}
    e1 = {str(it.get("slot") or ""): it for it in (cur.get("equipped_items") or []) if isinstance(it, dict)}
    equip_lines: list[str] = []
    for slot in sorted(set(e0) | set(e1)):
        a, b = e0.get(slot), e1.get(slot)
        if a is None and b is not None:
            equip_lines.append(f"{slot}: 新增 {b.get('name')}")
        elif b is None and a is not None:
            equip_lines.append(f"{slot}: 卸下 {a.get('name')}")
        elif a is not None and b is not None:
            if a.get("name") != b.get("name"):
                equip_lines.append(f"{slot}: {a.get('name')} → {b.get('name')}")
            elif a.get("mods") != b.get("mods") or a.get("props") != b.get("props"):
                equip_lines.append(f"{slot}: 词缀/面板变化（{b.get('name')}）")
    if equip_lines:
        out.append("装备: " + "; ".join(equip_lines))

    s0 = {str(g.get("main") or ""): g for g in (prev.get("skill_groups") or []) if isinstance(g, dict)}
    s1 = {str(g.get("main") or ""): g for g in (cur.get("skill_groups") or []) if isinstance(g, dict)}
    skill_lines: list[str] = []
    for main in sorted(set(s0) | set(s1)):
        a, b = s0.get(main), s1.get(main)
        if a is None:
            skill_lines.append(f"新增 {main}（{'/'.join(b.get('supports') or [])}）")
        elif b is None:
            skill_lines.append(f"移除 {main}")
        else:
            sup0 = list(a.get("supports") or [])
            sup1 = list(b.get("supports") or [])
            if sup0 != sup1:
                skill_lines.append(f"{main} 辅助: {'/'.join(sup0)} → {'/'.join(sup1)}")
            if a.get("level") != b.get("level"):
                skill_lines.append(f"{main} 等级: {a.get('level')} → {b.get('level')}")
    if skill_lines:
        out.append("技能: " + "; ".join(skill_lines))

    p0 = prev.get("passive_tree") or {}
    p1 = cur.get("passive_tree") or {}
    nodes0 = {str(x) for x in (p0.get("node_ids") or [])}
    nodes1 = {str(x) for x in (p1.get("node_ids") or [])}
    if nodes0 != nodes1:
        added = sorted(nodes1 - nodes0)
        removed = sorted(nodes0 - nodes1)
        out.append(f"天赋节点: {len(nodes0)} → {len(nodes1)}（+{len(added)} / -{len(removed)}；新增 {_short_list(added)}；移除 {_short_list(removed)}）")
    for key, label in (("notables", "关键天赋"), ("keystones", "基石"), ("asc_choices", "升华选择"), ("weapon_set_nodes", "武器组天赋")):
        if p0.get(key) != p1.get(key):
            a = p0.get(key) or []
            b = p1.get(key) or []
            out.append(f"{label}: {len(a)} → {len(b)}")
    if p0.get("attr_choices") != p1.get("attr_choices"):
        a, b = p0.get("attr_choices") or {}, p1.get("attr_choices") or {}
        out.append(f"属性小点分配: {len(a)} → {len(b)}")

    if (prev.get("jewels") or []) != (cur.get("jewels") or []):
        out.append(f"珠宝: {len(prev.get('jewels') or [])} → {len(cur.get('jewels') or [])}")

    d0 = {str(x.get("skill") or ""): str(x.get("dps") or "") for x in (prev.get("ingame_dps") or []) if isinstance(x, dict)}
    d1 = {str(x.get("skill") or ""): str(x.get("dps") or "") for x in (cur.get("ingame_dps") or []) if isinstance(x, dict)}
    if d0 != d1:
        dp = [f"{k}: {d0.get(k, '?')} → {d1.get(k, '?')}" for k in sorted(set(d0) | set(d1)) if d0.get(k) != d1.get(k)]
        out.append("游戏内DPS: " + "; ".join(dp))

    return out


def load_latest(out_dir: pathlib.Path) -> dict[str, Any] | None:
    p = out_dir / "latest.json"
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    if isinstance(data, dict) and isinstance(data.get("character"), dict):
        return data["character"]
    return None


def _unique_snapshot_path(out_dir: pathlib.Path, stamp: str) -> pathlib.Path:
    p = out_dir / f"character_{stamp}.json"
    i = 2
    while p.exists():
        p = out_dir / f"character_{stamp}_{i}.json"
        i += 1
    return p


def save_snapshot(
    out_dir: pathlib.Path,
    parsed: dict[str, Any],
    *,
    keep_share: bool,
    captured_at: str,
    signature: str,
) -> tuple[pathlib.Path, pathlib.Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    char = parsed if keep_share else redact_share(parsed)
    envelope = {
        "ok": True,
        "source": SOURCE_NAME,
        "captured_at": captured_at,
        "signature": signature,
        "share_redacted": not keep_share,
        "character": char,
    }
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    snap_path = _unique_snapshot_path(out_dir, stamp)
    snap_path.write_text(json.dumps(envelope, ensure_ascii=False, indent=2), encoding="utf-8")
    latest_path = out_dir / "latest.json"
    latest_path.write_text(json.dumps(envelope, ensure_ascii=False, indent=2), encoding="utf-8")
    md = str(char.get("markdown") or "")
    if md:
        (out_dir / "latest.md").write_text(md, encoding="utf-8")
    return snap_path, latest_path


def format_human(
    parsed: dict[str, Any],
    *,
    captured_at: str,
    changed: bool,
    diff_lines: list[str],
    snap_path: pathlib.Path | None,
    latest_path: pathlib.Path | None,
    out_dir: pathlib.Path,
    first: bool,
) -> str:
    s = character_summary(parsed)
    lines = [
        f"[{captured_at}] 实时角色快照",
        f"{s.get('name')} · {s.get('class')} Lv.{s.get('level')} · {s.get('league')}",
        f"装备 {s.get('equipped_items')} 件 | 技能 {s.get('skill_groups')} 组 | 天赋 {s.get('tree_nodes')} 点 | 珠宝 {s.get('jewels')} 件",
    ]
    dps = s.get("ingame_dps") or []
    if dps:
        lines.append("游戏内DPS: " + ", ".join(f"{x.get('skill')}={x.get('dps')}" for x in dps))
    if first:
        lines.append("首次快照")
    elif changed:
        lines.append("与上次相比变化:")
        lines.extend("  - " + x for x in diff_lines)
        if not diff_lines:
            lines.append("  - 数据有变化（未归类字段）")
    else:
        lines.append("与上次相同，未写新的历史快照")
    if snap_path:
        lines.append(f"已保存历史: {snap_path}")
        lines.append(f"已更新最新: {latest_path}")
    else:
        lines.append(f"最新快照仍在: {out_dir / 'latest.json'}")
    return "\n".join(lines)


def run_once(
    args: argparse.Namespace,
    share: str,
    out_dir: pathlib.Path,
) -> int:
    captured_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    prev = load_latest(out_dir)
    try:
        parsed = fetch_live(
            share,
            retries=args.retries,
            retry_delay=args.retry_delay,
            rounds=args.rounds,
            quiet=args.quiet,
            save_as_mine=args.save_as_mine,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[{captured_at}] 抓取失败：{exc}", file=sys.stderr)
        print(
            "提示：WeGame 详细接口偶发 WG_COMM_ERR_SEND；可加大 --retries/--retry-delay 再试。"
            "若长期失败，请在游戏内重新『一键分享』，用 --share-url 传入新链接。",
            file=sys.stderr,
        )
        return 1

    sig = character_signature(parsed)
    first = prev is None
    changed = first or character_signature(prev) != sig
    diff_lines = diff_characters(prev, parsed) if changed and not first else []
    snap_path = latest_path = None
    if changed or args.always_save:
        snap_path, latest_path = save_snapshot(
            out_dir, parsed, keep_share=args.keep_share, captured_at=captured_at, signature=sig
        )
    summary = character_summary(parsed)
    if args.json:
        print(json.dumps({
            "ok": True,
            "captured_at": captured_at,
            "source": SOURCE_NAME,
            "changed": changed,
            "first": first,
            "diff": diff_lines,
            "character": summary,
            "snapshot": str(snap_path) if snap_path else None,
            "latest": str(latest_path) if latest_path else str(out_dir / "latest.json"),
        }, ensure_ascii=False))
    else:
        print(format_human(
            parsed,
            captured_at=captured_at,
            changed=changed,
            diff_lines=diff_lines,
            snap_path=snap_path,
            latest_path=latest_path,
            out_dir=out_dir,
            first=first,
        ))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="抓取 WeGame 国服实时角色快照（不是 P2V 扫仓缓存；不含仓库物品）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  python p2f_live_snapshot.py\n"
            "  python p2f_live_snapshot.py --watch 20\n"
            "  python p2f_live_snapshot.py --share-url 'https://www.wegame.com.cn/helper/poe2/#/share/...'\n"
            "  python p2f_live_snapshot.py --json\n"
        ),
    )
    p.add_argument("--share-url", default="", help="WeGame 角色分享链接或 share_code；默认读取 my_cn_character.json / P2F_SHARE_URL")
    p.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="快照输出目录（默认 character_snapshots/）")
    p.add_argument("--watch", type=float, default=0, metavar="SECONDS", help="轮询间隔秒数；0=只抓一次")
    p.add_argument("--once", action="store_true", help="只抓一次（默认行为）")
    p.add_argument("--retries", type=int, default=3, help="每个 WeGame 接口失败后的重试次数（默认 3）")
    p.add_argument("--retry-delay", type=float, default=2.5, help="单接口重试间隔秒数（默认 2.5）")
    p.add_argument("--rounds", type=int, default=2, help="整轮抓取失败后的重试轮数（默认 2）")
    p.add_argument("--always-save", action="store_true", help="即使与上次相同也写历史快照")
    p.add_argument("--keep-share", action="store_true", help="快照里保留 share_url/share_code（默认脱敏）")
    p.add_argument("--save-as-mine", action="store_true", help="同时更新 P2F 的 my_cn_character.json（默认只写快照目录）")
    p.add_argument("--json", action="store_true", help="输出一行 JSON（适合脚本调用）")
    p.add_argument("--quiet", action="store_true", help="不打印接口重试过程")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    share = resolve_share(args.share_url)
    out_dir = pathlib.Path(args.out_dir).expanduser()
    if not out_dir.is_absolute():
        out_dir = ROOT / out_dir
    interval = 0.0 if args.once else max(0.0, float(args.watch))
    if interval <= 0:
        return run_once(args, share, out_dir)

    print(f"实时快照监听中（每 {interval:g}s；Ctrl+C 退出）→ {out_dir}", flush=True)
    while True:
        run_once(args, share, out_dir)
        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            print("\n已停止实时快照。")
            return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\n已停止实时快照。")
        raise SystemExit(0)
