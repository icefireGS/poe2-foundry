"""Supplement the gem catalogue with Formative Years' mutually exclusive grants."""

import json
import re

CHOICES = {
    "Blades_of_the_Blackguard": ("乌旗守卫之刃", "乌旗守卫训练", "19496"),
    "Blood_of_the_Arena": ("斗场之血", "角斗士", "49529"),
    "Sand_of_the_Dunes": ("大漠之沙", "陋巷机谋", "52303"),
}
GUIDE = {
    "Blood_of_the_Arena": {
        "物理击中造成失血，侧重技能等级": ["Physical_Mastery"],
        "常驻生命再生": ["Vitality_I", "Vitality_II"],
        "击杀回复，单体无小怪时不计": ["Cannibalism_I", "Cannibalism_II"],
        "魔力再生": ["Clarity_I", "Clarity_II"],
        "命中不足": ["Precision_I", "Precision_II"],
    },
    "Blades_of_the_Blackguard": {
        "延长剑刃持续时间": ["Prolonged_Duration_II"],
        "元素攻击伤害": ["Elemental_Armament_II"],
    },
    "Sand_of_the_Dunes": {"扩大覆盖": ["Magnified_Area_II"], "牺牲范围换伤害": ["Concentrated_Area"]},
}


def fetch():
    import scrape_poe2db_gem_details as details

    for slug in CHOICES:
        _, ok, status = details.fetch_page(slug)
        if not ok:
            print(slug, status)


def merge(rows, previous=None, icons=False):
    import scrape_poe2db_gem_details as details
    import scrape_poe2db_gems as gems

    by_slug = {r["slug"]: r for r in rows}
    for slug, (name, source, effect) in CHOICES.items():
        page = details.DETAIL_CACHE / (details.safe_name(slug) + ".html")
        row = (previous or {}).get(slug) or by_slug.get(slug)
        if page.exists():
            raw = page.read_text(encoding="utf8")
            info = details.parse_detail_page(raw)
            gem = gems.parse_gem_hover(
                dict(
                    slug=slug,
                    name="",
                    icon_url="",
                    gem_color="无色",
                    fallback_tags="",
                    fallback_desc="",
                    source_tab="升华授予技能",
                ),
                raw,
            )
            count = re.search(r"Supported By\s*/(\d+)", raw)
            if (
                gem["name"] == name
                and source in info["from_sources"]
                and count
                and len(info["supported_by"]) == int(count[1]) > 0
                and info["level_effect"]["rows"]
            ):
                row = {**gem, **info, "support_index_verified": True}
                row["explicit_mods"] = [
                    s for s in gem["explicit_mods"] if not re.search(r"[a-z]+_[a-z]+", s)
                ]
                row["active_types"] = next(
                    (
                        details.clean_inline(t)
                        for t in raw.splitlines()
                        if 'class="value"' in t and ("InbuiltTrigger" in t or "OngoingSkill" in t)
                    ),
                    "",
                )
                if icons and row["icon_url"]:
                    gems.fetch_icon(row["icon_url"], gems.SKILLS_DIR / row["icon_file"])
        if not row or not row.get("supported_by"):
            raise ValueError(f"缺少升华技能详情 {slug}，请先运行 python p2f_granted_skills.py")
        row["ascendancy_grant"] = {"node": "30726", "effect": effect, "choice": source}
        row["category"] = "精神/增益宝石" if slug == "Blood_of_the_Arena" else "技能宝石"
        row["aliases"] = [source] + (["竞技场之血"] if slug == "Blood_of_the_Arena" else [])
        by_slug[slug] = row
        allowed = set(row["supported_by"])
        for key, support in by_slug.items():
            if key in allowed:
                targets = support.setdefault("supported_gems", [])
                if slug not in targets:
                    targets.append(slug)
            elif slug in support.get("supported_gems", []):
                support["supported_gems"].remove(slug)
    return list(by_slug.values())


def guidance(db, skill):
    out = []
    for goal, slugs in GUIDE.get(skill["slug"], {}).items():
        for slug in slugs:
            support = db.skills_by_slug.get(slug)
            if not support or slug not in skill["supported_by"]:
                continue
            out.append(
                dict(
                    goal=goal,
                    name=support["name"],
                    slug=slug,
                    costs=[x for x in support["properties"] if "保留" in x or "倍率" in x],
                    effects=support["explicit_mods"],
                )
            )
    return out


if __name__ == "__main__":
    import scrape_poe2db_gems as gems

    fetch()
    path = gems.SKILLS_JSONL
    rows = merge(list(map(json.loads, path.read_text(encoding="utf8").splitlines())), icons=True)
    tmp = path.with_suffix(".grants.tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf8")
    tmp.replace(path)
    print(len(rows))
