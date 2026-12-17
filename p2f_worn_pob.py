"""Construct a standalone PoB from a WeGame snapshot, without loading any target build."""

import json
import re
import math
import xml.etree.ElementTree as ET
from functools import lru_cache

import p2f_pob_calc as pc


@lru_cache(maxsize=1)
def classes():
    path = pc.POB2_DIR / "TreeData/1_0/tree.lua"
    data = path.read_text(encoding="utf8")
    index = {}
    for match in re.finditer(
        r'^\t\t\[(\d+)\]=\{\s*ascendancies=\{(.*?)^\t\t\tname="([^"]+)"', data, re.M | re.S
    ):
        cid, body, cls = match.groups()
        index[cls] = (cid, cls, "0", "", "None")
        for part in re.finditer(r"^\t\t\t\t\[(\d+)\]=\{(.*?)^\t\t\t\t\}", body, re.M | re.S):
            name = re.search(r'\bname="([^"]+)"', part[2])
            ident = re.search(r'internalId="([^"]+)"', part[2])
            if name and ident:
                index[name[1]] = (cid, cls, part[1], ident[1], name[1])
    return index


def jewels(data):
    import p2f_wegame_importer as wg
    import p2f_character_snapshot as snapshots
    from p2f_augments import jewel_only

    raw = data.get("raw") or {}
    if not raw and data.get("character_snapshot"):
        raw = (snapshots.read(data["character_snapshot"]) or {}).get("raw") or {}
    arr = (raw.get("jewels") or {}).get("jewel_data") or []
    if isinstance(arr, str):
        try:
            arr = json.loads(arr)
        except ValueError:
            arr = []
    result = []
    if isinstance(arr, list):
        tree = pc.POB2_DIR / "TreeData/1_0/tree.lua"
        slots = {}
        if arr and tree.exists():
            section = tree.read_text(encoding="utf8").partition("jewelSlots={")[2].partition("}")[0]
            slots = dict(re.findall(r"\[(\d+)\]=(\d+)", section))
        ids = set(map(str, (data.get("passive_tree") or {}).get("node_ids", [])))
        for entry in arr:
            j = entry.get("jewel") if isinstance(entry, dict) else None
            if not isinstance(j, dict):
                continue
            match = re.fullmatch(r"PassiveJewel_(\d+)", str(entry.get("socket_id")))
            node = slots.get(str(int(match[1]) + 1)) if match else None
            mod_lines = [
                wg.strip_poe_markup(v)
                for m in j.get("mod_descriptions") or []
                if isinstance(m, dict)
                for v in m.get("values") or []
                if isinstance(v, str)
            ]
            result.append(
                dict(
                    slot=f"珠宝 (天赋孔{node})" if node in ids else f"珠宝（未定位 {len(result) + 1}）",
                    name=j.get("display_name") or j.get("name") or "珠宝",
                    mods=mod_lines,
                )
            )
    if not result:
        for i, j in enumerate(data.get("jewels") or [], 1):
            if isinstance(j, dict):
                result.append(dict(j, slot="珠宝 " + str(j["node_id"]) if j.get("node_id") else f"珠宝（未定位 {i}）"))
            elif isinstance(j, str):
                name, _, mods = j.partition("：")
                result.append(
                    dict(name=name, slot=f"珠宝（未定位 {i}）", mods=mods.split(" ; ") if mods else [])
                )
    for item in raw.get("equipment") or []:
        if (
            not isinstance(item, dict)
            or item.get("inventoryId") not in ("Weapon", "Offhand")
            or not jewel_only(item)
        ):
            continue
        hand = 1 if item["inventoryId"] == "Weapon" else 2
        for i, j in enumerate(item.get("socketedItems") or [], 1):
            if isinstance(j, dict) and j.get("socket") is not None:
                result.append(
                    dict(
                        slot=f"Weapon {hand} Jewel Socket {int(j['socket']) + 1}",
                        name=wg.strip_poe_markup(j.get("baseType") or j.get("name") or "宝石"),
                        mods=wg._extract_mod_list(j.get("implicitMods"))
                        + wg._extract_mod_list(j.get("explicitMods")),
                    )
                )
    return result


def purchase_jewels(data):
    """Map only identifiable sockets. An unlocated jewel must never fill an arbitrary hole."""
    found, unknown = {}, []
    for j in jewels(data):
        slot = j["slot"]
        node = re.search(r"(?:天赋孔|孔|珠宝 )(\d+)", slot)
        weapon = re.fullmatch(r"Weapon ([12]) Jewel Socket (\d+)", slot)
        if node:
            name = f"珠宝(孔{node[1]})"
        elif weapon:
            name = weapon_slot(weapon[1], weapon[2])
        else:
            unknown.append(j["name"] + "：" + " ; ".join(j["mods"]))
            continue
        found[name] = dict(j, slot=name, worn_jewel=True)
    return found, unknown


def weapon_slot(hand, index):
    suffix = "" if str(index) == "1" else str(index)
    return "珠宝(" + ("副手" if str(hand) == "2" else "") + "武器宝石孔" + suffix + ")"


def build(data, preferred=""):
    import p2f_tree_optimizer as tree
    import p2f_purchase_panel as panel
    import p2f_weapon_sets as ws

    ov = data["overview"]
    passive = data["passive_tree"]
    ids = set(map(str, passive["node_ids"]))
    if not ids or not ov.get("level"):
        raise ValueError("缺少等级或已点天赋")
    label = str(ov.get("class") or "")
    key = label.split("(")[-1].strip(") ")
    if key not in classes():
        from p2f_wegame_importer import CLASS_CN_MAP

        key = next((en for en, cn in CLASS_CN_MAP.items() if label and label == cn.split(" (")[0]), key)
    if key not in classes():
        raw = (data.get("raw") or {}).get("passives") or {}
        overrides = raw.get("skill_overrides") or {}
        known = {
            v["ascendancyId"]
            for k, v in overrides.items()
            if str(k) in ids and isinstance(v, dict) and v.get("ascendancyId")
        }
        matches = [name for name, entry in classes().items() if entry[3] in known]
        if len(matches) != 1:
            raise ValueError("未匹配职业或升华")
        key = matches[0]
    cid, cls, aid, internal, asc = classes()[key]
    root = ET.Element("PathOfBuilding2")
    build = ET.SubElement(
        root, "Build", className=cls, ascendClassName=asc, targetVersion="0_1", viewMode="TREE"
    )
    ET.SubElement(root, "Config", activeConfigSet="1")
    items = ET.SubElement(root, "Items", activeItemSet="1")
    ET.SubElement(items, "ItemSet", id="1")
    spec = ET.SubElement(
        ET.SubElement(root, "Tree", activeSpec="1"),
        "Spec",
        classId=cid,
        classInternalId=cid,
        ascendClassId=aid,
        treeVersion="1_0",
        nodes=",".join(sorted(ids)),
    )
    if internal:
        spec.set("ascendancyInternalId", internal)
    ET.SubElement(spec, "Sockets")
    skillset = ET.SubElement(ET.SubElement(root, "Skills", activeSkillSet="1"), "SkillSet", id="1")
    names = pc._load_skill_cn_to_en()
    gems = pc.get_pob2_gem_and_skill_index()["gems"]
    groups = []
    unknown = []
    from p2f_wegame_importer import skill_level

    for g in data["skill_groups"]:
        main = g.get("main", "")
        level = skill_level(g.get("level"))
        keys = [main] + list(g.get("support_slots") or g.get("supports") or [])
        if not str(level).isdigit() or not int(level) or g.get("enabled") is False:
            unknown.append(main)
            continue
        if g.get("weapon_sets") and "1" not in map(str, g["weapon_sets"]):
            continue
        sk = ET.Element(
            "Skill", enabled="true", mainActiveSkill="1", set1="true", set2="false", set3="false"
        )
        for i, label in enumerate(keys):
            rec = gems.get(names.get(label, label or "").casefold())
            if not rec or (i and "Support" not in rec["skillId"]):
                unknown.append(label or "未回传孔位")
                if i == 0:
                    break
                continue
            ET.SubElement(
                sk,
                "Gem",
                nameSpec=rec["name"],
                skillId=rec["skillId"],
                gemId=rec["gemId"],
                variantId=rec["variantId"],
                level="1" if i else str(level),
                quality="0" if i else str(g.get("quality") or 0),
                enabled="true",
            )
        if len(sk):
            skillset.append(sk)
            groups.append((main, sk[0].get("nameSpec"), g.get("group"), len(sk)))
    if not groups:
        raise ValueError("没有可识别的技能连线")
    group = (
        max(
            range(len(groups)),
            key=lambda j: (bool(preferred and preferred in groups[j][:2]), groups[j][-1], j),
        )
        + 1
    )
    build.set("mainSocketGroup", "1")  # batch pins the measured group explicitly
    bundles = []
    for o in data["equipped_items"]:
        slot = ws.canonical(o["slot"])
        if slot in panel.SLOTS:
            bundles.append(dict(slot=slot, options={"": o}))
    if not bundles:
        raise ValueError("没有可解析的现穿装备")
    state = dict(
        xml=ET.tostring(root, encoding="unicode"),
        level=int(ov["level"]),
        bundles=bundles,
        tree_context=dict(weapon_sets=passive.get("weapon_set_nodes") or {}, jewels=[], jewel_ids=[]),
        current=dict(ids=[""] * len(bundles), runes=[]),
    )
    xml = tree.variant(tree.locked_xml(state), ids, set(), passive.get("attr_choices") or {})
    extra = []
    worn = data.get("worn_jewels", [])
    spectra = sum(j.get("name") == "聚光之石" for j in worn)
    for j in worn:
        for mod in j.get("mods") or []:
            # Flattened jewels have no item identity for PoB to count.
            if j.get("name") == "聚光之石" and spectra:
                life = re.fullmatch(r"每块聚光之石使生命上限提高\s*(\d+)%", mod)
                if life:
                    extra.append(f"{int(life[1]) * spectra}% increased Maximum Life")
                    continue
            m = re.fullmatch(r"护甲提高\s*(\d+)%", mod)
            lines = [m[1] + "% increased Armour"] if m else panel.pe._cn_mods_to_pob_lines([mod])
            if not lines:
                unknown.append(j["name"] + " · " + mod)
            extra.extend(lines)
    if extra:
        xml = pc._inject_xml_tweaks(xml, "\n".join(extra))
    return xml, groups, group, unknown


def evidence(panel):
    def fields(key, names):
        values = str(panel.get(key, "")).replace("%", "").split("/")
        return {name: int(v) for name, v in zip(names, values) if v.lstrip("-").isdigit()}

    return dict(
        panelStats=panel,
        attrs=fields("属性(力/敏/智)", ("str", "dex", "int")),
        res=fields("抗性(火/冰/电/混)", ("fire", "cold", "light", "chaos")),
    )


@lru_cache(maxsize=16)
def measure(xml, group, observed, version):
    import p2f_quest_panel as quests

    panel = json.loads(observed)
    level = int(ET.fromstring(xml).find("Build").get("level"))
    variants = [("base", {}, xml)]
    measured = str(panel.get("精魂", "")).isdigit()
    if measured:
        # Compare quest profiles without importing anyone else's configuration.
        variants = list(quests.candidates(xml, level))
        for key, flags, _ in variants.copy():
            if key == "full100":
                variants.extend(quests.defence_trials(xml, flags))
    result = pc.batch_what_if_pob_xml(
        xml, [dict(id=k, xml=x) for k, _, x in variants], main_skill_group=group, timeout_sec=25
    )
    batch = result.get("batch") or {}
    if not result.get("ok") or "base" not in batch:
        raise ValueError("本地 PoB 未返回有效结果")
    rows = {k: r.get("stats", {}) for k, r in batch.items()}
    flags = {}
    st = rows["base"]
    if measured:
        candidates = {k: f for k, f, _ in variants if not k.startswith("def")}
        flags, st = quests.select(rows, candidates, {}, evidence(panel))
        if flags == dict(quests.ENDGAME, **dict.fromkeys(quests.SPIRIT, True)):
            flags, st = quests.match_defence(
                panel, st, flags, [t for t in variants if t[0].startswith("def")], rows
            )
    if not st or st.get("P2FWeaponSet") != 1:
        raise ValueError("PoB 未匹配第一武器组")
    row = next(v for v in batch.values() if v.get("stats") is st)
    return row, result.get("all_skills_dps", []), bool(flags)


def enrich(sheet, data, preferred=""):
    sheet["stats"] = dict(sheet["stats"])
    sheet["notes"] = list(sheet["notes"])
    try:
        xml, groups, group, unknown = build(data, preferred)
        observed = json.dumps(data.get("stats") or {}, sort_keys=True)
        version = pc.get_local_pob2_version()
        row, skills, inferred = measure(xml, group, observed, version)
        if not preferred or preferred not in groups[group - 1][:2]:
            valid = [
                v
                for v in skills
                if 1 <= v["group"] <= len(groups) and v["name"] == groups[v["group"] - 1][1]
            ]
            if valid:
                best = max(valid, key=lambda v: v.get("CombinedDPS", 0))["group"]
                if best != group:
                    group = best
                    row, _, inferred = measure(xml, group, observed, version)
        name, english, number, count = groups[group - 1]
        st = row["stats"]
        notes = []
        # Never replace measured game fields or accept PoB's default unarmed fallback.
        if row.get("main_skill") == english and st.get("CombinedDPS", 0) > 0:
            sheet["main"] = number or group
            for k in ("CombinedDPS", "TotalDPS"):
                if k in st and math.isfinite(st[k]):
                    sheet["stats"][k] = st[k]
            if len(row.get("supports", [])) != count - 1:
                notes.append("部分辅助未在 PoB 生效。")
        else:
            notes.append("PoB 未匹配有效输出技能，未展示 DPS。")
        if st.get("TotalEHP", 0) > 0 and math.isfinite(st["TotalEHP"]):
            sheet["stats"]["TotalEHP"] = st["TotalEHP"]
        if inferred:
            sheet["stats"]["SpiritUnreserved"] = st.get("SpiritUnreserved")
        sheet["simulation"] = dict(
            skill=name if sheet.get("main") else "", version=version, inferred=inferred
        )
        notes.append(
            f"PoB {version} · 武器组 1 · {name} · 默认战斗条件。未提供的品质按 0，技能组未提供武器绑定时按第一组处理。"
        )
        if inferred:
            notes.append("剧情奖励按角色面板匹配推断。")
        for key, cn in (
            ("Armour", "护甲"),
            ("Life", "生命"),
            ("Mana", "魔力"),
            ("Spirit", "精魂"),
            ("EnergyShield", "能量护盾"),
        ):
            actual = data["stats"].get(cn)
            if str(actual).isdigit() and st.get(key) != int(actual):
                notes.append(f"{cn} · 国服 {actual}，PoB {st.get(key, '未知')}。")
        if unknown:
            notes.append("未计入模拟 · " + "、".join(dict.fromkeys(unknown)))
        notes.append("仅计算可转换词缀，药剂、咒符及未回传的宝石属性可能造成偏差。")
        sheet["notes"].extend(notes)
    except (
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        OSError,
        RuntimeError,
        ET.ParseError,
    ) as exc:
        sheet["notes"].append(
            "现穿 PoB 未完成 · " + (str(exc) if isinstance(exc, ValueError) else "角色数据或本地引擎不可用")
        )
