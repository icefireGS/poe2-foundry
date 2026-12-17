#!/usr/bin/env python3
"""
抓取 poe2db.tw/cn/Gem 的全部正式宝石数据（技能宝石 / 辅助宝石 / 精神宝石 / 装备自带技能）及图标，
合并写入独立技能库 output/skills/poe2_skills.jsonl（并生成 Markdown 索引）。

用法:
  python3 scrape_poe2db_gems.py fetch   # 下载页面、全部宝石悬浮详情与图标
  python3 scrape_poe2db_gems.py build   # 解析缓存，写入 output/skills/
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import html
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from collections import OrderedDict
from pathlib import Path

BASE = "https://poe2db.tw"
PAGE_URL = BASE + "/cn/Gem"
ROOT = Path(__file__).resolve().parent
CACHE_PAGE = ROOT / "cache" / "Gem.html"
HOVER_CACHE = ROOT / "cache" / "hover"

SKILLS_DIR = ROOT / "output" / "skills"
SKILLS_JSONL = SKILLS_DIR / "poe2_skills.jsonl"
OVERLAY_FILE = SKILLS_DIR / "cn_overlay.json"
ICONS_DIR = SKILLS_DIR / "icons"
MD_DIR = SKILLS_DIR / "md"

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

COLOR_MAP = {
    "gem_red": "力量(红)",
    "gem_green": "敏捷(绿)",
    "gem_blue": "智慧(蓝)",
    "gem_white": "通用(白)",
    "gemitem": "装备自带",
}

# 增强字段由 scrape_poe2db_gem_details.py 回写；重建基础库时按 slug 保留，避免丢失
ENRICH_KEYS = ("level_effect", "recommended_supports", "supported_by", "supported_gems",
               "active_types", "from_sources", "alternate_qualities", "support_index_verified")

TARGET_TABS = [
    ("GemsSummary", "宝石总表"),
    ("Item技能宝石Summary", "装备自带技能"),
]


def clean(s: str | None) -> str:
    if not s:
        return ""
    s = re.sub(r"<br\s*/?>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in s.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def clean_inline(s: str | None) -> str:
    return clean(s).replace("\n", " / ")


def normalize_hover_url(raw: str) -> str:
    u = html.unescape(raw).strip()
    if u.startswith("http://") or u.startswith("https://"):
        return u
    if u.startswith("?"):
        return f"{BASE}/cn/hover{u}"
    if u.startswith("/"):
        return f"{BASE}{u}"
    return f"{BASE}/cn/{u}"


def safe_filename(s: str) -> str:
    s = urllib.parse.unquote(s)
    return re.sub(r'[\\/:*?"<>|\s]+', "_", s).strip("_") or "unknown"


def hover_cache_path(url: str) -> Path:
    h = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
    return HOVER_CACHE / f"gem_{h}.html"


def fetch_hover(url: str) -> str:
    HOVER_CACHE.mkdir(parents=True, exist_ok=True)
    dest = hover_cache_path(url)
    if dest.exists() and dest.stat().st_size > 10:
        return dest.read_text(encoding="utf-8", errors="replace")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": PAGE_URL})
    last_err = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                raw = r.read().decode("utf-8", errors="replace")
            dest.write_text(raw, encoding="utf-8")
            return raw
        except Exception as e:
            last_err = e
            time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(f"GET {url} failed: {last_err}")


def fetch_icon(url: str, dest: Path) -> bool:
    if dest.exists() and dest.stat().st_size > 100:
        return True
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": PAGE_URL})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                dest.write_bytes(r.read())
            return True
        except Exception:
            time.sleep(1.0 * (attempt + 1))
    return False


def parse_gem_list(page_html: str) -> list[dict]:
    starts = [(m.start(), m.group(1)) for m in re.finditer(r'<div id="([^"]+)" class="tab-pane', page_html)]
    tabs = {}
    for idx, (st, tid) in enumerate(starts):
        ed = starts[idx + 1][0] if idx + 1 < len(starts) else len(page_html)
        tabs[tid] = page_html[st:ed]

    entries: OrderedDict[str, dict] = OrderedDict()
    for tid, src_label in TARGET_TABS:
        chunk = tabs.get(tid, "")
        if not chunk:
            continue
        cards = chunk.split('<div class="col"><div class="d-flex border-top rounded">')[1:]
        for card in cards:
            a_m = re.search(r'<a class="(gem[^"]*)" data-hover="([^"]+)" href="/cn/([^"]+)"', card)
            if not a_m:
                continue
            gem_cls, hover_raw, slug = a_m.group(1), a_m.group(2), a_m.group(3)
            # 跳过未翻译占位 [DNT]
            if slug.startswith("DNT"):
                continue
            img_m = re.search(r'<img[^>]*src="([^"]+)"', card)
            icon_url = html.unescape(img_m.group(1)) if img_m else ""
            # 卡片右侧的名称、标签、简介作为兜底
            right_pos = card.find('<div class="flex-grow-1')
            right = card[right_pos:] if right_pos >= 0 else card
            name_m = re.search(r'<a class="gem[^"]*"[^>]*>([^<]+)</a>', right)
            name = clean_inline(name_m.group(1)) if name_m else slug
            if "[DNT]" in name:
                continue
            tags_m = re.search(r'<div class="default">(.*?)</div>', right, re.S)
            tags = clean_inline(tags_m.group(1)) if tags_m else ""
            # 简介在 </div> 后到末尾
            desc_raw = right[tags_m.end():] if tags_m else ""
            desc_end = desc_raw.find("</div></div></div>")
            if desc_end > 0:
                desc_raw = desc_raw[:desc_end]
            fallback_desc = clean(desc_raw)

            if slug not in entries:
                entries[slug] = {
                    "slug": slug,
                    "name": name,
                    "gem_cls": gem_cls,
                    "gem_color": COLOR_MAP.get(gem_cls, gem_cls),
                    "source_tab": src_label,
                    "hover_url": normalize_hover_url(hover_raw),
                    "icon_url": icon_url,
                    "fallback_tags": tags,
                    "fallback_desc": fallback_desc,
                }
    return list(entries.values())


def parse_gem_hover(entry: dict, raw: str) -> dict:
    slug = entry["slug"]
    icon_m = re.search(r'class="gemSkill"[^>]*src="([^"]+)"|src="([^"]+)"[^>]*class="gemSkill"', raw)
    icon_url = html.unescape((icon_m.group(1) or icon_m.group(2)) if icon_m else "") or entry["icon_url"]

    names = [clean_inline(x) for x in re.findall(r'<div class="itemName[^"]*">\s*<span class="lc">(.*?)</span>', raw, re.S)]
    name = names[0] if names else entry["name"]
    type_line = names[1] if len(names) > 1 else ""

    props = [clean_inline(x) for x in re.findall(r'<div class="property">(.*?)</div>', raw, re.S)]
    props = [p for p in props if p]
    tags = props[0] if props else entry["fallback_tags"]
    stat_props = props[1:] if len(props) > 1 else []

    req_m = re.search(r'<div class="requirements">(.*?)</div>', raw, re.S)
    requirements = clean_inline(req_m.group(1)) if req_m else ""

    sec_m = re.search(r'<div class="secDescrText">(.*?)</div>', raw, re.S)
    description = clean(sec_m.group(1)) if sec_m else entry["fallback_desc"]

    explicit_mods = [clean_inline(x) for x in re.findall(r'<div class="explicitMod">(.*?)</div>', raw, re.S)]
    explicit_mods = [m for m in explicit_mods if m and not re.search(r"\[[-]?\d+\]$", m)]

    qual_mods = [clean_inline(x) for x in re.findall(r'<div class="qualityMod">(.*?)</div>', raw, re.S)]
    qual_mods = [m for m in qual_mods if m]

    # 判定宝石大类
    if entry["source_tab"] == "装备自带技能":
        category = "装备自带技能"
    elif "辅助" in type_line or "Support" in slug or "辅助" in tags:
        category = "辅助宝石"
    elif "持续增益" in type_line or "保留" in " ".join(stat_props):
        category = "精神/增益宝石"
    else:
        category = "技能宝石"

    eng = urllib.parse.unquote(slug).replace("_", " ")
    ext = ".webp"
    if icon_url:
        p = urllib.parse.urlparse(icon_url).path
        if "." in p.rsplit("/", 1)[-1]:
            ext = "." + p.rsplit(".", 1)[-1].lower()
    icon_file = f"icons/{safe_filename(slug)}{ext}" if icon_url else ""

    return OrderedDict(
        slug=slug,
        name=name,
        english_name=eng,
        category=category,
        gem_color=entry["gem_color"],
        type_line=type_line,
        tags=tags,
        properties=stat_props,
        requirements=requirements,
        description=description,
        explicit_mods=explicit_mods,
        quality_mods=qual_mods,
        source=entry["source_tab"],
        url=f"{BASE}/cn/{slug}",
        icon_url=icon_url,
        icon_file=icon_file,
    )


def cmd_fetch():
    import p2f_granted_skills
    p2f_granted_skills.fetch()
    CACHE_PAGE.parent.mkdir(parents=True, exist_ok=True)
    ICONS_DIR.mkdir(parents=True, exist_ok=True)

    if not CACHE_PAGE.exists() or CACHE_PAGE.stat().st_size < 100000:
        print(f"下载宝石总页: {PAGE_URL}")
        req = urllib.request.Request(PAGE_URL, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=60) as r:
            CACHE_PAGE.write_bytes(r.read())

    page_html = CACHE_PAGE.read_text(encoding="utf-8")
    entries = parse_gem_list(page_html)
    print(f"共解析 {len(entries)} 个正式宝石/技能，开始并发抓取悬浮详情...")

    failed_h = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        futs = {ex.submit(fetch_hover, e["hover_url"]): e for e in entries}
        for i, fut in enumerate(concurrent.futures.as_completed(futs), 1):
            try:
                fut.result()
            except Exception:
                failed_h += 1
            if i % 150 == 0 or i == len(entries):
                print(f"  [悬浮详情] {i}/{len(entries)} (失败 {failed_h})")

    # 下载图标
    icon_tasks = []
    for e in entries:
        hp = hover_cache_path(e["hover_url"])
        raw = hp.read_text(encoding="utf-8", errors="replace") if hp.exists() else ""
        gem = parse_gem_hover(e, raw)
        if gem["icon_url"] and gem["icon_file"]:
            icon_tasks.append((gem["icon_url"], SKILLS_DIR / gem["icon_file"]))

    print(f"开始检查/下载 {len(icon_tasks)} 张宝石图标...")
    ok_i, fail_i = 0, 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        futs = [ex.submit(fetch_icon, u, dest) for u, dest in icon_tasks]
        for i, fut in enumerate(concurrent.futures.as_completed(futs), 1):
            if fut.result():
                ok_i += 1
            else:
                fail_i += 1
            if i % 200 == 0 or i == len(icon_tasks):
                print(f"  [图标] {i}/{len(icon_tasks)} (就绪 {ok_i}, 失败 {fail_i})")


def load_overlay() -> dict:
    if not OVERLAY_FILE.exists():
        return {}
    return json.loads(OVERLAY_FILE.read_text(encoding="utf-8"))


def apply_overlay(gem: dict) -> dict:
    """仅当编年史 /cn/ 尚未提供中文名时，用译制表兜底补齐。"""
    if re.search(r"[\u4e00-\u9fff]", gem.get("name") or ""):
        return gem
    names = load_overlay().get("names") or {}
    cn = names.get(gem.get("slug", ""))
    if cn:
        gem["name"] = cn
    return gem


def cmd_build():
    if not CACHE_PAGE.exists():
        raise FileNotFoundError(f"请先运行 fetch: {CACHE_PAGE}")

    page_html = CACHE_PAGE.read_text(encoding="utf-8")
    entries = parse_gem_list(page_html)

    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    MD_DIR.mkdir(parents=True, exist_ok=True)

    # 严格对齐官网 Gem 总表：只收录页面上的宝石，页面没有的（旧版本技能/改名条目）一律不保留；
    # 但同 slug 的增强字段（等级表 / 推荐辅助 / Supported By）从旧库原样继承。
    previous: dict[str, dict] = {}
    if SKILLS_JSONL.exists():
        for ln in SKILLS_JSONL.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                old = json.loads(ln)
                previous[old.get("slug", "")] = old

    merged: OrderedDict[str, dict] = OrderedDict()
    kept = 0
    for e in entries:
        hp = hover_cache_path(e["hover_url"])
        raw = hp.read_text(encoding="utf-8", errors="replace") if hp.exists() else ""
        gem = apply_overlay(parse_gem_hover(e, raw))
        prev = previous.get(gem["slug"]) or {}
        for key in ENRICH_KEYS:
            if key in prev:
                gem[key] = prev[key]
                kept += 1
        merged[gem["slug"]] = gem
    if kept:
        print(f"已继承 {len([1 for v in previous.values() if any(k in v for k in ENRICH_KEYS)])} 个条目的增强字段")

    import p2f_granted_skills
    from p2f_gem_links import rebuild_reverse
    all_gems = rebuild_reverse(p2f_granted_skills.merge(list(merged.values()), previous, icons=True))
    with open(SKILLS_JSONL, "w", encoding="utf-8") as f:
        for g in all_gems:
            f.write(json.dumps(g, ensure_ascii=False) + "\n")

    # 按 category 输出 Markdown
    by_cat: OrderedDict[str, list[dict]] = OrderedDict()
    for g in all_gems:
        by_cat.setdefault(g.get("category", "技能宝石"), []).append(g)

    written: set[str] = set()
    for cat, items in by_cat.items():
        lines = [f"# 流放之路2 {cat}（共 {len(items)} 个）", "", f"数据来源：{PAGE_URL}", ""]
        for g in items:
            lines.append(f"## {g['name']}（{g.get('type_line') or g.get('gem_color', '')}）")
            lines.append("")
            meta = [f"分类：{cat}", f"颜色：{g.get('gem_color', '')}"]
            if g.get("tags"):
                meta.append(f"标签：{g['tags']}")
            if g.get("requirements"):
                meta.append(g["requirements"])
            lines.append("- " + " | ".join(meta))
            if g.get("properties"):
                lines.append("- 属性：" + " / ".join(g["properties"]))
            if g.get("description"):
                lines.append(f"- 说明：{g['description'].replace(chr(10), ' ')}")
            if g.get("explicit_mods"):
                lines.append("- 效果：")
                for m in g["explicit_mods"]:
                    lines.append(f"  - {m}")
            if g.get("quality_mods"):
                lines.append("- 品质额外效果：" + " / ".join(g["quality_mods"]))
            lines.append("")
        fname = safe_filename(cat) + ".md"
        written.add(fname)
        (MD_DIR / fname).write_text("\n".join(lines), encoding="utf-8")

    for stale in MD_DIR.glob("*.md"):
        if stale.name not in written:
            stale.unlink()

    # README
    readme = [
        "# 流放之路2（PoE2）全量技能与宝石库",
        "",
        f"- 数据来源：{PAGE_URL}",
        f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M')}",
        f"- 技能/宝石总数：{len(all_gems)} 个",
        "- 结构化数据：`poe2_skills.jsonl`",
        "- 图标目录：`icons/`",
        "",
        "| 分类 | 数量 | Markdown 文件 |",
        "|---|---|---|",
    ]
    for cat, items in by_cat.items():
        readme.append(f"| {cat} | {len(items)} | md/{safe_filename(cat)}.md |")
    (SKILLS_DIR / "README.md").write_text("\n".join(readme) + "\n", encoding="utf-8")

    print(f"构建完成：共 {len(all_gems)} 个技能/宝石 -> {SKILLS_JSONL}")
    for cat, items in by_cat.items():
        print(f"  - {cat}: {len(items)}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "fetch":
        cmd_fetch()
    elif cmd == "build":
        cmd_build()
    else:
        print(__doc__)
