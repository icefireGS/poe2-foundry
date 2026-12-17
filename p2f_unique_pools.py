"""Special variant pools. Do not use ordinary base affixes for named uniques."""
from functools import lru_cache
import re
from p2f_paths import POB2_DIR

NAMES = {
    "泉井之心": "Heart of the Well", "抗衡黑暗": "Against the Darkness",
    "血肉玄炉": "Flesh Crucible", "库勒马克之握": "Grip of Kulemak", "满溢之甲": "Loreweave",
    "苍白王谕": "Pale Sovereign's Demand", "信念的棱镜": "Prism of Belief",
    "妄想症": "Megalomaniac", "无根之源": "From Nothing", "无生之辱": "Morior Invictus",
    "未生巫妖": "The Unborn Lich", "法师之血": "Mageblood", "烈阳残片": "Sunsplinter",
    "阿兹里的威权": "Atziri's Splendour",
}
EXCLUSIVE = {"抗衡黑暗": "UniqueJewelRadius", "血肉玄炉": "UniqueVivisectionPrice",
             "库勒马克之握": "PassageUnique", "满溢之甲": "UniqueLoreweave"}
OPTIONS = {"苍白王谕": {"1867001943": "低阶亲和", "3850797892": "中阶亲和", "2541588780": "高阶亲和"},
           "妄想症": {"2954116742": "核心天赋"}, "血肉玄炉": {"3831171903": "基石天赋"},
           "无根之源": {"2422708892": "基石范围"}, "信念的棱镜": {"448592698": "技能等级"}}
FILES = {"无生之辱": "body", "阿兹里的威权": "body", "法师之血": "belt",
         "未生巫妖": "staff", "烈阳残片": "shield"}


def special(*names):
    text = " ".join(str(x or "") for x in names).lower().replace("’", "'")
    return next((cn for cn, en in NAMES.items() if cn in text or en.lower() in text), None)


@lru_cache(maxsize=1)
def english():
    try:
        raw = (POB2_DIR / "Data/TradeSiteStats.lua").read_text("utf8")
    except OSError:
        return {}
    return dict(re.findall(r'\["id"\] = "([^"]+)",\s*\["text"\] = "([^"]+)"', raw))


def normalize(text):
    text = re.sub(r"^\[[^]]+\]\s*", "", text)
    text = re.sub(r"\(-?[\d.]+--?[\d.]+\)", "#", text)
    return re.sub(r"[\s+]", "", re.sub(r"\d+(?:\.\d+)?", "#", text)).lower()


def targets(entry, rows):
    mods = {normalize(str(m)) for m in entry.get("mods") or []}
    return list(dict.fromkeys(r["id"] for r in rows if r["id"] and
                (normalize(r["english"]) in mods or normalize(r["template"]) in mods)))


def variants(cat):
    import p2f_purchase_preferences as prefs
    trade = prefs.catalogue()
    en = english()
    data = POB2_DIR / "Data"
    output = []

    def add(sid, line, side, family):
        template = trade.get(sid, {}).get("text", "")
        # Keep unknown IDs out of market queries. Never invent a translation.
        ranges = re.findall(r"\(-?[\d.]+--?[\d.]+\)", line)
        label = template or line
        if template and len(ranges) == template.count("#"):
            for v in ranges:
                label = label.replace("#", v.replace("-", "—"), 1)
        elif template and ranges:
            label += " " + " ".join(ranges)
        output.append(dict(id=sid if template else "", text=label, english=line, template=template,
                           side=side, source=cat, families=[family], key="", roll=0))

    if cat in OPTIONS:
        legal_nodes = None
        if cat == "妄想症":
            import p2f_anoint as oils
            legal_nodes = {str(r["node_id"]) for r in oils.catalogue()}
        for sid in trade:
            kind, sep, option = sid.partition("|")
            if not sep or not kind.startswith("explicit.stat_"):
                continue
            side = OPTIONS[cat].get(kind.split("_")[-1])
            if not side or (legal_nodes is not None and option not in legal_nodes):
                continue
            line = en.get(sid, trade[sid]["text"])
            if any(x in line for x in ("Acrobatics", "Walker of the Wilds", "Detonate Minion", "Rhoa Mount")):
                continue
            add(sid, line, side, side if cat == "苍白王谕" else sid)
    if cat in EXCLUSIVE:
        for row in (data / "ModItemExclusive.lua").read_text("utf8").splitlines():
            key = re.search(r'\["(\w+)"\]', row)
            if not key or not key[1].startswith(EXCLUSIVE[cat]):
                continue
            group = re.search(r'group = "([^"]+)"', row)
            for stat, line in re.findall(r'\[(\d+)\]\s*=\s*\{\s*"([^"]+)"', row.partition("tradeHashes")[2]):
                add("explicit.stat_"+stat, line, "专属变体", group[1] if group else key[1])
    if cat in FILES:
        raw = (data / "Uniques" / (FILES[cat]+".lua")).read_text("utf8")
        block = raw.partition("\n"+NAMES[cat]+"\n")[2].partition("]]")[0]
        labels = re.findall(r"^Variant: (.+)$", block, re.M)
        lookup = {normalize(v): k for k, v in en.items() if k in trade and k.startswith("explicit.")}
        for nums, line in re.findall(r"^\{variant:([\d,]+)\}(?:\{[^}]+\})*(.+)$", block, re.M):
            active = [labels[int(n)-1] for n in nums.split(",") if 0 < int(n) <= len(labels)
                      and "Pre " not in labels[int(n)-1]]
            if not active or (cat == "无生之辱" and "per Socket filled" not in line):
                continue
            add(lookup.get(normalize(line), ""), line, "专属变体", active[0])
    return output
