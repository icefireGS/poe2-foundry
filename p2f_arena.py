"""Compare an allocated Blood of the Arena group while measuring the actual main skill."""

import copy
import xml.etree.ElementTree as ET
import p2f_pob_calc as pc
import p2f_support_sets as sets

ACTIVE = "WeaponmasterBloodLossReservationPlayer"
OPTION = {
    "type": "array",
    "items": {**sets.ARRAY, "maxItems": 5},
    "minItems": 1,
    "maxItems": 12,
    "description": "斗场之血专用，传入1至12套完整辅助名称数组，可用空数组测无辅助。保留原主输出技能，不与其他参数混用。",
}


def compare(root, xml, group, links, budget):
    from p2f_expert_pob import tree, selected, brief, stamp

    spec = tree.spec_of(root)
    choice = spec.find("Overrides/VariantOverride[@nodeId='30726']")
    if choice is not None and choice.get("effectId") != "49529":
        raise ValueError("当前 PoB 成长岁月未选角斗士，无法把斗场之血收益当作本档案实测")
    skills = root.find("Skills")
    container = next(
        (s for s in skills.findall("SkillSet") if s.get("id") == skills.get("activeSkillSet", "1")), skills
    )
    groups = container.findall("Skill")
    found = [
        i
        for i, g in enumerate(groups, 1)
        if g.get("enabled") != "false"
        and any(x.get("skillId") == ACTIVE and x.get("enabled") != "false" for x in g.findall("Gem"))
    ]
    preferred = [i for i in found if groups[i - 1].get("source") == "Tree:30726"] or found
    if len(preferred) != 1 or preferred[0] == group:
        raise ValueError("需要唯一启用的斗场之血副技能组和独立的主输出组")
    if not isinstance(links, list) or not 1 <= len(links) <= 12:
        raise ValueError("请指定1至12套完整连线")
    db = sets.skills()
    index = pc.get_pob2_gem_and_skill_index()["gems"]
    cn = pc._load_skill_cn_to_en()
    allowed = db["blood of the arena"]["supported_by"]
    scenes = [{"id": "control", "xml": xml}]
    expected = {}
    for i, link in enumerate(links):
        if not isinstance(link, list) or len(link) > 5:
            raise ValueError("每套最多5颗辅助")
        trial = copy.deepcopy(root)
        target = selected(trial, preferred[0])
        for x in target.findall("Gem"):
            if x.get("skillId", "").startswith("Support"):
                target.remove(x)
        ids = []
        families = set()
        for name in link:
            key = cn.get(name, name).strip().casefold()
            rec = index.get(key)
            if not rec or db.get(key, {}).get("slug") not in allowed:
                raise ValueError("未确认可辅助斗场之血：" + name)
            sid = rec["skillId"]
            fam = sets.families().get(sid, set())
            if sid in ids or families & fam:
                raise ValueError("不能重复使用同族辅助")
            ids.append(sid)
            families.update(fam)
            old = next(
                (
                    x
                    for x in groups[preferred[0] - 1].findall("Gem")
                    if x.get("skillId") == sid and x.get("enabled") != "false"
                ),
                None,
            )
            if old is not None:
                target.append(copy.deepcopy(old))
            else:
                ET.SubElement(
                    target,
                    "Gem",
                    enabled="true",
                    level="1",
                    quality="0",
                    nameSpec=rec["name"],
                    gemId=rec["gemId"],
                    skillId=sid,
                    variantId=rec["variantId"],
                )
        expected[str(i)] = sorted(ids)
        scenes.append({"id": str(i), "xml": ET.tostring(trial, encoding="unicode")})
    result = budget.run(xml, scenes, main_skill_group=group)
    batch = result["batch"]
    base = batch["control"]
    skill = result["main_skill"]
    if (
        not base.get("arena")
        or base.get("main_skill") != skill
        or not any(
            g.get("nameSpec") == skill and g.get("enabled") != "false"
            for g in selected(root, group).findall("Gem")
        )
    ):
        raise ValueError("PoB 未确认原主技能和斗场之血")
    original = sorted(
        g.get("skillId")
        for g in groups[preferred[0] - 1].findall("Gem")
        if g.get("enabled") != "false" and g.get("skillId", "").startswith("Support")
    )
    unchanged = [sorted(ids) for ids in base["arena"]]
    if original not in unchanged:
        raise ValueError("原斗场之血辅助与 PoB 实际生效列表不一致")
    unchanged.remove(original)
    fields = (
        "Str",
        "Dex",
        "Int",
        "ReqStr",
        "ReqDex",
        "ReqInt",
        "CombinedDPS",
        "TotalEHP",
        "SpiritUnreserved",
        "LifeRegenRecovery",
        "ManaRegenRecovery",
        "HitChance",
    )

    def metrics(row):
        stats = row["stats"]
        return {**{k: stats[k] for k in fields if k in stats}, "issues": brief(stats)["issues"]}

    rows = []
    for cid, ids in expected.items():
        row = batch.get(cid, {})
        if (
            row.get("main_skill") != skill
            or row.get("supports") != base.get("supports")
            or sorted(unchanged + [ids]) != sorted(sorted(a) for a in row.get("arena", []))
        ):
            rows.append(dict(links=links[int(cid)], error="PoB 没有确认该连线"))
        else:
            rows.append(dict(links=links[int(cid)], **metrics(row)))
    return dict(
        ok=True,
        snapshot=stamp(xml),
        domain="skill",
        skill=skill,
        base=metrics(base),
        arena=rows,
        search=budget.status(),
        note="仅比较斗场之血辅助，新增辅助1级0品质。未验证实际孔数，失血偷取不可由主技能 DPS 推断。精魂不足时仅供诊断。",
    )
