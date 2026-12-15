#!/usr/bin/env python3
"""
抓取 poe2db.tw/cn 的装备词缀，输出 Markdown（按装备分类拆分）和 JSONL。

用法:
  python3 scrape_poe2db_mods.py fetch    # 下载页面到 cache/（需要联网）
  python3 scrape_poe2db_mods.py build    # 解析 cache/ 生成 output/（自动套用中文译制表）
  python3 scrape_poe2db_mods.py overlay  # 不联网，对已有 JSONL 重新套用 output/mods_cn_overlay.json
"""
import html
import json
import re
import sys
import time
import urllib.request
from collections import OrderedDict
from pathlib import Path

BASE = "https://poe2db.tw"
INDEX_URL = BASE + "/cn/Modifiers"
ROOT = Path(__file__).resolve().parent
CACHE = ROOT / "cache"
OUT = ROOT / "output"
MD_DIR = OUT / "md"
JSONL_PATH = OUT / "poe2_mods.jsonl"
OVERLAY_FILE = OUT / "mods_cn_overlay.json"

# 词缀总页导航里要抓取的分组（全量收录编年史所有分组）
INCLUDE_GROUPS = {
    "单手武器", "双手武器", "饰品", "Belt", "手套", "鞋子", "护甲", "头盔",
    "副手", "珠宝", "药剂", "遗物", "石板", "引路石",
}
GROUP_RENAME = {"Belt": "饰品", "护甲": "胸甲"}

GEN_TYPE = {"1": "前缀", "2": "后缀", "3": "传奇", "5": "腐化", "6": "附魔"}

# 默认不排除任何编年史分类（全量收录）
EXCLUDE_SLUGS = set()
# 权重全为 0 的分类表示平权，基础词缀权重统一改为 1
EQUAL_WEIGHT_SLUGS = {"Life_Flasks", "Mana_Flasks", "Charms"}

# 来源说明：写在每个「## 来源」标题下，保证知识库切块后仍带规则上下文
RUNE_DESC = ("装备插槽镶嵌了对应符文后才能出现的词缀；权重在本来源内单独计算；"
             "同一词缀族的词缀互斥。")
SOURCE_DESC = {
    "normal": ("装备自然掉落或使用普通通货随机生成的词缀。「物品等级 N」表示装备物品等级需 ≥ N 才可能出现；"
               "出现概率 = 该词缀权重 ÷ 同类型（前缀或后缀）中所有满足等级要求且词缀族不冲突的词缀权重总和；"
               "同一词缀族的词缀在一件装备上只能出现一条。"),
    "corrupted": "对装备使用瓦尔宝珠后，装备额外产生的腐化词条；权重在本来源内单独计算。",
    "corruption_upgrade": ("Orb of Sacrifice 对已有腐化词条的提升：词条类型与「被腐化」相同，"
                           "但数值更高。"),
    "desecrated": ("使用亵渎装备的通货产生的词条；一件装备只能有一条渎灵词缀；渎灵词缀权重不与基础词缀混合，"
                   "与「异界的」词缀合并在同一个权重池中计算（若本分类有「异界的」词缀）。"),
    "breach_otherworldly": ("使用特殊骨头亵渎获得的异界词条；与渎灵词缀冲突，两者只能同时出现一种；"
                            "权重与「渎灵词缀」合并计算。"),
    "breach_caster": ("种树玩法（起源之树）产生的装备上随机出现的词缀（施法方向）；"
                      "权重在本来源内单独计算。"),
    "breach_minion": ("种树玩法（起源之树）产生的装备上随机出现的词缀（召唤生物方向）；"
                      "权重在本来源内单独计算。"),
    "essence": "使用精华定向产出的固定词缀，词缀名称即对应的精华；不参与随机（权重 0）。",
    "perfect_essence": ("完美精华 / 合金定向产出的固定词缀：只能对稀有装备使用，移除一条随机词缀，"
                        "并添加一条必定出现的词缀；不参与随机（权重 0）。"),
    "socketable": "装备镶嵌增幅器（符文、灵魂核心等）后提供的词条，词缀名称即增幅器名称。",
    "bonded": ("镶嵌的增幅器提供的额外命定词条；正常情况下不生效，只有在拥有命定时才会起作用；"
               "词缀名称即增幅器名称。"),
    "liquid": "珠宝使用油（液化情感）后产生的定向词条。",
    "bloodmark": "鲜血印记词缀；权重在本来源内单独计算。",
    "destruction": RUNE_DESC, "berserking": RUNE_DESC, "marksman": RUNE_DESC,
    "decay": RUNE_DESC, "chronomancy": RUNE_DESC, "soul": RUNE_DESC,
}

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


# ---------------------------------------------------------------- fetch
def http_get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode("utf-8")
        except Exception as e:  # noqa
            print(f"  retry {attempt + 1}: {e}")
            time.sleep(3)
    raise RuntimeError(f"failed: {url}")


def parse_index(index_html: str):
    """返回 [(group, label, slug)]"""
    cats = []
    for block in re.findall(r'<div class="py-1 itemList"><ul>(.*?)</ul>', index_html, re.S):
        m = re.search(r'<span class="disabled">([^<]+)</span>', block)
        if not m:
            continue
        group = m.group(1).strip()
        if group not in INCLUDE_GROUPS:
            continue
        for href, label in re.findall(r'<a\s+href="([^"]+)"[^>]*>([^<]+)</a>', block):
            slug = href.split("#", 1)[0].rsplit("/", 1)[-1]
            cats.append((GROUP_RENAME.get(group, group), label.strip(), slug))
    return cats


def cmd_fetch():
    CACHE.mkdir(exist_ok=True)
    print("index:", INDEX_URL)
    index_html = http_get(INDEX_URL)
    (CACHE / "_index.html").write_text(index_html, encoding="utf-8")
    cats = parse_index(index_html)
    (CACHE / "_categories.json").write_text(
        json.dumps(cats, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(cats)} categories")
    for i, (group, label, slug) in enumerate(cats, 1):
        f = CACHE / f"{slug}.html"
        if f.exists() and f.stat().st_size > 10000:
            print(f"[{i}/{len(cats)}] cached {slug}")
            continue
        print(f"[{i}/{len(cats)}] {group}/{label} -> {slug}")
        f.write_text(http_get(f"{BASE}/cn/{slug}"), encoding="utf-8")
        time.sleep(1.5)


# ---------------------------------------------------------------- build
def clean(s) -> str:
    if s is None:
        return ""
    s = str(s)
    s = re.sub(r"<br\s*/?>", " / ", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def extract_modsview(page: str):
    key = "new ModsView("
    i = page.find(key)
    if i < 0:
        return None
    obj, _ = json.JSONDecoder().raw_decode(page[i + len(key):])
    return obj


def to_int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return v


def apply_overlay(records):
    """把译制表里的中文名称/文本套到词缀记录上（编年史 /cn/ 缺 0.4 新词缀的中文名）。"""
    if not OVERLAY_FILE.exists():
        return records
    overlay = json.loads(OVERLAY_FILE.read_text(encoding="utf-8"))
    names = overlay.get("names") or {}
    texts = overlay.get("texts") or {}
    for rec in records:
        if rec.get("name") in names:
            rec["name"] = names[rec["name"]]
        if rec.get("text") in texts:
            rec["text"] = texts[rec["text"]]
    return records


def cmd_build():
    cats = json.loads((CACHE / "_categories.json").read_text(encoding="utf-8"))
    OUT.mkdir(exist_ok=True)
    MD_DIR.mkdir(parents=True, exist_ok=True)
    for old in MD_DIR.glob("*.md"):
        if not old.name.startswith("00_"):  # 00_ 开头的是手写说明，保留
            old.unlink()
    jsonl = open(OUT / "poe2_mods.jsonl", "w", encoding="utf-8")
    summary = []
    total = 0

    for group, label, slug in cats:
        if slug in EXCLUDE_SLUGS:
            continue
        f = CACHE / f"{slug}.html"
        if not f.exists():
            print("missing", slug)
            continue
        obj = extract_modsview(f.read_text(encoding="utf-8"))
        if not obj:
            print("no ModsView in", slug)
            continue
        config = obj.get("config", {})
        records = []
        for src_key, mods in obj.items():
            if src_key in ("baseitem", "config", "gen", "opt"):
                continue
            if not isinstance(mods, list) or not mods or not isinstance(mods[0], dict):
                continue
            src_title = clean(config.get(src_key, {}).get("title", src_key))
            seen = {}
            for m in mods:
                gen_id = str(m.get("ModGenerationTypeID", ""))
                name = clean(m.get("Name"))
                code = m.get("Code")
                # 腐化 / 献祭词缀的 Name 是内部 ID，没有中文名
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
                    affix_type=GEN_TYPE.get(gen_id) if gen_id in ("1", "2") else src_title,
                    name=name,
                    level=to_int(m.get("Level")),
                    text=clean(m.get("str")) or "（网站未提供文本）",
                    mod_family=list(m.get("ModFamilyList") or []),
                    weight=weight,
                    tags=[clean(t) for t in (m.get("mod_no") or [])],
                    url=f"{BASE}/cn/{slug}#ModifiersCalc",
                )
                if code:
                    rec["code"] = code
                if m.get("reqlvl") not in (None, ""):
                    rec["essence_req_level"] = to_int(m.get("reqlvl"))
                # 去重：同一来源内名称/等级/文本完全相同的（如永恒精华的力/敏/智三条）合并词缀族
                key = (rec["affix_type"], rec["name"], rec["level"], rec["text"])
                if key in seen:
                    old = seen[key]
                    for fam in rec["mod_family"]:
                        if fam not in old["mod_family"]:
                            old["mod_family"].append(fam)
                    continue
                seen[key] = rec
                records.append(rec)
        records = apply_overlay(records)
        for r in records:
            jsonl.write(json.dumps(r, ensure_ascii=False) + "\n")
        total += len(records)
        write_md(group, label, slug, records)
        summary.append((group, label, slug, len(records),
                        sum(1 for r in records if r["source_key"] == "normal")))
        print(f"{group}/{label}: {len(records)}")

    jsonl.close()
    write_readme(summary, total)
    print(f"total {total} records")


def safe_name(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|]', "_", s)


def write_md(group, label, slug, records):
    lines = [f"# {label} 词缀（{group}）", "",
             f"来源：{BASE}/cn/{slug}#ModifiersCalc", "",
             f"装备分类：{group} > {label}；词缀总数：{len(records)}", ""]
    by_src = OrderedDict()
    for r in records:
        by_src.setdefault((r["source_key"], r["source"]), []).append(r)
    for (src_key, src), rs in by_src.items():
        by_type = OrderedDict()
        for t in ("前缀", "后缀"):
            by_type[t] = []
        for r in rs:
            by_type.setdefault(r["affix_type"], []).append(r)
        for t, items in by_type.items():
            if not items:
                continue
            lines += [f"## {label} - {src}" + ("" if t == src else f" - {t}"), ""]
            if SOURCE_DESC.get(src_key):
                lines += [f"来源说明（{src}）：{SOURCE_DESC[src_key]}", ""]
            fams = OrderedDict()
            for r in items:
                fam = " / ".join(r["mod_family"]) or "无"
                fams.setdefault(fam, []).append(r)
            for fam, frs in fams.items():
                frs.sort(key=lambda x: x["level"] if isinstance(x["level"], int) else 0)
                lines += [f"### {label} {'' if t == src else t + ' '}词缀族：{fam}", ""]
                for r in frs:
                    parts = [r["name"] or "-", f"物品等级 {r['level']}", r["text"],
                             f"权重 {r['weight']}"]
                    if r["tags"]:
                        parts.append("标签：" + "、".join(r["tags"]))
                    lines.append("- " + " | ".join(str(p) for p in parts))
                lines.append("")
    fname = safe_name(f"{group}_{label}.md")
    (MD_DIR / fname).write_text("\n".join(lines), encoding="utf-8")


def write_readme(summary, total):
    lines = ["# 流放之路2 装备词缀 数据索引", "",
             f"数据来源：{INDEX_URL}", f"生成时间：{time.strftime('%Y-%m-%d %H:%M')}",
             f"总词缀条数：{total}", "",
             "| 分组 | 分类 | 全部词缀 | 基础词缀 | 文件 |", "|---|---|---|---|---|"]
    for g, l, s, n, nn in summary:
        lines.append(f"| {g} | {l} | {n} | {nn} | md/{safe_name(f'{g}_{l}.md')} |")
    (OUT / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def cmd_overlay():
    """对已构建的 JSONL 补应用中文译制表并重建 Markdown 索引。"""
    if not JSONL_PATH.exists():
        raise FileNotFoundError(f"请先运行 build：{JSONL_PATH}")
    records = [json.loads(ln) for ln in JSONL_PATH.read_text(encoding="utf-8").splitlines() if ln.strip()]
    records = apply_overlay(records)
    with open(JSONL_PATH, "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    grouped = OrderedDict()
    for r in records:
        key = (r["category_group"], r["category"], r["category_slug"])
        grouped.setdefault(key, []).append(r)

    summary = []
    for (group, label, slug), rs in grouped.items():
        write_md(group, label, slug, rs)
        summary.append((group, label, slug, len(rs),
                        sum(1 for r in rs if r["source_key"] == "normal")))
    write_readme(summary, len(records))
    print(f"已应用中文译制表：{len(records)} 条词缀 -> {JSONL_PATH}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "fetch":
        cmd_fetch()
    elif cmd == "build":
        cmd_build()
    elif cmd == "overlay":
        cmd_overlay()
    else:
        print(__doc__)
