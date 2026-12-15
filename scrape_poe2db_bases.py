#!/usr/bin/env python3
"""
PoE2 全量装备底材爬虫（零第三方依赖，Python 3.9+ 标准库）
数据来源：https://poe2db.tw/cn/Items 导航下的全部装备底材分类（运行时自动发现）
输出：
  - output/bases/poe2_bases.jsonl
  - output/bases/images/（底材图标）
  - output/bases/md/<分类>.md
  - output/bases/README.md
"""
from __future__ import annotations

import collections
import concurrent.futures
import html as html_lib
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
CACHE_DIR = ROOT / "cache" / "bases"
OUT_DIR = ROOT / "output" / "bases"
MD_DIR = OUT_DIR / "md"
IMAGE_DIR = OUT_DIR / "images"
JSONL_PATH = OUT_DIR / "poe2_bases.jsonl"
OVERLAY_FILE = OUT_DIR / "cn_overlay.json"

BASE_URL = "https://poe2db.tw/cn"
INDEX_URL = BASE_URL + "/Items"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

# /cn/Items 导航里的分组名 -> 数据里的 group 字段（其余分组如通货/引路石/遗物不属于装备底材）
GROUP_MAP = {
    "单手武器": "单手武器",
    "双手武器": "双手武器",
    "副手": "副手",
    "护甲": "护甲",
    "饰品": "饰品",
    "Belt": "腰带",
    "药剂": "药剂",
    "珠宝": "珠宝",
}
# 导航已不再单列盾牌（原「盾牌」总页改成类型指引页），但三个盾牌子类页仍提供完整底材
EXTRA_CATEGORIES: list[tuple[str, str, str]] = [
    ("副手", "Tower_Shields", "塔盾"),
    ("副手", "Targes", "圆盾"),
    ("副手", "Crest_Shields", "纹章盾"),
]

# 内置兜底列表（导航抓取失败时使用；正常流程由 discover_categories() 动态发现）
BASE_CATEGORIES: list[tuple[str, str, str]] = [
    # (大类, 英文 slug, 中文分类名)
    # 单手武器
    ("单手武器", "Claws", "爪类"),
    ("单手武器", "Daggers", "匕首"),
    ("单手武器", "Wands", "法杖"),
    ("单手武器", "One_Hand_Swords", "单手剑"),
    ("单手武器", "One_Hand_Axes", "单手斧"),
    ("单手武器", "One_Hand_Maces", "单手锤"),
    ("单手武器", "Sceptres", "权杖"),
    ("单手武器", "Spears", "战矛"),
    ("单手武器", "Flails", "连枷"),
    # 双手武器
    ("双手武器", "Bows", "弓类"),
    ("双手武器", "Staves", "长杖"),
    ("双手武器", "Two_Hand_Swords", "双手剑"),
    ("双手武器", "Two_Hand_Axes", "双手斧"),
    ("双手武器", "Two_Hand_Maces", "双手锤"),
    ("双手武器", "Quarterstaves", "节杖"),
    ("双手武器", "Crossbows", "战弩"),
    ("双手武器", "Traps", "陷阱"),
    ("双手武器", "Talismans", "魔符"),
    # 副手
    ("副手", "Quivers", "箭袋"),
    ("副手", "Tower_Shields", "塔盾"),
    ("副手", "Targes", "圆盾"),
    ("副手", "Crest_Shields", "纹章盾"),
    ("副手", "Bucklers", "轻盾"),
    ("副手", "Foci", "法器"),
    # 护甲
    ("护甲", "Gloves", "手套"),
    ("护甲", "Boots", "鞋子"),
    ("护甲", "Body_Armours", "护甲"),
    ("护甲", "Helmets", "头盔"),
    # 饰品与腰带
    ("饰品", "Amulets", "项链"),
    ("饰品", "Rings", "戒指"),
    ("腰带", "Belts", "腰带"),
    # 药剂与咒符
    ("药剂", "Life_Flasks", "生命药剂"),
    ("药剂", "Mana_Flasks", "魔力药剂"),
    ("药剂", "Charms", "咒符"),
    # 珠宝
    ("珠宝", "Jewels", "珠宝"),
]


def fetch_page(slug: str, force: bool = False) -> str:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE_DIR / f"{slug}.html"
    if cache_file.exists() and not force:
        return cache_file.read_text(encoding="utf-8", errors="ignore")

    url = f"{BASE_URL}/{slug}"
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=25) as resp:
                text = resp.read().decode("utf-8", errors="ignore")
            cache_file.write_text(text, encoding="utf-8")
            return text
        except Exception as e:
            last_err = e
            time.sleep(1.0 + attempt)
    raise RuntimeError(f"抓取失败 {url}: {last_err}")


def discover_categories(force: bool = False) -> list[tuple[str, str, str]]:
    """从 /cn/Items 导航动态发现全部装备底材分类，并补上导航未列出的盾牌子类。"""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE_DIR / "_Items.html"
    html = ""
    try:
        if cache_file.exists() and not force:
            html = cache_file.read_text(encoding="utf-8", errors="ignore")
        else:
            req = urllib.request.Request(INDEX_URL, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=25) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
            cache_file.write_text(html, encoding="utf-8")
    except Exception as e:
        print(f"  [导航] 抓取失败，回退内置列表：{e}")
        return list(BASE_CATEGORIES)

    cats: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for block in re.findall(r'<div class="py-1 itemList"><ul>(.*?)</ul>', html, re.S):
        m = re.search(r'<span class="disabled">([^<]+)</span>', block)
        if not m:
            continue
        group = GROUP_MAP.get(m.group(1).strip())
        if not group:
            continue
        for href, label in re.findall(r'<a\b[^>]*href="([^"]+)"[^>]*>([^<]+)</a>', block):
            slug = href.rsplit("/", 1)[-1]
            name = html_lib.unescape(label).strip()
            if not name or not slug or slug in seen:
                continue
            if slug in ("Flasks", "Gem", "Spirit_Gems"):  # 总览页 / 技能宝石不是装备底材
                continue
            seen.add(slug)
            cats.append((group, slug, name))
    if not cats:
        return list(BASE_CATEGORIES)

    for entry in EXTRA_CATEGORIES:
        if entry[1] not in seen:
            seen.add(entry[1])
            cats.append(entry)
    return cats


def image_file_for(url: str) -> str:
    """把 CDN 图片地址压平成 output/bases/images/ 下的文件名。"""
    if not url:
        return ""
    path = urllib.parse.urlparse(url).path
    low = path.lower()
    marker = "/2ditems/"
    idx = low.find(marker)
    rel = path[idx + len(marker):] if idx >= 0 else path.rsplit("/", 1)[-1]
    flat = rel.strip("/").replace("/", "_")
    if "." not in flat.rsplit("_", 1)[-1]:
        flat += ".webp"
    return f"output/bases/images/{flat}"


def download_images(items: list[dict[str, Any]], force: bool = False) -> tuple[int, int]:
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    tasks: dict[str, str] = {}
    for it in items:
        if it.get("image_url") and it.get("image_file"):
            tasks[it["image_file"]] = it["image_url"]

    def one(fname: str, url: str) -> str:
        dest = ROOT / fname
        if dest.exists() and dest.stat().st_size > 100 and not force:
            return "cached"
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=25) as resp:
                dest.write_bytes(resp.read())
            return "ok"
        except Exception:
            return "fail"

    ok = cached = failed = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        for status in ex.map(lambda kv: one(*kv), tasks.items()):
            if status == "ok":
                ok += 1
            elif status == "cached":
                cached += 1
            else:
                failed += 1
    print(f"  [图标] 共 {len(tasks)} 张：新下载 {ok}、已缓存 {cached}、失败 {failed}")
    return ok, failed


def load_overlay() -> dict:
    if not OVERLAY_FILE.exists():
        return {}
    return json.loads(OVERLAY_FILE.read_text(encoding="utf-8"))


def apply_overlay(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """补齐 /cn/ 缺失的中文底材名，并剔除 DNT 开发占位条目。"""
    overlay = load_overlay()
    names = overlay.get("names") or {}
    drops = set(overlay.get("drop_slugs") or [])
    out: list[dict[str, Any]] = []
    for it in items:
        if it["slug"] in drops or it["name"].startswith("[DNT") or it["slug"].startswith("DNT"):
            continue
        if names.get(it["slug"]) and not re.search(r"[\u4e00-\u9fff]", it.get("name") or ""):
            it["name"] = names[it["slug"]]
        out.append(it)
    return out


def strip_tags(s: str) -> str:
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = html_lib.unescape(s)
    # 合并多余空格但保留换行
    lines = [re.sub(r"[ \t\r]+", " ", ln).strip() for ln in s.splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()


def extract_tab_pane(page_html: str, tab_id: str) -> str:
    """按 <div> 嵌套深度精确截取指定 id 的 tab-pane HTML。"""
    marker = f'id="{tab_id}"'
    pos = page_html.find(marker)
    if pos == -1:
        return ""
    start = page_html.rfind("<div", 0, pos)
    if start == -1:
        return ""

    depth = 0
    for m in re.finditer(r"<div\b|</div>", page_html[start:], flags=re.I):
        if m.group(0).lower().startswith("<div"):
            depth += 1
        else:
            depth -= 1
            if depth == 0:
                return page_html[start : start + m.end()]
    return page_html[start:]


def find_base_items_pane(page_html: str, cat_name: str) -> tuple[str, str]:
    """定位页面中的底材物品 tab-pane（如 #弓类物品、#护甲物品 等）。"""
    tabs = re.findall(r'data-bs-toggle="tab"[^>]*href="#([^"]+)"[^>]*>([^<]+)<', page_html)
    # 1. 优先匹配包含 "物品" 且不含 "传奇" 的 tab
    for tid, tname in tabs:
        if "物品" in tname and "传奇" not in tname:
            pane = extract_tab_pane(page_html, tid)
            if pane:
                return tid, pane
    # 2. 兜底匹配 id="<cat_name>物品"
    guess_id = f"{cat_name}物品"
    pane = extract_tab_pane(page_html, guess_id)
    if pane:
        return guess_id, pane
    return "", ""


def split_col_cards(pane_html: str) -> list[str]:
    """切分 <div class="col"><div class="d-flex border-top rounded">... 卡片块。"""
    cards: list[str] = []
    pattern = re.compile(r'<div class="col"><div class="d-flex border-top rounded">')
    for m in pattern.finditer(pane_html):
        start = m.start()
        depth = 0
        end = start
        for tm in re.finditer(r"<div\b|</div>", pane_html[start:], flags=re.I):
            if tm.group(0).lower().startswith("<div"):
                depth += 1
            else:
                depth -= 1
                if depth == 0:
                    end = start + tm.end()
                    break
        if end > start:
            cards.append(pane_html[start:end])
    return cards


def parse_requirements(req_text: str) -> dict[str, int | None]:
    out: dict[str, int | None] = {"req_level": None, "req_str": None, "req_dex": None, "req_int": None}
    if not req_text:
        return out
    m_lv = re.search(r"等级\s*(\d+)", req_text)
    if m_lv:
        out["req_level"] = int(m_lv.group(1))
    m_str = re.search(r"(\d+)\s*力量", req_text)
    if m_str:
        out["req_str"] = int(m_str.group(1))
    m_dex = re.search(r"(\d+)\s*敏捷", req_text)
    if m_dex:
        out["req_dex"] = int(m_dex.group(1))
    m_int = re.search(r"(\d+)\s*智慧", req_text)
    if m_int:
        out["req_int"] = int(m_int.group(1))
    return out


def parse_base_card(card_html: str, group: str, cat_slug: str, cat_name: str) -> dict[str, Any] | None:
    # 必须包含 whiteitem 链接
    a_matches = list(re.finditer(
        r'<a\s+class="whiteitem\s*([^"]*)"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
        card_html,
        flags=re.S,
    ))
    if not a_matches:
        return None

    item_class = a_matches[0].group(1).strip()
    href = a_matches[0].group(2).strip()
    slug = href.split("/")[-1]

    # 取非图片锚点的中文名
    name = ""
    for am in a_matches:
        txt = strip_tags(am.group(3))
        if txt:
            name = txt
            if not item_class:
                item_class = am.group(1).strip()
            break
    if not name:
        return None

    # 图片 URL
    img_m = re.search(r'<img[^>]+src="([^"]+)"', card_html)
    image_url = img_m.group(1).strip() if img_m else ""

    # hover 链接
    hover_m = re.search(r'data-hover="([^"]+)"', card_html)
    hover_url = hover_m.group(1).strip() if hover_m else ""

    # 抽取各类字段 div
    def extract_divs(cls_name: str) -> list[str]:
        res: list[str] = []
        for dm in re.finditer(rf'<div\s+class="[^"]*\b{cls_name}\b[^"]*"[^>]*>(.*?)</div>', card_html, flags=re.S):
            t = strip_tags(dm.group(1))
            if t:
                res.append(t)
        return res

    properties = extract_divs("property")
    req_list = extract_divs("requirements")
    requirements = " ".join(req_list).strip()
    implicits = extract_divs("implicitMod")
    explicits = extract_divs("explicitMod")
    descriptions = extract_divs("descrText")

    # 解析自带技能（如法杖/长杖/权杖的 获得技能: xxx）
    granted_skills: list[str] = []
    for imp in implicits:
        sm = re.search(r"获得技能[:：]\s*(.+)", imp)
        if sm:
            granted_skills.append(sm.group(1).strip())

    # 尝试解析常见数值（护甲/闪避/护盾/物伤/暴击/攻速/格挡）
    stats_parsed: dict[str, Any] = {}
    for prop in properties:
        if "：" in prop or ":" in prop:
            k, v = re.split(r"[:：]", prop, maxsplit=1)
            stats_parsed[k.strip()] = v.strip()

    req_parsed = parse_requirements(requirements)

    return {
        "name": name,
        "name_en": slug.replace("_", " "),
        "slug": slug,
        "group": group,
        "category": cat_name,
        "category_slug": cat_slug,
        "item_class": item_class,
        "url": f"{BASE_URL}/{slug}",
        "image_url": image_url,
        "image_file": image_file_for(image_url),
        "hover_url": hover_url,
        "properties": properties,
        "stats": stats_parsed,
        "requirements": requirements,
        **req_parsed,
        "implicits": implicits,
        "explicits": explicits,
        "descriptions": descriptions,
        "granted_skills": granted_skills,
    }


def scrape_category(entry: tuple[str, str, str], force: bool = False) -> tuple[str, str, str, list[dict[str, Any]], str]:
    group, cat_slug, cat_name = entry
    try:
        page_html = fetch_page(cat_slug, force=force)
        tab_id, pane_html = find_base_items_pane(page_html, cat_name)
        if not pane_html:
            return group, cat_slug, cat_name, [], "no_items_tab"
        cards = split_col_cards(pane_html)
        items: list[dict[str, Any]] = []
        seen_slugs: set[str] = set()
        for card in cards:
            parsed = parse_base_card(card, group, cat_slug, cat_name)
            if parsed and parsed["slug"] not in seen_slugs:
                seen_slugs.add(parsed["slug"])
                items.append(parsed)
        return group, cat_slug, cat_name, items, tab_id
    except Exception as e:
        return group, cat_slug, cat_name, [], f"ERROR: {e}"


def write_markdown(all_items: list[dict[str, Any]], stats: list[tuple[str, str, str, int, str]]) -> None:
    MD_DIR.mkdir(parents=True, exist_ok=True)
    written: set[str] = set()
    by_cat: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for it in all_items:
        key = (it["group"], it["category_slug"], it["category"])
        by_cat.setdefault(key, []).append(it)

    for (group, cat_slug, cat_name), items in by_cat.items():
        # 按需求等级升序排列
        items_sorted = sorted(items, key=lambda x: (x.get("req_level") or 0, x["name"]))
        lines = [
            f"# PoE2 底材图鉴：{cat_name}（{group}）",
            "",
            f"- 共 `{len(items_sorted)}` 件底材 | 来源：`{BASE_URL}/{cat_slug}`",
            "",
            "| 底材名 | 英文名 | 等级需求 | 基础属性 | 固有词缀 / 自带技能 |",
            "| :--- | :--- | :---: | :--- | :--- |",
        ]
        for it in items_sorted:
            lv = str(it["req_level"]) if it.get("req_level") is not None else "-"
            props = "；".join(it["properties"]).replace("|", "\\|") if it["properties"] else "-"
            imps_all = it["implicits"] + it["explicits"] + it["descriptions"]
            imps = "；".join(imps_all).replace("|", "\\|").replace("\n", " ") if imps_all else "-"
            lines.append(f"| {it['name']} | {it['name_en']} | {lv} | {props} | {imps} |")
        fname = f"{cat_slug}_{cat_name}.md"
        written.add(fname)
        (MD_DIR / fname).write_text("\n".join(lines) + "\n", encoding="utf-8")

    # 清理已下架分类残留的 Markdown
    for stale in MD_DIR.glob("*.md"):
        if stale.name not in written:
            stale.unlink()

    # 汇总 README
    readme = [
        "# PoE2 全量装备底材数据库",
        "",
        f"- 总计底材：**{len(all_items)}** 件，覆盖 **{sum(1 for s in stats if s[3] > 0)}** 个有效分类",
        f"- 结构化 JSONL：`output/bases/poe2_bases.jsonl`",
        f"- 分类 Markdown：`output/bases/md/`",
        "",
        "| 大类 | 分类 | Slug | 底材数 | 状态 |",
        "| :--- | :--- | :--- | :---: | :--- |",
    ]
    for group, cat_slug, cat_name, cnt, note in stats:
        readme.append(f"| {group} | {cat_name} | `{cat_slug}` | {cnt} | {note} |")
    (OUT_DIR / "README.md").write_text("\n".join(readme) + "\n", encoding="utf-8")


def main() -> None:
    force = "--force" in sys.argv
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    all_items: list[dict[str, Any]] = []
    stats: list[tuple[str, str, str, int, str]] = []

    categories = discover_categories(force=force)
    print(f"开始并发抓取 {len(categories)} 个 PoE2 底材分类（force={force}）...")
    notes: dict[str, str] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(scrape_category, entry, force) for entry in categories]
        for fut in futs:
            group, cat_slug, cat_name, items, note = fut.result()
            notes[cat_slug] = note
            all_items.extend(items)

    raw_count = len(all_items)
    all_items = apply_overlay(all_items)
    counts = collections.Counter(it["category_slug"] for it in all_items)
    for group, cat_slug, cat_name in categories:
        stats.append((group, cat_slug, cat_name, counts.get(cat_slug, 0), notes.get(cat_slug, "")))
        print(f"  [{group:4s}] {cat_name:6s} ({cat_slug:16s}): {counts.get(cat_slug, 0):3d} 件  ({notes.get(cat_slug, '')})")
    if raw_count != len(all_items):
        print(f"  [译制表] 剔除 DNT/占位条目 {raw_count - len(all_items)} 件")

    download_images(all_items, force=force)

    with JSONL_PATH.open("w", encoding="utf-8") as f:
        for it in all_items:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")

    write_markdown(all_items, stats)
    dt = time.time() - t0
    print(f"\n完成！共抓取 {len(all_items)} 件底材，耗时 {dt:.1f}s")
    print(f"JSONL: {JSONL_PATH}")
    print(f"总览:  {OUT_DIR / 'README.md'}")


if __name__ == "__main__":
    main()
