#!/usr/bin/env python3
"""
抓取 poe2db.tw/cn/Unique_item 的全部传奇装备数据与图片。

用法:
  python3 scrape_poe2db_uniques.py fetch    # 下载页面与全部装备图片（需要联网）
  python3 scrape_poe2db_uniques.py build    # 解析缓存，生成 JSONL 和 Markdown（自动套用中文译制表）
  python3 scrape_poe2db_uniques.py overlay  # 不联网，对已有 JSONL 重新套用 output/uniques/cn_overlay.json
"""
from __future__ import annotations

import concurrent.futures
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
PAGE_URL = BASE + "/cn/Unique_item"
ROOT = Path(__file__).resolve().parent
CACHE_FILE = ROOT / "cache" / "Unique_item.html"
OUT_DIR = ROOT / "output" / "uniques"
IMG_DIR = OUT_DIR / "images"
MD_DIR = OUT_DIR / "md"
JSONL_PATH = OUT_DIR / "poe2_uniques.jsonl"
OVERLAY_FILE = OUT_DIR / "cn_overlay.json"
PATCH_FILE = OUT_DIR / "patch_0_4.json"  # 0.4 传奇重做/平衡补丁（编年史尚未跟进，按官方补丁说明覆盖）
SKILLS_JSONL = ROOT / "output" / "skills" / "poe2_skills.jsonl"

# 编年史会在词缀末尾输出引擎内部标记（如 `use thunderfist art variation [1]`），
# 与 scrape_poe2db_details.py 的过滤口径保持一致，构建时直接剔除。
TRAILING_ENGINE_RE = re.compile(r"\[\s*-?\d+\s*\]$")

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

TABS = [
    ("武器传奇", "武器传奇"),
    ("护甲传奇", "护甲传奇"),
    ("其他传奇", "其他传奇"),
]


def clean(s: str | None) -> str:
    if not s:
        return ""
    s = re.sub(r"<br\s*/?>", " / ", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def safe_filename(s: str) -> str:
    s = urllib.parse.unquote(s)
    return re.sub(r'[\\/:*?"<>|\s]+', "_", s).strip("_") or "unknown"


def http_get_bytes(url: str, timeout: int = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": PAGE_URL})
    last_err = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:
            last_err = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"下载失败 {url}: {last_err}")


def split_tabs(page_html: str) -> dict[str, str]:
    starts = [(m.start(), m.group(1)) for m in re.finditer(r'<div id="([^"]+)" class="tab-pane', page_html)]
    res = {}
    for idx, (st, tid) in enumerate(starts):
        ed = starts[idx + 1][0] if idx + 1 < len(starts) else len(page_html)
        res[tid] = page_html[st:ed]
    return res


def parse_cultivated(chunk: str) -> dict[str, list[str]]:
    """解析 CultivatedUniques 标签页，返回 {slug: [mutated_mod, ...]}"""
    out: dict[str, list[str]] = {}
    cards = chunk.split('<div class="col"><div class="d-flex border-top rounded">')[1:]
    for card in cards:
        m_href = re.search(r'href="([^"]+)"', card)
        if not m_href:
            continue
        slug = m_href.group(1).rsplit("/", 1)[-1]
        mods = [clean(x) for x in re.findall(r'<div class="poe2 mutatedMod">(.*?)</div></div>', card, re.S)]
        mods = [m for m in mods if m]
        if mods:
            out.setdefault(slug, []).extend(mods)
    return out


def parse_unique_cards(tab_label: str, chunk: str, cultivated_map: dict[str, list[str]]) -> list[dict]:
    items = []
    cards = chunk.split('<div class="col"><div class="d-flex border-top rounded">')[1:]
    for idx, card in enumerate(cards):
        # 截断到当前 card 的末尾（避免最后一个 card 吞掉页脚）
        if idx == len(cards) - 1:
            end_pos = card.find('</div></div></div></div>')
            if end_pos > 0:
                card = card[:end_pos + 18]

        # 图片与链接
        m_img = re.search(r'<div class="flex-shrink-0">(.*?)</div>\s*<div class="flex-grow-1', card, re.S)
        left = m_img.group(1) if m_img else ""
        img_url_m = re.search(r'src="([^"]+)"', left)
        img_url = html.unescape(img_url_m.group(1)) if img_url_m else ""

        right_pos = card.find('<div class="flex-grow-1')
        right = card[right_pos:] if right_pos >= 0 else card

        href_m = re.search(r'href="([^"]+)"', right) or re.search(r'href="([^"]+)"', left)
        raw_href = href_m.group(1) if href_m else ""
        slug = raw_href.rsplit("/", 1)[-1]
        item_url = f"{BASE}/cn/{slug}" if slug else PAGE_URL

        # 名称与底子名
        name_m = re.search(r'<span class="uniqueName">(.*?)</span>', right, re.S)
        if name_m:
            name = clean(name_m.group(1))
        else:
            # 预告/新传奇格式：<div class="UniqueItem"><a class="UniqueItem" ...>名称</a>
            alt_m = re.search(r'<div class="UniqueItem">\s*<a[^>]*>(.*?)</a>', right, re.S)
            name = clean(alt_m.group(1)) if alt_m else slug

        base_m = re.search(r'<span class="uniqueTypeLine">(.*?)</span>', right, re.S)
        base_type = clean(base_m.group(1)) if base_m else ""

        # 装备子分类（紧跟标题 div 之后的纯 <div>法杖</div>，或 <div class="property"> 中的第一行）
        item_class = ""
        cls_m = re.search(r'</a></div>\s*<div>([^<]+)</div>', right)
        if cls_m:
            item_class = clean(cls_m.group(1))

        properties = [clean(x) for x in re.findall(r'<div class="property">(.*?)</div>', right, re.S)]
        properties = [p for p in properties if p]
        if not item_class and properties:
            item_class = properties[0]

        req_m = re.search(r'<div class="requirements">(.*?)</div>', right, re.S)
        requirements = clean(req_m.group(1)) if req_m else ""

        implicit_mods = [clean(x) for x in re.findall(r'<div class="implicitMod">(.*?)</div>', right, re.S)]
        explicit_mods = [clean(x) for x in re.findall(r'<div class="explicitMod">(.*?)</div>', right, re.S)]
        corrupted = '<div class="corrupted">' in right

        # 计算本地图片文件名
        ext = ".webp"
        if img_url:
            path_part = urllib.parse.urlparse(img_url).path
            if "." in path_part.rsplit("/", 1)[-1]:
                ext = "." + path_part.rsplit(".", 1)[-1].lower()
        img_filename = f"{safe_filename(slug or name)}{ext}" if img_url else ""

        items.append(OrderedDict(
            tab=tab_label,
            slug=slug,
            name=name,
            base_type=base_type,
            item_class=item_class,
            requirements=requirements,
            properties=properties,
            implicit_mods=[m for m in implicit_mods if m],
            explicit_mods=[m for m in explicit_mods if m],
            cultivated_mods=cultivated_map.get(slug, []),
            corrupted=corrupted,
            url=item_url,
            image_url=img_url,
            image_file=f"images/{img_filename}" if img_filename else "",
        ))
    return items


def parse_all(page_html: str) -> list[dict]:
    tabs = split_tabs(page_html)
    cultivated_map = parse_cultivated(tabs.get("CultivatedUniques", ""))
    all_items = []
    for tid, label in TABS:
        chunk = tabs.get(tid, "")
        if not chunk:
            continue
        all_items.extend(parse_unique_cards(label, chunk, cultivated_map))
    return all_items


def load_overlay() -> dict:
    if not OVERLAY_FILE.exists():
        return {}
    return json.loads(OVERLAY_FILE.read_text(encoding="utf-8"))


def apply_overlay(items: list[dict]) -> list[dict]:
    """用人工译制表补齐 /cn/ 缺失的中文，并剔除引擎内部标记行。"""
    overlay = load_overlay()
    names = overlay.get("names") or {}
    skills = overlay.get("skills") or {}
    strings = overlay.get("strings") or {}
    drops = set(overlay.get("drop") or [])
    if not overlay:
        return items

    def fix(text: str) -> str:
        return strings.get(text, text)

    for it in items:
        name = names.get(it.get("slug", ""))
        if name:
            it["name"] = name
        it["base_type"] = fix(it.get("base_type") or "")
        it["item_class"] = fix(it.get("item_class") or "")
        for key in ("implicit_mods", "explicit_mods", "cultivated_mods", "properties", "detailed_properties"):
            if key not in it:
                continue
            kept = []
            for mod in it[key]:
                if mod in drops or TRAILING_ENGINE_RE.search(mod):
                    continue
                kept.append(fix(mod))
            it[key] = kept
        if "granted_skills" in it:
            granted = []
            for g in it["granted_skills"] or []:
                g = dict(g)
                g["name"] = skills.get(g.get("slug", ""), fix(g.get("name") or ""))
                granted.append(g)
            it["granted_skills"] = granted
    return items


def cmd_fetch():
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    IMG_DIR.mkdir(parents=True, exist_ok=True)

    print(f"获取页面: {PAGE_URL}")
    page_bytes = http_get_bytes(PAGE_URL, timeout=60)
    CACHE_FILE.write_bytes(page_bytes)
    page_html = page_bytes.decode("utf-8")

    items = parse_all(page_html)
    # 去重待下载的图片列表
    tasks: dict[str, str] = {}
    for it in items:
        if it["image_url"] and it["image_file"]:
            fname = Path(it["image_file"]).name
            tasks[fname] = it["image_url"]

    print(f"共解析 {len(items)} 件传奇装备，需要检查/下载 {len(tasks)} 张图片...")

    ok, skipped, failed = 0, 0, []

    def download_one(fname: str, url: str):
        dest = IMG_DIR / fname
        if dest.exists() and dest.stat().st_size > 100:
            return ("skip", fname, None)
        try:
            data = http_get_bytes(url, timeout=30)
            dest.write_bytes(data)
            return ("ok", fname, None)
        except Exception as e:
            return ("fail", fname, f"{url} -> {e}")

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        futs = [ex.submit(download_one, fn, u) for fn, u in tasks.items()]
        for i, fut in enumerate(concurrent.futures.as_completed(futs), 1):
            status, fname, err = fut.result()
            if status == "ok":
                ok += 1
            elif status == "skip":
                skipped += 1
            else:
                failed.append((fname, err))
            if i % 50 == 0 or i == len(futs):
                print(f"  图片进度: {i}/{len(futs)} (新下载 {ok}, 已缓存 {skipped}, 失败 {len(failed)})")

    if failed:
        print("以下图片下载失败：")
        for fn, err in failed[:20]:
            print(f"  - {fn}: {err}")


def _mark_images(items: list[dict]) -> int:
    img_ok = 0
    for it in items:
        if it["image_file"]:
            if (OUT_DIR / it["image_file"]).exists():
                img_ok += 1
            else:
                it["image_downloaded"] = False
    return img_ok


def _write_jsonl(items: list[dict], path: Path = JSONL_PATH) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")


def _write_markdown(items: list[dict]) -> None:
    MD_DIR.mkdir(parents=True, exist_ok=True)
    by_tab: OrderedDict[str, list[dict]] = OrderedDict()
    for it in items:
        by_tab.setdefault(it["tab"], []).append(it)

    for tab, t_items in by_tab.items():
        lines = [
            f"# 流放之路2 {tab}（共 {len(t_items)} 件）",
            "",
            f"数据来源：{PAGE_URL}",
            "",
        ]
        for it in t_items:
            title = f"{it['name']}（{it['base_type']}）" if it["base_type"] else it["name"]
            lines.append(f"## {title}")
            lines.append("")
            if it["image_file"] and (OUT_DIR / it["image_file"]).exists():
                lines.append(f"![{it['name']}](../{it['image_file']})")
                lines.append("")
            meta = []
            if it["item_class"]:
                meta.append(f"类型：{it['item_class']}")
            if it["requirements"]:
                meta.append(it["requirements"])
            if it["corrupted"]:
                meta.append("已腐化")
            meta.append(f"[编年史页面]({it['url']})")
            lines.append("- " + " | ".join(meta))
            if it["properties"]:
                lines.append("- 属性：" + " / ".join(it["properties"]))
            if it["implicit_mods"]:
                lines.append("- **固有词缀**：")
                for m in it["implicit_mods"]:
                    lines.append(f"  - {m}")
            if it["explicit_mods"]:
                lines.append("- **传奇词缀**：")
                for m in it["explicit_mods"]:
                    lines.append(f"  - {m}")
            if it["cultivated_mods"]:
                lines.append("- **Cultivated 变异词缀池**：")
                for m in it["cultivated_mods"]:
                    lines.append(f"  - {m}")
            if it.get("affinity_mods"):
                lines.append(f"- **亲和词缀池（Affinities Mods · {len(it['affinity_mods'])} 条）**：")
                for m in it["affinity_mods"]:
                    lines.append(f"  - {m}")
            lines.append("")
        (MD_DIR / f"{tab}.md").write_text("\n".join(lines), encoding="utf-8")


def _write_readme(items: list[dict], img_ok: int) -> None:
    by_tab: OrderedDict[str, list[dict]] = OrderedDict()
    for it in items:
        by_tab.setdefault(it["tab"], []).append(it)
    readme = [
        "# 流放之路2（PoE2）传奇装备数据集",
        "",
        f"- 数据来源：{PAGE_URL}",
        f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M')}",
        f"- 传奇装备总数：{len(items)} 件（图片已下载 {img_ok} 张）",
        "- 结构化数据：`poe2_uniques.jsonl`",
        "- 图片目录：`images/`",
        "- 中文译制表：`cn_overlay.json`（补齐编年史 /cn/ 未翻译的名称与词缀，并剔除引擎内部标记行）",
        "- 0.4 补丁覆盖：`patch_0_4.json`（官方重做/平衡说明，编年史页面尚未跟进时以此为准）",
        "",
        "| 分类 | 数量 | Markdown 文件 |",
        "|---|---|---|",
    ]
    for tab, t_items in by_tab.items():
        readme.append(f"| {tab} | {len(t_items)} | md/{tab}.md |")
    (OUT_DIR / "README.md").write_text("\n".join(readme) + "\n", encoding="utf-8")


def _apply_skill_overlay() -> int:
    """把译制表里的技能名/描述同步到独立技能库（暗金自带技能的新增条目）。"""
    overlay = load_overlay()
    names = overlay.get("skills") or {}
    strings = overlay.get("skill_strings") or {}
    if not (names or strings) or not SKILLS_JSONL.exists():
        return 0
    recs = [
        json.loads(ln)
        for ln in SKILLS_JSONL.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    changed = 0
    for rec in recs:
        if names.get(rec.get("slug")):
            rec["name"] = names[rec["slug"]]
            changed += 1
        for key in ("description", "type_line"):
            if rec.get(key) in strings:
                rec[key] = strings[rec[key]]
                changed += 1
    SKILLS_JSONL.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n",
        encoding="utf-8",
    )
    return changed


def load_patch() -> dict:
    if not PATCH_FILE.exists():
        return {}
    return json.loads(PATCH_FILE.read_text(encoding="utf-8"))


def apply_patch(items: list[dict]) -> list[dict]:
    """按 0.4 官方补丁说明覆盖传奇装备的名称/基底/需求等级/词缀。"""
    patch = load_patch()
    if not patch:
        return items
    applied = 0
    for it in items:
        entry = patch.get(it.get("slug", ""))
        if not entry:
            continue
        applied += 1
        if entry.get("name"):
            it["name"] = entry["name"]
        if entry.get("base_type"):
            it["base_type"] = entry["base_type"]
        if entry.get("req_level") is not None:
            it["req_level"] = entry["req_level"]
        if entry.get("explicit_mods") is not None:
            it["explicit_mods"] = list(entry["explicit_mods"])
        mods = it.get("explicit_mods") or []
        for frag in entry.get("remove") or []:
            mods = [m for m in mods if frag not in m]
        for old, new in entry.get("replace") or []:
            mods = [(new if old in m else m) for m in mods]
        for line in entry.get("add") or []:
            if line not in mods:
                mods.append(line)
        if mods:
            it["explicit_mods"] = mods
        cult = list(it.get("cultivated_mods") or [])
        for frag in entry.get("cultivated_remove") or []:
            cult = [m for m in cult if frag not in m]
        for old, new in entry.get("cultivated_replace") or []:
            cult = [(new if old in m else m) for m in cult]
        for line in entry.get("cultivated_add") or []:
            if line not in cult:
                cult.append(line)
        if cult or entry.get("cultivated_add") or entry.get("cultivated_remove"):
            it["cultivated_mods"] = cult
        if entry.get("note"):
            it["patch_note"] = entry["note"]
        if entry.get("drop_note"):
            it["drop_note"] = entry["drop_note"]
    if applied:
        print(f"已套用 0.4 传奇补丁：{applied} 件")
    return items


def cmd_build(use_patch: bool = False):
    if not CACHE_FILE.exists():
        raise FileNotFoundError(f"请先运行 fetch：{CACHE_FILE}")
    page_html = CACHE_FILE.read_text(encoding="utf-8")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    # 保留已有明细字段（english_name / flavour_text / detailed_properties / granted_skills / keywords_used）
    old_by_slug: dict[str, dict] = {}
    if JSONL_PATH.exists():
        for ln in JSONL_PATH.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                r = json.loads(ln)
                old_by_slug[r["slug"]] = r
    items = apply_overlay(parse_all(page_html))
    if use_patch:
        items = apply_patch(items)
    for it in items:
        old = old_by_slug.get(it["slug"])
        if old:
            for k in ("english_name", "flavour_text", "detailed_properties", "granted_skills", "keywords_used", "affinity_mods"):
                if k in old and k not in it:
                    it[k] = old[k]

    img_ok = _mark_images(items)
    _write_jsonl(items)
    _write_markdown(items)
    _write_readme(items, img_ok)
    _apply_skill_overlay()
    print(f"构建完成：{len(items)} 件传奇装备，图片就绪 {img_ok} 张 -> {OUT_DIR}")


def cmd_overlay():
    """对已构建的 JSONL 补应用中文译制表（联网抓取后再跑一次即可保持中文）。"""
    if not JSONL_PATH.exists():
        raise FileNotFoundError(f"请先运行 build：{JSONL_PATH}")
    items = [
        json.loads(ln)
        for ln in JSONL_PATH.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    before = {it["slug"]: it["name"] for it in items}
    items = apply_patch(apply_overlay(items))
    renamed = sum(1 for it in items if before.get(it["slug"]) != it["name"])

    img_ok = _mark_images(items)
    _write_jsonl(items)
    _write_markdown(items)
    _write_readme(items, img_ok)
    touched = _apply_skill_overlay()
    print(f"已应用中文译制表：改名 {renamed} 件，共 {len(items)} 件（技能库同步 {touched} 处）-> {JSONL_PATH}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "fetch":
        cmd_fetch()
    elif cmd == "build":
        cmd_build(use_patch="--apply-patch" in sys.argv[2:])
    elif cmd == "overlay":
        cmd_overlay()
    else:
        print(__doc__)
