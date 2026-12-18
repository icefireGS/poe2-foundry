"""Read-only build sheets. Never join an order with unrelated live character data."""

import json
import xml.etree.ElementTree as ET
import re
from pathlib import Path

import p2f_character_snapshot as characters
import p2f_weapon_sets as ws
import p2f_anoint as oils

PROMPT = """
仅在用户要求设计或重构完整 BD 方案时，将方案放进一个 ```p2f-bd 代码块，内容是严格 JSON：
{"title":"构筑名","summary":"运转机制和关键门槛","skills":[{"main":"主技能","supports":["辅助"],"weapon_sets":[1]}],"gear":[{"slot":"部位","name":"装备或底材","mods":["核心词缀"],"runes":["符文"],"anoint":"仅项链填写已核实的涂油天赋名"}],"passives":["核心天赋"],"notes":["注意事项"]}
项链新增涂油必须排除目标天赋树计划分配的所有节点，包括后续升级和武器组专属节点。
镶嵌宝石（Bejewelled）武器只允许宝石孔，runes 留空。加工仅采纳求解器已验证的确定性方案，随机工艺不得参与预算或补足属性。
填全有依据的技能组、装备、珠宝、升华和天赋。缺失写在 notes。不要输出虚构数据、报价或购物清单。聊天正文只写关键取舍和风险。
已有导入档案和采购方案自动展示在右侧 BD 方案页，单纯导入、分析和采购不生成代码块，也不要口述整套清单。
"""
SLOTS = dict(
    zip(
        ["Helmet", "Body Armour", "Gloves", "Boots", "Amulet", "Ring 1", "Ring 2", "Belt"],
        "头盔 胸甲 手套 鞋子 项链 左戒 右戒 腰带".split(),
    )
)


def extract(result):
    reply = result.get("reply") or ""
    match = re.search(r"```p2f-bd\s*([\s\S]*?)```", reply, re.I)
    if not match:
        return
    try:
        draft = json.loads(match[1])
        if not isinstance(draft, dict) or not isinstance(draft.get("title"), str):
            return
        for key, required in (("skills", "main"), ("gear", "name")):
            if (
                not isinstance(draft.get(key), list)
                or not draft[key]
                or not all(isinstance(x, dict) and isinstance(x.get(required), str) for x in draft[key])
            ):
                return
        result["bd_plan"] = draft
        result["reply"] = (
            reply[: match.start()] + reply[match.end() :]
        ).strip() or "完整构筑已放到右侧「BD 方案」。"
    except (ValueError, RecursionError):
        return


def slot_name(slot):
    return (
        SLOTS.get(slot, ws.canonical(slot))
        .replace("Charm ", "咒符 ")
        .replace("Flask ", "药剂 ")
        .replace("Jewel (天赋孔", "珠宝 (天赋孔")
    )


def lines(value):
    return [str(x) for x in value if isinstance(x, (str, int, float))] if isinstance(value, list) else []


def decorate(db, sheet):
    icons = {}
    for rows, folder in (
        (getattr(db, "bases", []), "base-images"),
        (getattr(db, "uniques", []), "unique-images"),
    ):
        for row in rows:
            if row.get("image_file"):
                for key in ("name", "english_name", "name_en"):
                    if row.get(key):
                        icons[row[key]] = "/" + folder + "/" + Path(row["image_file"]).name
    from p2f_augments import jewel_only
    from p2f_wegame_importer import item_quality
    for item in sheet["gear"]:
        if item.get("item_quality") is None:
            item["item_quality"] = item_quality(item.get("props"))
        if jewel_only(item):
            item["socket_kind"] = "jewel"
            item["runes"] = []
            item["props"] = [str(v).replace("符文:", "宝石:") for v in item.get("props") or []]
        if item.get("slot") == "项链":
            if not item.get("anoint"):
                item["anoint"] = oils.existing(item)
            if item.get("anoint"):
                sheet["tree"]["anoint"] = item["anoint"]["node_id"]
        name = str(item.get("name", ""))
        item["icon"] = next(
            (
                icons[x]
                for x in re.split(r"\s*[()（）]", name) + [str(item.get("base_type", ""))]
                if x in icons
            ),
            "",
        )
    skills = {}
    for row in getattr(db, "skills", []):
        for k in ("name", "english_name", "slug"):
            if row.get(k):
                skills[row[k].casefold()] = row
    for group in sheet["groups"]:
        for gem in group["gems"]:
            name = str(gem.get("name") or "")
            row = (
                skills.get(name.split(" (")[0].casefold())
                or skills.get(str(gem.get("raw_name", "")).casefold())
                or {}
            )
            gem["name"] = row.get("name") or name or "未识别"
            gem["slug"] = row.get("slug")
            gem["icon"] = "/skill-icons/" + Path(row["icon_file"]).name if row.get("icon_file") else ""
    return sheet


def group(g):
    if "gems" in g:
        return dict(g, number=g.get("pob_group_idx"))
    supports = g.get("support_slots") or lines(g.get("supports"))
    gems = [{"name": g.get("main"), "level": g.get("level"), "quality": g.get("quality")}]
    for i, name in enumerate(supports, 1):
        gems.append({"name": name, "confirmed": i in (g.get("user_confirmed_slots") or [])})
    return {
        "gems": gems,
        "number": g.get("group"),
        "weapon_sets": lines(g.get("weapon_sets")),
        "count": g.get("socket_count"),
        "cost": g.get("cost"),
    }


def sheet(data, source):
    ov = data.get("overview", {})
    tree = dict(
        data.get("passive_tree") or {},
        class_name=ov.get("class"),
        ascendancy=ov.get("ascendancy") or ov.get("class"),
    )
    gear = data.get("equipped_items", [])
    if isinstance(gear, dict):
        gear = [dict(item, slot=slot_name(slot)) for slot, item in gear.items()]
    return dict(
        title=ov.get("name") or ov.get("ascendancy") or ov.get("class"),
        level=ov.get("level"),
        subtitle=ov.get("class"),
        source=source,
        stats=data.get("stats", {}),
        gear=gear,
        main=ov.get("main_socket_group"),
        groups=[group(x) for x in data.get("skill_groups", [])],
        tree=tree,
        notes=data.get("export_warnings", []),
    )


def purchase(db, s):
    from p2f_build_importer import _parse_pob_xml

    p = s.get("current")
    from p2f_augments import invalid_placements
    if not p or s.get("blocked") or s.get("proposal") or invalid_placements(s, p) or oils.conflicts(s, p):
        return None
    final = s.get("final_tree") or {}
    out = sheet(
        _parse_pob_xml(s["xml"], db) if s.get("xml") else {},
        "采购完成 · PoB 实算" if final else "采购预览 · 订单快照",
    )
    out.update(title=s.get("build"), level=s.get("level"), gear=[], notes=[], tree=final.get("plan") or {})
    for bundle, key in zip(s["bundles"], p["ids"]):
        opt = bundle["options"][key]
        if key and key in s.get("excluded", []):
            continue
        item = {
            k: opt.get(k) for k in ("name", "rarity", "ilvl", "mods", "props", "socketed_items", "sockets", "socket_kind",
                                 "item_quality", "corrupted", "mirrored", "sanctified", "corruption_reported", "enchant_mods")
        }
        item.update(
            slot=bundle["slot"],
            status=("已取用" if key in s.get("paid", {}) else "待取用") + " · " + opt["owned_location"]
            if opt.get("owned_location")
            else "已购"
            if key in s.get("paid", {})
            else "待购"
            if key
            else "留空"
            if opt.get("name") == "空位"
            else "保留",
            finish=next((r for r in p.get("finishes", []) if r["slot"] == bundle["slot"]), None),
            placements=[r for r in p.get("placements", []) if r["slot"] == bundle["slot"]],
            runes=[r["name"] for r in p.get("placements", []) if r["slot"] == bundle["slot"]],
        )
        if bundle["slot"] == "项链":
            item["anoint"] = p.get("anoint") or oils.existing(opt)
            item["oil_note"] = p.get("oil_note")
        out["gear"].append(item)
    after = final.get("after") or (p.get("pob") or {}).get("after") or {}
    out["stats"] = {
        "CombinedDPS": after.get("dps", after.get("dps_after")),
        "TotalEHP": after.get("ehp", after.get("ehp_after")),
    }
    out["notes"] = ["技能来自订单参考构筑。"]
    if s.get("augment_info"):
        out["augmentInfo"] = dict(
            s["augment_info"], cost=round(sum(g.get("cost_ex", 0) for g in p.get("runes", [])), 1)
        )
    if not final and p.get("verification_warning"):
        out["warning"] = p["verification_warning"]
    if not final:
        out["notes"].append("装备锁定后再求解最终天赋。")
    else:
        out["notes"] += final.get("lockedCore", [])
        for g in out["groups"]:
            if (
                str(g["number"]) == str(final.get("group"))
                and out["tree"].get("requiredSupports")
                and g["gems"]
            ):
                g["gems"] = g["gems"][:1] + [{"name": x} for x in out["tree"]["requiredSupports"]]
    return out


def attach_import(result, processed):
    if isinstance(result, dict) and processed:
        last = processed[-1]
        if last.get("role") == "user":
            refs = re.findall(
                r"<!--P2F-(?:PoB|Character|Ninja|WeGame|Self):[0-9a-f]{20,24}-->", last.get("content", "")
            )
            if refs:
                result["bd_refs"] = "".join(refs)
    return result


def target_details(out, xml, marker):
    from p2f_build_importer import _extract_asc_choices
    from p2f_ninja_snapshot import bound

    root = ET.fromstring(xml)
    items = root.find("Items")
    if items is not None:
        by_id = {x.get("id"): x.text or "" for x in items.findall("Item")}
        slots = {
            slot_name(x.get("name", "")): by_id.get(x.get("itemId"), "")
            for x in ws.container(items).findall("Slot")
        }
        for item in out["gear"]:
            text = slots.get(item["slot"], "")
            item["runes"] = re.findall(r"(?m)^[ \t]*Rune: *([^\r\n]+)", text)
            sockets = re.search(r"(?m)^[ \t]*Sockets: *([^\r\n]+)", text)
            if sockets:
                item["sockets"] = len(sockets[1].split())
    for stat in root.findall("Build/PlayerStat"):
        if stat.get("stat") in ("Str", "Dex", "Int"):
            out["stats"][stat.get("stat")] = stat.get("value")
    doc = bound([{"role": "user", "content": marker}]) if marker else None
    page = (doc or {}).get("frontend", {}).get("page_text") or " "
    tree = out["tree"]
    if tree.get("node_ids"):
        tree["asc_choices"] = _extract_asc_choices(tree["node_ids"], xml_text=xml, page_text=page)


def character_sheet(data, source, preferred=""):
    out = sheet(data, source + " · " + str(data["overview"].get("fetched_at", "")))
    out["ingame_dps"] = data.get("ingame_dps") or []
    import p2f_worn_pob
    jewels=p2f_worn_pob.jewels(data)
    out["gear"]=list(out["gear"])+jewels
    if any(j.get("incomplete") for j in jewels):
        out["warning"] = "WeGame 已确认天赋孔占用，部分珠宝详情缺失。相关词缀未计入，请重新同步角色。"
    p2f_worn_pob.enrich(out,dict(data,worn_jewels=jewels),preferred)
    return out


def complete_my_jewels(frame):
    """Supplement a pinned incomplete view only from an otherwise identical local character."""
    import p2f_wegame_importer as wg

    raw = frame.get("raw") or {}
    missing = {j["socket_id"] for j in wg.passive_jewels(raw) if j.get("incomplete")}
    if not missing or not raw.get("equipment"):
        return frame
    latest = wg.load_saved_my_character(refresh=False)
    other = characters.read(latest.get("character_snapshot")) if latest.get("ok") else None
    if not other:
        return frame
    for k in ("name", "class", "league", "level"):
        if frame["overview"].get(k) != other["overview"].get(k):
            return frame
    current = other["raw"]
    if any(raw.get(k) != current.get(k) for k in ("passives", "equipment", "skills", "stats")):
        return frame
    rows = wg.passive_jewels(current)
    if any(j.get("incomplete") for j in rows):
        return frame
    known = {j["socket_id"]: j for j in wg.passive_jewels(raw) if not j.get("incomplete")}
    if {j["socket_id"] for j in rows} != set(known) | missing or any(
        j["socket_id"] in known and known[j["socket_id"]] != j for j in rows
    ):
        return frame
    return dict(frame, raw=dict(raw, jewels=current["jewels"]), jewel_supplement=True)


def view(db, body):
    from p2f_build_importer import _parse_pob_xml
    import p2f_wegame_importer as wg
    import p2f_expert_pob as ep

    kind = body.get("kind")
    out = None
    if kind == "expert":
        d = body.get("draft")
        check = {"reply": "```p2f-bd\n" + json.dumps(d) + "\n```"}
        extract(check)
        if "bd_plan" in check:
            out = sheet({"skill_groups": [], "equipped_items": []}, "专家建议 · 未实算")
            planned = {name.strip().casefold() for name in lines(d.get("passives"))}
            excluded = set()
            if body.get("marker") and any(x.get("anoint") for x in d["gear"]):
                xml = ep.snapshot([{"role": "user", "content": body["marker"]}])
                excluded = oils.target_nodes(xml)
            out.update(
                title=d["title"],
                summary=str(d.get("summary", "")),
                notes=lines(d.get("notes")),
                groups=[
                    group({k: g.get(k) for k in ("main", "supports", "weapon_sets")}) for g in d["skills"]
                ],
                gear=[
                    dict(
                        name=x["name"],
                        slot=str(x.get("slot", "")),
                        mods=lines(x.get("mods")),
                        runes=lines(x.get("runes")),
                        anoint=next(
                            (
                                dict(r, suggested=True)
                                for r in oils.catalogue()
                                if x.get("anoint") in (r["name"], r["english_name"])
                                and r["node_id"] not in excluded
                                and not planned.intersection((r["name"].casefold(), r["english_name"].casefold()))
                            ),
                            None,
                        )
                        if x.get("slot") == "项链" and x.get("anoint")
                        else None,
                    )
                    for x in d["gear"]
                ],
                tree={"notables": [{"name": x} for x in lines(d.get("passives"))]},
            )
    elif kind == "mine":
        key = body.get("character")
        data = characters.read(key) if key else wg.load_saved_my_character(refresh=False)
        if data and data.get("ok"):
            if key:
                data = complete_my_jewels(data)
            out = character_sheet(data, "本轮国服快照" if key else "国服快照", body.get("preferred",""))
            if key:
                latest = wg.load_saved_my_character(refresh=False)
                if latest.get("ok") and latest.get("character_snapshot") != key:
                    ov = latest.get("overview") or {}
                    hint = f"当前显示历史对话快照。已绑定角色 Lv.{ov.get('level')}，同步时间 {ov.get('fetched_at')}。一键生成会重新同步。"
                    out["warning"] = " ".join(filter(None, (out.get("warning"), hint)))
            if data.get("jewel_supplement"):
                out["notes"].append("原快照缺少部分珠宝详情，已从装备、技能、天赋和面板一致的本人快照补齐。")
    elif kind == "target":
        marker = body.get("marker")
        if marker and "<!--P2F-WeGame:" in marker:
            keys = set(characters.WEGAME.findall(marker))
            frame = characters.read(next(iter(keys))) if len(keys) == 1 else None
            return decorate(db, character_sheet(frame, "目标 · WeGame 国服分享")) if frame else None
        xml = ep.snapshot([{"role": "user", "content": marker}]) if marker else ep.latest()
        if xml:
            data = _parse_pob_xml(xml, db)
            out = sheet(data, "目标 · PoB 导出面板" if marker else "最近导入 · PoB 导出面板")
            target_details(out, xml, marker)
            out["conditions"] = data.get("target_reference", {}).get("conditions", {})
    elif kind == "purchase":
        import p2f_purchase_panel as panel

        with panel.LOCK:
            state = panel.read()
        out = purchase(db, state)
    return decorate(db, out) if out else None
