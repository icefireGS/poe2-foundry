#!/usr/bin/env python3
"""
PoE2 Foundry 英文离线数据库全量抓取与构建脚本（零第三方依赖，Python 3.9+ 标准库）。

数据来源：
  - 天赋树 & 升华：直接基于本地官方英文 raw_tree_ggg.json + 中文图结构几何坐标离线生成（0 网络请求）
  - 其余 9 类数据：并发抓取 https://poe2db.tw/us/ 并输出到 output/en/（100% 复用现有 output/*/images 与 icons）

用法:
  python3 scrape_poe2db_en.py                  # 全量构建（默认跳过已缓存页面）
  python3 scrape_poe2db_en.py tree mods        # 仅构建指定模块
  python3 scrape_poe2db_en.py --force          # 强制重新拉取页面
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import html as html_lib
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from collections import OrderedDict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
BASE = "https://poe2db.tw"
BASE_US = BASE + "/us"

CACHE = ROOT / "cache" / "en"
PAGES_CACHE = CACHE / "pages"
HOVER_CACHE = CACHE / "hover"
GEM_PAGES_CACHE = CACHE / "gem_pages"

OUT_ZH = ROOT / "output"
OUT_EN = ROOT / "output" / "en"

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
HEADERS = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}
TRAILING_ENGINE_RE = re.compile(r"\[\s*-?\d+\s*\]$")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def clean_inline(s: str | None) -> str:
    if not s:
        return ""
    s = re.sub(r"<br\s*/?>", " / ", str(s), flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = html_lib.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def clean_multiline(s: str | None) -> str:
    if not s:
        return ""
    s = re.sub(r"<br\s*/?>", "\n", str(s), flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = html_lib.unescape(s)
    lines = [re.sub(r"[ \t\r]+", " ", ln).strip() for ln in s.splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()


def clean_ggg_brackets(s: str) -> str:
    """Clean GGG passive stat markup like '[Hit|Hits]' or '[Critical]' -> 'Hits' / 'Critical'."""
    def _repl(m: re.Match) -> str:
        inner = m.group(1)
        return inner.split("|", 1)[1] if "|" in inner else inner
    return re.sub(r"\[([^\[\]]+)\]", _repl, s)


def strip_cn_paren(s: str) -> str:
    """Convert 'Deadeye(锐眼)' -> 'Deadeye'."""
    if not s:
        return ""
    m = re.match(r"^([^(]+?)\s*\([^)]*[\u4e00-\u9fff][^)]*\)\s*$", s.strip())
    return m.group(1).strip() if m else s.strip()


def safe_filename(s: str) -> str:
    s = urllib.parse.unquote(s)
    return re.sub(r'[\\/:*?"<>|\s]+', "_", s).strip("_") or "unknown"


def to_int(v: Any) -> Any:
    try:
        return int(v)
    except (TypeError, ValueError):
        return v


def http_get_cached(url: str, dest: Path, force: bool = False, min_size: int = 200, referer: str = BASE_US) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not force and dest.exists() and dest.stat().st_size >= min_size:
        return dest.read_text(encoding="utf-8", errors="ignore")
    req = urllib.request.Request(url, headers={**HEADERS, "Referer": referer})
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read()
            dest.write_bytes(data)
            return data.decode("utf-8", errors="ignore")
        except Exception as e:
            last_err = e
            time.sleep(0.8 * (attempt + 1))
    raise RuntimeError(f"GET {url} failed: {last_err}")


def split_tabs(page_html: str) -> dict[str, str]:
    starts = [(m.start(), m.group(1)) for m in re.finditer(r'<div id="([^"]+)" class="tab-pane', page_html)]
    res: dict[str, str] = {}
    for idx, (st, tid) in enumerate(starts):
        ed = starts[idx + 1][0] if idx + 1 < len(starts) else len(page_html)
        res[tid] = page_html[st:ed]
    return res


def extract_tab_pane(page_html: str, tab_id: str) -> str:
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


def split_col_cards(pane_html: str) -> list[str]:
    cards: list[str] = []
    pat = re.compile(r'<div class="col"><div class="d-flex border-top rounded">')
    for m in pat.finditer(pane_html):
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


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# 1. Passive Tree & Ascendancies (offline from raw_tree_ggg.json)
# ---------------------------------------------------------------------------
NODE_TYPE_MAP = {
    "核心大点": "Keystone",
    "大点": "Notable",
    "小点": "Small",
    "珠宝插槽": "Jewel Socket",
    "职业起点": "Class Start",
    "升华起点": "Ascendancy Start",
    "升华天赋": "Ascendancy",
    "升华大点": "Ascendancy Notable",
    "升华小点": "Ascendancy Small",
}


def build_tree_and_ascendancies() -> None:
    print("[1/9] Building English passive tree & ascendancies (offline)...")
    zh_graph_path = OUT_ZH / "passive_tree" / "poe2_passive_graph.json"
    ggg_path = OUT_ZH / "passive_tree" / "raw_tree_ggg.json"
    zh_asc_path = OUT_ZH / "ascendancies" / "poe2_ascendancies.jsonl"

    zh_graph = json.loads(zh_graph_path.read_text(encoding="utf-8"))
    ggg = json.loads(ggg_path.read_text(encoding="utf-8"))
    ggg_nodes: dict[str, dict] = ggg.get("nodes", {})

    en_nodes: dict[str, dict] = {}
    en_passives_rows: list[dict] = []

    for nid, n in zh_graph.get("nodes", {}).items():
        gn = ggg_nodes.get(nid) or ggg_nodes.get(str(nid)) or {}
        raw_name = gn.get("name") or strip_cn_paren(n.get("name", ""))
        raw_stats = gn.get("stats")
        if raw_stats is not None:
            stats = [clean_ggg_brackets(str(s)).strip() for s in raw_stats if str(s).strip()]
        else:
            stats = [clean_ggg_brackets(str(s)).strip() for s in (n.get("stats") or []) if str(s).strip()]
        flavour = gn.get("flavourText") or n.get("flavour_text") or []
        if isinstance(flavour, str):
            flavour = [flavour]
        ntype = NODE_TYPE_MAP.get(n.get("node_type", ""), n.get("node_type", ""))
        asc = strip_cn_paren(n.get("ascendancy", ""))
        en_node = dict(n)
        en_node["name"] = raw_name
        en_node["node_type"] = ntype
        en_node["ascendancy"] = asc
        en_node["stats"] = stats
        en_node["flavour_text"] = flavour
        en_nodes[nid] = en_node
        en_passives_rows.append(en_node)

    # Clean class_starts / class_groups / ascendancy_starts to pure English
    en_class_starts: dict[str, str] = {}
    for k, v in zh_graph.get("class_starts", {}).items():
        if not re.search(r"[\u4e00-\u9fff]", k):
            en_class_starts[k] = v

    en_class_groups = []
    for cg in zh_graph.get("class_groups", []):
        en_cg = {
            "start": cg["start"],
            "names": [strip_cn_paren(nm) for nm in cg.get("names", [])],
            "ascendancies": [
                {
                    "id": a["id"],
                    "name": strip_cn_paren(a["name"]),
                    "start": a["start"],
                }
                for a in cg.get("ascendancies", [])
            ],
        }
        en_class_groups.append(en_cg)

    en_asc_starts = {strip_cn_paren(k): v for k, v in zh_graph.get("ascendancy_starts", {}).items()}

    en_graph = {
        "meta": dict(zh_graph.get("meta", {}), lang="en"),
        "class_starts": en_class_starts,
        "class_groups": en_class_groups,
        "ascendancy_starts": en_asc_starts,
        "points": zh_graph.get("points", {}),
        "constants": zh_graph.get("constants", {}),
        "group_centers": zh_graph.get("group_centers", {}),
        "nodes": en_nodes,
        "edges": zh_graph.get("edges", []),
    }

    pt_dir = OUT_EN / "passive_tree"
    pt_dir.mkdir(parents=True, exist_ok=True)
    (pt_dir / "poe2_passive_graph.json").write_text(
        json.dumps(en_graph, ensure_ascii=False), encoding="utf-8"
    )
    write_jsonl(pt_dir / "poe2_passives.jsonl", en_passives_rows)
    print(f"  -> passive_tree: {len(en_passives_rows)} nodes")

    # Ascendancies
    en_ascs = []
    if zh_asc_path.exists():
        for line in zh_asc_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            a = json.loads(line)
            en_a = dict(a)
            en_a["base_class"] = a.get("base_class_slug") or strip_cn_paren(a.get("base_class", ""))
            en_a["name"] = a.get("english_name") or strip_cn_paren(a.get("name", ""))
            en_a["page_name"] = en_a["name"]
            en_a["tree_name"] = strip_cn_paren(a.get("tree_name", "")) or en_a["name"]
            en_a["url"] = f"{BASE_US}/{a.get('slug', '')}"
            # Rebuild ascendancy nodes with English text from en_nodes
            new_nodes = []
            for nd in a.get("nodes") or []:
                nid = str(nd.get("id", ""))
                ref = en_nodes.get(nid)
                if ref:
                    n_copy = dict(nd)
                    n_copy["name"] = ref["name"]
                    n_copy["stats"] = ref["stats"]
                    n_copy["node_type"] = ref["node_type"]
                    new_nodes.append(n_copy)
                else:
                    n_copy = dict(nd)
                    n_copy["name"] = strip_cn_paren(nd.get("name", ""))
                    n_copy["node_type"] = NODE_TYPE_MAP.get(nd.get("node_type", ""), nd.get("node_type", ""))
                    new_nodes.append(n_copy)
            en_a["nodes"] = new_nodes
            en_ascs.append(en_a)
    write_jsonl(OUT_EN / "ascendancies" / "poe2_ascendancies.jsonl", en_ascs)
    print(f"  -> ascendancies: {len(en_ascs)} classes")


# ---------------------------------------------------------------------------
# 2. Mods
# ---------------------------------------------------------------------------
MODS_INCLUDE_GROUPS = {
    "One Handed Weapons", "Two Handed Weapons", "Jewellery", "Belt",
    "Gloves", "Boots", "Body Armours", "Helmets", "Off-hand",
    "Jewels", "Flasks", "Relics", "Tablet", "Waystones",
}
MODS_GROUP_RENAME = {"Belt": "Jewellery"}
GEN_TYPE_EN = {"1": "Prefix", "2": "Suffix", "3": "Unique", "5": "Corrupted", "6": "Enchant"}
EQUAL_WEIGHT_SLUGS = {"Life_Flasks", "Mana_Flasks", "Charms"}


def extract_modsview(page: str) -> dict | None:
    key = "new ModsView("
    i = page.find(key)
    if i < 0:
        return None
    obj, _ = json.JSONDecoder().raw_decode(page[i + len(key):])
    return obj


def build_mods(force: bool = False) -> None:
    print("[2/9] Fetching & building English modifiers...")
    index_html = http_get_cached(f"{BASE_US}/Modifiers", CACHE / "Modifiers.html", force=force)
    cats: list[tuple[str, str, str]] = []
    seen_slugs: set[str] = set()
    for block in re.findall(r'<div class="py-1 itemList"><ul>(.*?)</ul>', index_html, re.S):
        m = re.search(r'<span class="disabled">([^<]+)</span>', block)
        if not m:
            continue
        group = m.group(1).strip()
        if group not in MODS_INCLUDE_GROUPS:
            continue
        group = MODS_GROUP_RENAME.get(group, group)
        for href, label in re.findall(r'<a\s+href="([^"]+)"[^>]*>([^<]+)</a>', block):
            slug = href.split("#", 1)[0].rsplit("/", 1)[-1]
            if slug and slug not in seen_slugs:
                seen_slugs.add(slug)
                cats.append((group, html_lib.unescape(label).strip(), slug))

    def _fetch_one(item: tuple[str, str, str]) -> tuple[tuple[str, str, str], str]:
        slug = item[2]
        txt = http_get_cached(f"{BASE_US}/{slug}", PAGES_CACHE / f"{slug}.html", force=force, min_size=5000)
        return item, txt

    pages: dict[str, str] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        for item, txt in ex.map(_fetch_one, cats):
            pages[item[2]] = txt

    all_records: list[dict] = []
    for group, label, slug in cats:
        obj = extract_modsview(pages.get(slug, ""))
        if not obj:
            continue
        config = obj.get("config", {})
        for src_key, mods in obj.items():
            if src_key in ("baseitem", "config", "gen", "opt"):
                continue
            if not isinstance(mods, list) or not mods or not isinstance(mods[0], dict):
                continue
            src_title = clean_inline(config.get(src_key, {}).get("title", src_key))
            seen: dict[tuple, dict] = {}
            for m in mods:
                gen_id = str(m.get("ModGenerationTypeID", ""))
                name = clean_inline(m.get("Name"))
                code = m.get("Code")
                if src_key in ("corrupted", "corruption_upgrade") and re.fullmatch(r"[A-Za-z0-9_]+", name):
                    code, name = name, ""
                weight = to_int(m.get("DropChance"))
                if not isinstance(weight, (int, float)):
                    weight = 0
                if slug in EQUAL_WEIGHT_SLUGS and src_key == "normal":
                    weight = 1
                rec = OrderedDict(
                    category_group=group,
                    category=label,
                    category_slug=slug,
                    source=src_title,
                    source_key=src_key,
                    affix_type=GEN_TYPE_EN.get(gen_id) if gen_id in ("1", "2") else src_title,
                    name=name,
                    level=to_int(m.get("Level")),
                    text=clean_inline(m.get("str")) or "(No mod text)",
                    mod_family=list(m.get("ModFamilyList") or []),
                    weight=weight,
                    tags=[clean_inline(t) for t in (m.get("mod_no") or [])],
                    url=f"{BASE_US}/{slug}#ModifiersCalc",
                )
                if code:
                    rec["code"] = code
                if m.get("reqlvl") not in (None, ""):
                    rec["essence_req_level"] = to_int(m.get("reqlvl"))
                key = (rec["affix_type"], rec["name"], rec["level"], rec["text"])
                if key in seen:
                    old = seen[key]
                    for fam in rec["mod_family"]:
                        if fam not in old["mod_family"]:
                            old["mod_family"].append(fam)
                    continue
                seen[key] = rec
                all_records.append(rec)

    write_jsonl(OUT_EN / "poe2_mods.jsonl", all_records)
    print(f"  -> mods: {len(all_records)} records across {len(cats)} categories")


# ---------------------------------------------------------------------------
# 3. Uniques
# ---------------------------------------------------------------------------
UNIQUE_TABS_EN = [
    ("WeaponUnique", "Weapon Uniques"),
    ("ArmourUnique", "Armour Uniques"),
    ("OtherUnique", "Other Uniques"),
]


def build_uniques(force: bool = False) -> None:
    print("[3/9] Building English uniques...")
    page_html = http_get_cached(f"{BASE_US}/Unique_item", CACHE / "Unique_item.html", force=force)
    tabs = split_tabs(page_html)

    # Reuse image_file from Chinese uniques by slug to guarantee exact local image path match
    zh_img_map: dict[str, str] = {}
    zh_u_path = OUT_ZH / "uniques" / "poe2_uniques.jsonl"
    if zh_u_path.exists():
        for ln in zh_u_path.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                u = json.loads(ln)
                if u.get("slug") and u.get("image_file"):
                    zh_img_map[u["slug"]] = u["image_file"]

    cultivated_map: dict[str, list[str]] = {}
    for card in tabs.get("CultivatedUniques", "").split('<div class="col"><div class="d-flex border-top rounded">')[1:]:
        m_href = re.search(r'href="([^"]+)"', card)
        if not m_href:
            continue
        slug = m_href.group(1).rsplit("/", 1)[-1]
        mods = [clean_inline(x) for x in re.findall(r'<div class="poe2 mutatedMod">(.*?)</div></div>', card, re.S)]
        mods = [m for m in mods if m and not TRAILING_ENGINE_RE.search(m)]
        if mods:
            cultivated_map.setdefault(slug, []).extend(mods)

    items: list[dict] = []
    seen_slugs: set[str] = set()
    for tid, tab_label in UNIQUE_TABS_EN:
        chunk = tabs.get(tid, "")
        cards = chunk.split('<div class="col"><div class="d-flex border-top rounded">')[1:]
        for idx, card in enumerate(cards):
            if idx == len(cards) - 1:
                end_pos = card.find('</div></div></div></div>')
                if end_pos > 0:
                    card = card[: end_pos + 18]
            m_img = re.search(r'<div class="flex-shrink-0">(.*?)</div>\s*<div class="flex-grow-1', card, re.S)
            left = m_img.group(1) if m_img else ""
            img_url_m = re.search(r'src="([^"]+)"', left)
            img_url = html_lib.unescape(img_url_m.group(1)) if img_url_m else ""

            right_pos = card.find('<div class="flex-grow-1')
            right = card[right_pos:] if right_pos >= 0 else card
            href_m = re.search(r'href="([^"]+)"', right) or re.search(r'href="([^"]+)"', left)
            raw_href = href_m.group(1) if href_m else ""
            slug = raw_href.rsplit("/", 1)[-1]
            if not slug or slug in seen_slugs or slug.startswith("DNT"):
                continue
            seen_slugs.add(slug)

            name_m = re.search(r'<span class="uniqueName">(.*?)</span>', right, re.S)
            if name_m:
                name = clean_inline(name_m.group(1))
            else:
                alt_m = re.search(r'<div class="UniqueItem">\s*<a[^>]*>(.*?)</a>', right, re.S)
                name = clean_inline(alt_m.group(1)) if alt_m else slug
            if "[DNT]" in name:
                continue

            base_m = re.search(r'<span class="uniqueTypeLine">(.*?)</span>', right, re.S)
            base_type = clean_inline(base_m.group(1)) if base_m else ""

            item_class = ""
            cls_m = re.search(r'</a></div>\s*<div>([^<]+)</div>', right)
            if cls_m:
                item_class = clean_inline(cls_m.group(1))

            properties = [clean_inline(x) for x in re.findall(r'<div class="property">(.*?)</div>', right, re.S)]
            properties = [p for p in properties if p]
            if not item_class and properties:
                item_class = properties[0]

            req_m = re.search(r'<div class="requirements">(.*?)</div>', right, re.S)
            requirements = clean_inline(req_m.group(1)) if req_m else ""

            implicit_mods = [
                m for m in (clean_inline(x) for x in re.findall(r'<div class="implicitMod">(.*?)</div>', right, re.S))
                if m and not TRAILING_ENGINE_RE.search(m)
            ]
            explicit_mods = [
                m for m in (clean_inline(x) for x in re.findall(r'<div class="explicitMod">(.*?)</div>', right, re.S))
                if m and not TRAILING_ENGINE_RE.search(m)
            ]
            corrupted = '<div class="corrupted">' in right

            ext = ".webp"
            if img_url:
                path_part = urllib.parse.urlparse(img_url).path
                if "." in path_part.rsplit("/", 1)[-1]:
                    ext = "." + path_part.rsplit(".", 1)[-1].lower()
            img_file = zh_img_map.get(slug) or (f"images/{safe_filename(slug)}{ext}" if img_url else "")

            items.append(OrderedDict(
                tab=tab_label,
                slug=slug,
                name=name,
                english_name=name,
                base_type=base_type,
                item_class=item_class,
                requirements=requirements,
                properties=properties,
                implicit_mods=implicit_mods,
                explicit_mods=explicit_mods,
                cultivated_mods=cultivated_map.get(slug, []),
                corrupted=corrupted,
                url=f"{BASE_US}/{slug}",
                image_url=img_url,
                image_file=img_file,
            ))

    write_jsonl(OUT_EN / "uniques" / "poe2_uniques.jsonl", items)
    print(f"  -> uniques: {len(items)} items")


# ---------------------------------------------------------------------------
# 4. Keywords
# ---------------------------------------------------------------------------
def build_keywords(force: bool = False) -> None:
    print("[4/9] Building English keywords...")
    page_html = http_get_cached(f"{BASE_US}/Keywords", CACHE / "Keywords.html", force=force)
    pattern = re.compile(
        r'<a href="([^"]+)" class="strong fontinSmallCaps">([^<]+)</a>'
        r'<div class="fontinRegular">(.*?)</div></div></div></div>',
        re.S,
    )
    merged: OrderedDict[str, dict] = OrderedDict()
    for href, raw_name, raw_body in pattern.findall(page_html):
        slug = href.rsplit("/", 1)[-1].strip()
        name = clean_inline(raw_name)
        desc = clean_multiline(raw_body)
        if not name or not desc or "[DNT]" in name or "[DNT]" in desc:
            continue
        if slug in merged:
            if len(desc) > len(merged[slug]["description"]):
                merged[slug]["description"] = desc
        else:
            aliases = [name]
            slug_sp = urllib.parse.unquote(slug).replace("_", " ")
            if slug_sp and slug_sp.lower() != name.lower():
                aliases.append(slug_sp)
            merged[slug] = OrderedDict(
                slug=slug,
                name=name,
                aliases=aliases,
                description=desc,
                url=f"{BASE_US}/{slug}",
            )
    items = list(merged.values())
    write_jsonl(OUT_EN / "keywords" / "poe2_keywords.jsonl", items)
    print(f"  -> keywords: {len(items)} entries")


# ---------------------------------------------------------------------------
# 5. Crafting
# ---------------------------------------------------------------------------
def parse_hover_detail(hover_html: str) -> dict[str, Any]:
    if not hover_html:
        return {"properties": [], "explicit_mods": [], "description": ""}

    def extract_cls(cls_name: str) -> list[str]:
        out: list[str] = []
        for m in re.finditer(rf'<div\s+class="[^"]*\b{cls_name}\b[^"]*"[^>]*>(.*?)</div>', hover_html, flags=re.S):
            t = clean_multiline(m.group(1))
            if t:
                out.append(t)
        return out

    return {
        "properties": extract_cls("property"),
        "explicit_mods": extract_cls("explicitMod"),
        "description": "\n".join(extract_cls("descrText")).strip(),
    }


def build_crafting(force: bool = False) -> None:
    print("[5/9] Building English crafting...")
    page = http_get_cached(f"{BASE_US}/Crafting", CACHE / "Crafting.html", force=force)
    s = page.find('<div id="markContent">')
    e = page.find("</div>\n    </div>\n</div>", s)
    content = page[s:e] if (s != -1 and e != -1) else page[s:]

    zh_img_map: dict[str, str] = {}
    zh_c_path = OUT_ZH / "crafting" / "poe2_crafting.jsonl"
    if zh_c_path.exists():
        for ln in zh_c_path.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                c = json.loads(ln)
                if c.get("slug") and c.get("image_file"):
                    zh_img_map[c["slug"]] = c["image_file"]

    items: list[dict[str, Any]] = []
    seen_slugs: set[str] = set()
    cur_cat = "General Crafting"

    parts = re.split(r"(<h[1-6][^>]*>.*?</h[1-6]>)", content, flags=re.S)
    for part in parts:
        hm = re.match(r"<h([1-6])[^>]*>(.*?)</h\1>", part, flags=re.S)
        if hm:
            lvl = int(hm.group(1))
            htxt = clean_inline(hm.group(2))
            if lvl >= 3 and htxt:
                cur_cat = htxt
            continue

        for tr_m in re.finditer(r"<tr>(.*?)</tr>", part, flags=re.S):
            tds = re.findall(r"<td[^>]*>(.*?)</td>", tr_m.group(1), flags=re.S)
            if len(tds) < 3:
                continue
            col_items, col_limit, col_effect = tds[0], tds[1], tds[2]
            restriction = clean_inline(col_limit)
            summary_effect = clean_inline(col_effect)
            for am in re.finditer(
                r'<a[^>]*class="([^"]*)"[^>]*data-hover="([^"]*)"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                col_items,
                flags=re.S,
            ):
                cls, hover_url, href, inner = am.group(1), am.group(2), am.group(3), am.group(4)
                slug = href.split("/")[-1].strip()
                name = clean_inline(inner)
                if not name or not slug or slug in seen_slugs:
                    continue
                seen_slugs.add(slug)
                img_m = re.search(r'<img[^>]+src="([^"]+)"', inner)
                img_url = img_m.group(1).strip() if img_m else ""
                items.append({
                    "name": name,
                    "name_en": name,
                    "slug": slug,
                    "category": cur_cat,
                    "restriction": restriction,
                    "summary_effect": summary_effect,
                    "item_class": cls.strip(),
                    "url": f"{BASE_US}/{slug}",
                    "hover_url": html_lib.unescape(hover_url),
                    "image_url": img_url,
                    "image_file": zh_img_map.get(slug, ""),
                    "properties": [],
                    "explicit_mods": [],
                    "description": "",
                })
            # Also capture omens / extra links in td[3] if present
            if len(tds) >= 4:
                for am in re.finditer(
                    r'<a[^>]*class="([^"]*)"[^>]*data-hover="([^"]*)"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                    tds[3],
                    flags=re.S,
                ):
                    cls, hover_url, href, inner = am.group(1), am.group(2), am.group(3), am.group(4)
                    slug = href.split("/")[-1].strip()
                    name = clean_inline(inner)
                    if not name or not slug or slug in seen_slugs:
                        continue
                    seen_slugs.add(slug)
                    img_m = re.search(r'<img[^>]+src="([^"]+)"', inner)
                    img_url = img_m.group(1).strip() if img_m else ""
                    items.append({
                        "name": name,
                        "name_en": name,
                        "slug": slug,
                        "category": cur_cat,
                        "restriction": restriction,
                        "summary_effect": summary_effect,
                        "item_class": cls.strip(),
                        "url": f"{BASE_US}/{slug}",
                        "hover_url": html_lib.unescape(hover_url),
                        "image_url": img_url,
                        "image_file": zh_img_map.get(slug, ""),
                        "properties": [],
                        "explicit_mods": [],
                        "description": "",
                    })

    def _enrich(it: dict) -> None:
        hu = it.get("hover_url", "")
        if not hu:
            return
        if hu.startswith("?"):
            hu = f"{BASE_US}/hover{hu}"
        elif hu.startswith("/"):
            hu = f"{BASE}{hu}"
        h = hashlib.sha1(hu.encode("utf-8")).hexdigest()[:16]
        try:
            raw = http_get_cached(hu, HOVER_CACHE / f"craft_{h}.html", force=force, min_size=10)
            detail = parse_hover_detail(raw)
            it.update(detail)
        except Exception:
            pass

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        list(ex.map(_enrich, items))

    write_jsonl(OUT_EN / "crafting" / "poe2_crafting.jsonl", items)
    print(f"  -> crafting: {len(items)} items")


# ---------------------------------------------------------------------------
# 6. Liquid Emotions & Anoints
# ---------------------------------------------------------------------------
def build_emotions(force: bool = False) -> None:
    print("[6/9] Building English liquid emotions & anoints...")
    page_html = http_get_cached(f"{BASE_US}/Liquid_Emotions", CACHE / "Liquid_Emotions.html", force=force)
    tabs = split_tabs(page_html)

    zh_img_map: dict[str, str] = {}
    zh_e_path = OUT_ZH / "liquid_emotions" / "poe2_emotions.jsonl"
    if zh_e_path.exists():
        for ln in zh_e_path.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                e = json.loads(ln)
                if e.get("slug") and e.get("icon_file"):
                    zh_img_map[e["slug"]] = e["icon_file"]

    emotions: list[dict] = []
    slug_to_full_name: dict[str, str] = {}
    chunk_items = tabs.get("LiquidItem", "")
    for card in chunk_items.split('<div class="col"><div class="d-flex border-top rounded">')[1:]:
        m_a = re.search(r'<a[^>]*href="([^"]+)"[^>]*><img[^>]*src="([^"]+)"[^>]*>([^<]+)</a>', card)
        if not m_a:
            m_href = re.search(r'<a[^>]*href="([^"]+)"', card)
            m_img = re.search(r'<img[^>]*src="([^"]+)"', card)
            m_name = re.search(r'height="16"\s*/>([^<]+)</a>', card)
            if not (m_href and m_name):
                continue
            slug = m_href.group(1).rsplit("/", 1)[-1]
            img_url = html_lib.unescape(m_img.group(1)) if m_img else ""
            name = clean_inline(m_name.group(1))
        else:
            slug = m_a.group(1).rsplit("/", 1)[-1]
            img_url = html_lib.unescape(m_a.group(2))
            name = clean_inline(m_a.group(3))

        props = [clean_inline(x) for x in re.findall(r'<div class="property">(.*?)</div>', card, re.S)]
        enchants = [clean_inline(x) for x in re.findall(r'<div class="enchantMod">(.*?)</div>', card, re.S)]
        explicits = [clean_inline(x) for x in re.findall(r'<div class="explicitMod">(.*?)</div>', card, re.S)]
        slug_to_full_name[slug] = name
        emotions.append(OrderedDict(
            slug=slug,
            name=name,
            english_name=name,
            properties=[p for p in props if p],
            effects=[e for e in enchants + explicits if e],
            url=f"{BASE_US}/{slug}",
            icon_url=img_url,
            icon_file=zh_img_map.get(slug, f"images/{safe_filename(slug)}.webp"),
        ))

    anoints: list[dict] = []
    seen_slugs: set[str] = set()
    for tid, is_only in [("LiquidEmotionsOnlyPassives", True), ("LiquidEmotionsPassives", False)]:
        chunk = tabs.get(tid, "")
        for card in chunk.split('<div class="col"><div class="d-flex border-top rounded">')[1:]:
            m_name = re.search(r'<a class="PassiveSkills"[^>]*href="([^"]+)"[^>]*>([^<]+)</a>', card)
            if not m_name:
                continue
            slug = m_name.group(1).rsplit("/", 1)[-1]
            name = clean_inline(m_name.group(2))
            if slug in seen_slugs:
                continue
            seen_slugs.add(slug)

            emo_matches = re.findall(r'<a class="BlightCraftingItems"[^>]*href="([^"]+)"[^>]*>([^<]+)</a>', card)
            emo_slugs = [h.rsplit("/", 1)[-1] for h, _ in emo_matches]
            emo_short = [clean_inline(n) for _, n in emo_matches]
            emo_full = [slug_to_full_name.get(es, sh) for es, sh in zip(emo_slugs, emo_short)]
            stats = [
                st for st in (clean_inline(x) for x in re.findall(r'<div class="implicitMod">(.*?)</div>', card, re.S))
                if st and not TRAILING_ENGINE_RE.search(st)
            ]
            anoints.append(OrderedDict(
                slug=slug,
                name=name,
                english_name=name,
                anoint_only=is_only,
                emotion_slugs=emo_slugs,
                emotions_short=emo_short,
                emotions_full=emo_full,
                recipe_str=" + ".join(emo_full),
                stats=stats,
                url=f"{BASE_US}/{slug}",
            ))

    write_jsonl(OUT_EN / "liquid_emotions" / "poe2_emotions.jsonl", emotions)
    write_jsonl(OUT_EN / "liquid_emotions" / "poe2_anoints.jsonl", anoints)
    print(f"  -> emotions: {len(emotions)}, anoints: {len(anoints)}")


# ---------------------------------------------------------------------------
# 7. Bases & Vaal Enchants
# ---------------------------------------------------------------------------
BASE_GROUP_MAP_EN = {
    "One Handed Weapons": "One Handed Weapons",
    "Two Handed Weapons": "Two Handed Weapons",
    "Off-hand": "Off-hand",
    "Armour": "Armour",
    "Jewellery": "Jewellery",
    "Belt": "Belts",
    "Flasks": "Flasks",
    "Jewels": "Jewels",
}
BASE_EXTRA_CATS_EN = [
    ("Off-hand", "Tower_Shields", "Tower Shields"),
    ("Off-hand", "Targes", "Targes"),
    ("Off-hand", "Crest_Shields", "Crest Shields"),
]
JEWEL_VAAL_CATS_EN = [
    ("Jewels", "Ruby", "Ruby"),
    ("Jewels", "Emerald", "Emerald"),
    ("Jewels", "Sapphire", "Sapphire"),
]


def parse_req_en(req_text: str) -> dict[str, int | None]:
    out: dict[str, int | None] = {"req_level": None, "req_str": None, "req_dex": None, "req_int": None}
    if not req_text:
        return out
    m_lv = re.search(r"Level\s*(\d+)", req_text, re.I)
    if m_lv:
        out["req_level"] = int(m_lv.group(1))
    m_str = re.search(r"(\d+)\s*Str", req_text, re.I)
    if m_str:
        out["req_str"] = int(m_str.group(1))
    m_dex = re.search(r"(\d+)\s*Dex", req_text, re.I)
    if m_dex:
        out["req_dex"] = int(m_dex.group(1))
    m_int = re.search(r"(\d+)\s*Int", req_text, re.I)
    if m_int:
        out["req_int"] = int(m_int.group(1))
    return out


def find_base_items_pane_en(page_html: str) -> str:
    tabs = re.findall(r'data-bs-toggle="tab"[^>]*href="#([^"]+)"[^>]*>([^<]+)<', page_html)
    for tid, tname in tabs:
        low = tname.lower()
        if "item" in low and "unique" not in low:
            pane = extract_tab_pane(page_html, tid)
            if pane:
                return pane
    for tid, _ in tabs:
        if tid.endswith("Item") and "Unique" not in tid:
            pane = extract_tab_pane(page_html, tid)
            if pane:
                return pane
    return ""


def parse_vaal_pane_en(pane_html: str, group: str, cat_slug: str, cat_name: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    title_pat = re.compile(
        r'<div\s+class="mod-title[^"]*"[^>]*data-bs-target="#([^"]+)"[^>]*>(.*?)</div>',
        flags=re.S,
    )
    for m in title_pat.finditer(pane_html):
        modal_id = m.group(1).strip()
        inner = m.group(2)
        lv_m = re.search(r"title='iLvL'[^>]*>(\d+)<", inner)
        wt_m = re.search(r"title='weight'[^>]*>(\d+)<", inner)
        default_lv = int(lv_m.group(1)) if lv_m else 1
        default_wt = int(wt_m.group(1)) if wt_m else 1
        tags = [t.strip() for t in re.findall(r'class="badge bg-primary crafting[^"]*"[^>]*>([^<]+)<', inner) if t.strip()]

        modal_rows: list[tuple[int, str, int, list[str]]] = []
        midx = pane_html.find(f'id="{modal_id}"')
        if midx != -1:
            mend = pane_html.find("</table>", midx)
            if mend != -1:
                tbl = pane_html[midx:mend]
                tb = tbl.find("<tbody>")
                if tb != -1:
                    body = tbl[tb + len("<tbody>"):]
                    for tr in re.split(r"<tr\b[^>]*>", body, flags=re.I)[1:]:
                        tds = re.split(r"<td\b[^>]*>", tr, flags=re.I)[1:]
                        if len(tds) >= 2:
                            lv_s = clean_inline(tds[0])
                            lv = int(lv_s) if lv_s.isdigit() else default_lv
                            row_tags = [
                                t.strip()
                                for t in re.findall(r'class="badge bg-primary[^"]*"[^>]*>([^<]+)<', tds[1])
                                if t.strip()
                            ] or tags
                            clean_td = re.sub(r"<span[^>]*class=['\"][^'\"]*badge[^'\"]*['\"][^>]*>.*?</span>", "", tds[1], flags=re.S)
                            txt = clean_inline(clean_td)
                            wt = default_wt
                            if len(tds) >= 3:
                                wm = re.search(r"(\d+)", clean_inline(tds[2]))
                                if wm:
                                    wt = int(wm.group(1))
                            if txt:
                                modal_rows.append((lv, txt, wt, row_tags))

        if modal_rows:
            for lv, txt, wt, rtags in modal_rows:
                items.append({
                    "group": group, "category": cat_name, "category_slug": cat_slug,
                    "level": lv, "weight": wt, "tags": rtags, "text": txt,
                    "url": f"{BASE_US}/{cat_slug}#VaalOrbCorruptedEnchantment",
                })
        else:
            cl = re.sub(r"<span[^>]*style='float:\s*right'[^>]*>.*?</span></span>", "", inner, flags=re.S)
            cl = re.sub(r"<span[^>]*class=['\"][^'\"]*badge[^'\"]*['\"][^>]*>.*?</span>", "", cl, flags=re.S)
            txt = clean_inline(cl)
            if txt:
                items.append({
                    "group": group, "category": cat_name, "category_slug": cat_slug,
                    "level": default_lv, "weight": default_wt, "tags": tags, "text": txt,
                    "url": f"{BASE_US}/{cat_slug}#VaalOrbCorruptedEnchantment",
                })
    return items


def build_bases_and_vaal(force: bool = False) -> None:
    print("[7/9] Building English bases & Vaal enchants...")
    items_html = http_get_cached(f"{BASE_US}/Items", CACHE / "Items.html", force=force)
    cats: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for block in re.findall(r'<div class="py-1 itemList"><ul>(.*?)</ul>', items_html, re.S):
        m = re.search(r'<span class="disabled">([^<]+)</span>', block)
        if not m:
            continue
        group = BASE_GROUP_MAP_EN.get(m.group(1).strip())
        if not group:
            continue
        for href, label in re.findall(r'<a\b[^>]*href="([^"]+)"[^>]*>([^<]+)</a>', block):
            slug = href.rsplit("/", 1)[-1]
            name = html_lib.unescape(label).strip()
            if not name or not slug or slug in seen or slug in ("Flasks", "Gem", "Spirit_Gems"):
                continue
            seen.add(slug)
            cats.append((group, slug, name))
    for entry in BASE_EXTRA_CATS_EN:
        if entry[1] not in seen:
            seen.add(entry[1])
            cats.append(entry)

    all_cat_slugs = list(cats) + [e for e in JEWEL_VAAL_CATS_EN if e[1] not in seen]

    def _fetch_one(c: tuple[str, str, str]) -> tuple[tuple[str, str, str], str]:
        slug = c[1]
        txt = http_get_cached(f"{BASE_US}/{slug}", PAGES_CACHE / f"{slug}.html", force=force, min_size=5000)
        return c, txt

    pages: dict[str, str] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        for c, txt in ex.map(_fetch_one, all_cat_slugs):
            pages[c[1]] = txt

    zh_img_map: dict[str, str] = {}
    zh_b_path = OUT_ZH / "bases" / "poe2_bases.jsonl"
    if zh_b_path.exists():
        for ln in zh_b_path.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                b = json.loads(ln)
                if b.get("slug") and b.get("image_file"):
                    zh_img_map[b["slug"]] = b["image_file"]

    bases: list[dict] = []
    seen_base_slugs: set[str] = set()
    for group, cat_slug, cat_name in cats:
        pane = find_base_items_pane_en(pages.get(cat_slug, ""))
        if not pane:
            continue
        for card in split_col_cards(pane):
            a_matches = list(re.finditer(
                r'<a\s+class="whiteitem\s*([^"]*)"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                card, flags=re.S,
            ))
            if not a_matches:
                continue
            item_class = a_matches[0].group(1).strip()
            slug = a_matches[0].group(2).strip().split("/")[-1]
            if not slug or slug in seen_base_slugs or slug.startswith("DNT"):
                continue
            name = ""
            for am in a_matches:
                txt = clean_inline(am.group(3))
                if txt:
                    name = txt
                    if not item_class:
                        item_class = am.group(1).strip()
                    break
            if not name or name.startswith("[DNT"):
                continue
            seen_base_slugs.add(slug)

            img_m = re.search(r'<img[^>]+src="([^"]+)"', card)
            img_url = html_lib.unescape(img_m.group(1)) if img_m else ""
            hover_m = re.search(r'data-hover="([^"]+)"', card)
            hover_url = html_lib.unescape(hover_m.group(1)) if hover_m else ""

            props: list[str] = []
            stats_dict: dict[str, str] = {}
            for pm in re.finditer(r'<div class="property">(.*?)</div>', card, flags=re.S):
                p = clean_inline(pm.group(1))
                if p:
                    props.append(p)
                    if ":" in p:
                        k, v = p.split(":", 1)
                        stats_dict[k.strip()] = v.strip()

            req_m = re.search(r'<div class="requirements">(.*?)</div>', card, flags=re.S)
            req_str = clean_inline(req_m.group(1)) if req_m else ""
            reqs = parse_req_en(req_str)

            implicits = [
                clean_inline(x) for x in re.findall(r'<div class="implicitMod">(.*?)</div>', card, flags=re.S)
                if clean_inline(x) and not TRAILING_ENGINE_RE.search(clean_inline(x))
            ]
            explicits = [
                clean_inline(x) for x in re.findall(r'<div class="explicitMod">(.*?)</div>', card, flags=re.S)
                if clean_inline(x) and not TRAILING_ENGINE_RE.search(clean_inline(x))
            ]
            descs = [clean_inline(x) for x in re.findall(r'<div class="descrText">(.*?)</div>', card, flags=re.S) if clean_inline(x)]
            granted = [
                clean_inline(x) for x in re.findall(r'<div class="grantedSkill">(.*?)</div>', card, flags=re.S) if clean_inline(x)
            ]

            bases.append(OrderedDict(
                name=name,
                name_en=name,
                slug=slug,
                group=group,
                category=cat_name,
                category_slug=cat_slug,
                item_class=item_class,
                url=f"{BASE_US}/{slug}",
                image_url=img_url,
                image_file=zh_img_map.get(slug, ""),
                hover_url=hover_url,
                properties=props,
                stats=stats_dict,
                requirements=req_str,
                req_level=reqs["req_level"],
                req_str=reqs["req_str"],
                req_dex=reqs["req_dex"],
                req_int=reqs["req_int"],
                implicits=implicits,
                explicits=explicits,
                descriptions=descs,
                granted_skills=granted,
            ))

    write_jsonl(OUT_EN / "bases" / "poe2_bases.jsonl", bases)
    print(f"  -> bases: {len(bases)} items")

    # Vaal enchants
    vaals: list[dict] = []
    have_vaal_cats: set[str] = set()
    for group, cat_slug, cat_name in all_cat_slugs:
        page_html = pages.get(cat_slug, "")
        pane = ""
        for cand in ("VaalOrbCorruptedEnchantment", "CorruptedEnchantment"):
            pane = extract_tab_pane(page_html, cand)
            if pane:
                break
        if not pane:
            # Scan tabs for 'Corrupted Enchantment'
            for tid, tname in re.findall(r'data-bs-toggle="tab"[^>]*href="#([^"]+)"[^>]*>([^<]+)<', page_html):
                if "corrupted" in tname.lower() and "enchant" in tname.lower():
                    pane = extract_tab_pane(page_html, tid)
                    if pane:
                        break
        if pane:
            rows = parse_vaal_pane_en(pane, group, cat_slug, cat_name)
            if rows:
                vaals.extend(rows)
                have_vaal_cats.add(cat_slug)

    # Fallback from English mods for categories without explicit Vaal tab (e.g. Shields, Belts)
    en_mods_path = OUT_EN / "poe2_mods.jsonl"
    if en_mods_path.exists():
        mod_rows = [json.loads(l) for l in en_mods_path.read_text(encoding="utf-8").splitlines() if l.strip()]
        by_slug: dict[str, list[dict]] = {}
        for r in mod_rows:
            if r.get("source_key") == "corrupted":
                by_slug.setdefault(r.get("category_slug", ""), []).append(r)
        for group, cat_slug, cat_name in all_cat_slugs:
            if cat_slug in have_vaal_cats:
                continue
            seen_txt: set[str] = set()
            for r in by_slug.get(cat_slug, []):
                txt = (r.get("text") or "").strip()
                if not txt or txt in seen_txt:
                    continue
                seen_txt.add(txt)
                vaals.append({
                    "group": group, "category": cat_name, "category_slug": cat_slug,
                    "level": int(r.get("level") or 1), "weight": int(r.get("weight") or 1),
                    "tags": list(r.get("tags") or []), "text": txt,
                    "url": r.get("url") or f"{BASE_US}/{cat_slug}#ModifiersCalc",
                })

    write_jsonl(OUT_EN / "bases" / "poe2_vaal_enchants.jsonl", vaals)
    print(f"  -> vaal_enchants: {len(vaals)} entries")


# ---------------------------------------------------------------------------
# 8. Skills (Gem list + hover + detail pages for Level Effect)
# ---------------------------------------------------------------------------
COLOR_MAP_EN = {
    "gem_red": "Strength (Red)",
    "gem_green": "Dexterity (Green)",
    "gem_blue": "Intelligence (Blue)",
    "gem_white": "Generic (White)",
    "gemitem": "Item Skill",
}


def normalize_hover_url_us(raw: str) -> str:
    u = html_lib.unescape(raw).strip()
    if u.startswith("http://") or u.startswith("https://"):
        return u
    if u.startswith("?"):
        return f"{BASE_US}/hover{u}"
    if u.startswith("/"):
        return f"{BASE}{u}"
    return f"{BASE_US}/{u}"


def parse_gem_detail_en(raw: str) -> dict:
    level_effect = {"headers": [], "rows": []}
    m_lv = re.search(r'Level Effect[^<]*</h[45]>.*?<table[^>]*>(.*?)</table>', raw, re.S)
    if m_lv:
        tbl = m_lv.group(1)
        thead = re.search(r'<thead[^>]*>(.*?)</thead>', tbl, re.S)
        if thead:
            level_effect["headers"] = [clean_inline(x) for x in re.findall(r'<th[^>]*>(.*?)</th>', thead.group(1), re.S)]
        tbody = re.search(r'<tbody[^>]*>(.*?)</tbody>', tbl, re.S)
        if tbody:
            for tr in re.findall(r'<tr[^>]*>(.*?)</tr>', tbody.group(1), re.S):
                cells = [clean_inline(x) for x in re.findall(r'<t[dh][^>]*>(.*?)</t[dh]>', tr, re.S)]
                if cells:
                    level_effect["rows"].append(cells)

    rec_supports = []
    m_rec = re.search(r'Recommended Support Gems[^<]*</h[45]>.*?<tbody[^>]*>(.*?)</tbody>', raw, re.S)
    if m_rec:
        for tr in re.findall(r'<tr[^>]*>(.*?)</tr>', m_rec.group(1), re.S):
            tds = re.findall(r'<td[^>]*>(.*?)</td>', tr, re.S)
            if len(tds) >= 2:
                tier = clean_inline(tds[0])
                gems = []
                for href, gname in re.findall(r'<a[^>]*href="/us/([^"]+)"[^>]*>(?:<img[^>]*>)?([^<]+)</a>', tds[1]):
                    gems.append({"slug": href.rsplit("/", 1)[-1], "name": clean_inline(gname)})
                if gems:
                    rec_supports.append({"tier": tier, "gems": gems})

    from_sources = []
    m_from = re.search(r'<h5 class="card-header">\s*From\s*/\d+\s*</h5>(.*?)</div>\s*</div>', raw, re.S)
    if m_from:
        txt = clean_inline(m_from.group(1))
        if txt:
            from_sources.append(txt)

    active_types = ""
    supported_by = []
    m_sb = re.search(r'<div id="SupportedBy" class="tab-pane[^"]*">(.*?)</div>\s*<div id="', raw, re.S)
    if not m_sb:
        m_sb = re.search(r'<div id="SupportedBy" class="tab-pane[^"]*">(.*)', raw, re.S)
    if m_sb:
        sb_chunk = m_sb.group(1)
        m_at = re.search(r'Active Type:\s*([^<]+)', sb_chunk)
        if m_at:
            active_types = clean_inline(m_at.group(1))
        seen = set()
        for href in re.findall(r'<div class="flex-shrink-0"><a[^>]*href="/us/([^"]+)"', sb_chunk):
            s = href.rsplit("/", 1)[-1]
            if s not in seen:
                seen.add(s)
                supported_by.append(s)

    supported_gems = []
    m_sg = re.search(r'<div id="SupportedGem" class="tab-pane[^"]*">(.*?)</div>\s*<div id="', raw, re.S)
    if not m_sg:
        m_sg = re.search(r'<div id="SupportedGem" class="tab-pane[^"]*">(.*)', raw, re.S)
    if m_sg:
        sg_chunk = m_sg.group(1)
        seen = set()
        for href in re.findall(r'<div class="flex-shrink-0"><a[^>]*href="/us/([^"]+)"', sg_chunk):
            s = href.rsplit("/", 1)[-1]
            if s not in seen:
                seen.add(s)
                supported_gems.append(s)

    return {
        "active_types": active_types,
        "from_sources": from_sources,
        "recommended_supports": rec_supports,
        "level_effect": level_effect,
        "supported_by": supported_by,
        "supported_gems": supported_gems,
    }


def build_skills(force: bool = False) -> None:
    print("[8/9] Fetching & building English skills + level effects...")
    page_html = http_get_cached(f"{BASE_US}/Gem", CACHE / "Gem.html", force=force)
    tabs = split_tabs(page_html)

    zh_icon_map: dict[str, str] = {}
    zh_s_path = OUT_ZH / "skills" / "poe2_skills.jsonl"
    if zh_s_path.exists():
        for ln in zh_s_path.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                s = json.loads(ln)
                if s.get("slug") and s.get("icon_file"):
                    zh_icon_map[s["slug"]] = s["icon_file"]

    entries: OrderedDict[str, dict] = OrderedDict()
    for tid, src_label in [("GemsSummary", "Gems"), ("ItemSkillGemsSummary", "Item Skill")]:
        chunk = tabs.get(tid, "")
        for card in chunk.split('<div class="col"><div class="d-flex border-top rounded">')[1:]:
            a_m = re.search(r'<a class="(gem[^"]*)" data-hover="([^"]+)" href="/us/([^"]+)"', card)
            if not a_m:
                continue
            gem_cls, hover_raw, slug = a_m.group(1), a_m.group(2), a_m.group(3)
            if slug.startswith("DNT") or slug in entries:
                continue
            img_m = re.search(r'<img[^>]*src="([^"]+)"', card)
            icon_url = html_lib.unescape(img_m.group(1)) if img_m else ""
            right_pos = card.find('<div class="flex-grow-1')
            right = card[right_pos:] if right_pos >= 0 else card
            name_m = re.search(r'<a class="gem[^"]*"[^>]*>([^<]+)</a>', right)
            name = clean_inline(name_m.group(1)) if name_m else slug
            if "[DNT]" in name:
                continue
            tags_m = re.search(r'<div class="default">(.*?)</div>', right, re.S)
            tags = clean_inline(tags_m.group(1)) if tags_m else ""
            desc_raw = right[tags_m.end():] if tags_m else ""
            desc_end = desc_raw.find("</div></div></div>")
            if desc_end > 0:
                desc_raw = desc_raw[:desc_end]
            entries[slug] = {
                "slug": slug,
                "name": name,
                "gem_cls": gem_cls,
                "gem_color": COLOR_MAP_EN.get(gem_cls, gem_cls),
                "source_tab": src_label,
                "hover_url": normalize_hover_url_us(hover_raw),
                "icon_url": icon_url,
                "fallback_tags": tags,
                "fallback_desc": clean_multiline(desc_raw),
            }

    entry_list = list(entries.values())
    print(f"  -> discovered {len(entry_list)} gems, fetching hover & detail pages...")

    def _fetch_gem_all(e: dict) -> dict:
        slug = e["slug"]
        h = hashlib.sha1(e["hover_url"].encode("utf-8")).hexdigest()[:16]
        hover_raw = ""
        try:
            hover_raw = http_get_cached(e["hover_url"], HOVER_CACHE / f"gem_{h}.html", force=force, min_size=10)
        except Exception:
            pass

        names = [clean_inline(x) for x in re.findall(r'<div class="itemName[^"]*">\s*<span class="lc">(.*?)</span>', hover_raw, re.S)]
        name = names[0] if names else e["name"]
        type_line = names[1] if len(names) > 1 else ""
        props = [clean_inline(x) for x in re.findall(r'<div class="property">(.*?)</div>', hover_raw, re.S)]
        props = [p for p in props if p]
        tags = props[0] if props else e["fallback_tags"]
        stat_props = props[1:] if len(props) > 1 else []
        req_m = re.search(r'<div class="requirements">(.*?)</div>', hover_raw, re.S)
        requirements = clean_inline(req_m.group(1)) if req_m else ""
        sec_m = re.search(r'<div class="secDescrText">(.*?)</div>', hover_raw, re.S)
        description = clean_multiline(sec_m.group(1)) if sec_m else e["fallback_desc"]
        explicit_mods = [
            m for m in (clean_inline(x) for x in re.findall(r'<div class="explicitMod">(.*?)</div>', hover_raw, re.S))
            if m and not TRAILING_ENGINE_RE.search(m)
        ]
        qual_mods = [clean_inline(x) for x in re.findall(r'<div class="qualityMod">(.*?)</div>', hover_raw, re.S) if clean_inline(x)]

        low_tags = tags.lower()
        low_tl = type_line.lower()
        if e["source_tab"] == "Item Skill":
            category = "Item Skill"
        elif "support" in low_tl or "Support" in slug or "support" in low_tags:
            category = "Support Gem"
        elif "persistent" in low_tags or "aura" in low_tags or "buff" in low_tags or "spirit" in " ".join(stat_props).lower():
            category = "Spirit/Buff Gem"
        else:
            category = "Skill Gem"

        detail = {
            "active_types": "", "from_sources": [], "recommended_supports": [],
            "level_effect": {"headers": [], "rows": []}, "supported_by": [], "supported_gems": [],
        }
        try:
            d_raw = http_get_cached(
                f"{BASE_US}/{slug}", GEM_PAGES_CACHE / f"{safe_filename(slug)}.html",
                force=force, min_size=2000, referer=f"{BASE_US}/Gem",
            )
            detail = parse_gem_detail_en(d_raw)
        except Exception:
            pass

        return OrderedDict(
            slug=slug,
            name=name,
            english_name=name,
            category=category,
            gem_color=e["gem_color"],
            type_line=type_line,
            tags=tags,
            properties=stat_props,
            requirements=requirements,
            description=description,
            explicit_mods=explicit_mods,
            quality_mods=qual_mods,
            source=e["source_tab"],
            url=f"{BASE_US}/{slug}",
            icon_url=e["icon_url"],
            icon_file=zh_icon_map.get(slug, f"icons/{safe_filename(slug)}.webp"),
            level_effect=detail["level_effect"],
            recommended_supports=detail["recommended_supports"],
            supported_by=detail["supported_by"],
            supported_gems=detail["supported_gems"],
            active_types=detail["active_types"],
            from_sources=detail["from_sources"],
            alternate_qualities=[],
        )

    skills: list[dict] = []
    done = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        for res in ex.map(_fetch_gem_all, entry_list):
            skills.append(res)
            done += 1
            if done % 200 == 0 or done == len(entry_list):
                print(f"    skills progress: {done}/{len(entry_list)}", flush=True)

    # Alternate qualities (Advanced Thaumaturgy)
    try:
        altq_raw = http_get_cached(
            f"{BASE_US}/Advanced_Thaumaturgy", GEM_PAGES_CACHE / "_Advanced_Thaumaturgy.html",
            force=force, min_size=1000,
        )
        altq_map: dict[str, dict] = {}
        for card in altq_raw.split('<div class="col"><div class="d-flex border-top rounded">')[1:]:
            m_slug = re.search(r'href="/us/([^"]+)"', card)
            if not m_slug:
                continue
            slug = m_slug.group(1)
            eff = re.search(r'<div class="secondaryQualityMod">(.*?)</div>', card, re.S)
            if eff:
                effects = [clean_inline(ln) for ln in re.split(r'<br\s*/?>', eff.group(1)) if clean_inline(ln)]
                if effects:
                    altq_map[slug] = {
                        "quality": "Advanced Thaumaturgy",
                        "quality_slug": "Advanced_Thaumaturgy",
                        "effects": effects,
                    }
        for s in skills:
            if s["slug"] in altq_map:
                s["alternate_qualities"] = [altq_map[s["slug"]]]
    except Exception:
        pass

    write_jsonl(OUT_EN / "skills" / "poe2_skills.jsonl", skills)
    print(f"  -> skills: {len(skills)} gems")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    force = "--force" in sys.argv
    all_mods = ["tree", "mods", "uniques", "keywords", "crafting", "emotions", "bases", "skills"]
    targets = args or all_mods
    t0 = time.time()
    OUT_EN.mkdir(parents=True, exist_ok=True)
    if "tree" in targets:
        build_tree_and_ascendancies()
    if "mods" in targets:
        build_mods(force=force)
    if "uniques" in targets:
        build_uniques(force=force)
    if "keywords" in targets:
        build_keywords(force=force)
    if "crafting" in targets:
        build_crafting(force=force)
    if "emotions" in targets:
        build_emotions(force=force)
    if "bases" in targets:
        build_bases_and_vaal(force=force)
    if "skills" in targets:
        build_skills(force=force)
    print(f"[9/9] Done in {time.time() - t0:.1f}s -> {OUT_EN}")


if __name__ == "__main__":
    main()
