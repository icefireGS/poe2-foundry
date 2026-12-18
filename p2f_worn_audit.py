"""Read-only evidence for the bound WeGame character. Never edits the shopping order."""
from collections import defaultdict
from functools import lru_cache
import re
import threading
import xml.etree.ElementTree as ET

import p2f_pob_calc as pc

_LOCK = threading.Lock()


@lru_cache(maxsize=1)
def jewel_index():
    from p2f_affix_pools import local_mods, priorities
    rows = defaultdict(list)
    for mod in local_mods():
        if mod.get("category_group") == "珠宝" and mod.get("text"):
            rows[mod["category"], priorities.normalize(mod["text"])].append(mod)
    return rows


def jewel_evidence(items):
    from p2f_stat_priorities import normalize
    index = jewel_index()
    result = []
    for j in items:
        base = j.get("base_type", "")
        lines = []
        for line in j.get("mods") or []:
            matches = index.get((base, normalize(line)), [])
            sources = sorted({f"{m['source']}·{m['affix_type']}" for m in matches})
            lines.append([line, sources])
        result.append(dict(slot=j.get("slot"), base=base, name=j.get("name"), mods=lines))
    return result


def links(frame):
    from p2f_wegame_importer import strip_poe_markup as strip
    result = []
    for g, raw in zip(frame["skill_groups"], frame["raw"]["skills"]):
        confirmed = set(g.get("user_confirmed_slots") or [])
        unknown = g.get("unreported_slots")
        record = dict(group=g.get("group"), name=g["main"], sockets=g.get("socket_count"),
                      sets=g.get("weapon_sets"), source=g.get("granted_by") or raw.get("inventoryId"),
                      confirmed=sorted(confirmed), missing=None if unknown is None else sorted(set(unknown)-confirmed))
        extra = []
        for child in raw.get("socketedItems") or []:
            for prop in child.get("properties") or []:
                label = strip(prop.get("name") or "")
                if "保留" in label:
                    extra.append([strip(child.get("baseType") or ""), label,
                                  [strip(str(v[0])) for v in prop.get("values") or [] if v]])
        if extra:
            record["support_reservation"] = extra
        if extra or unknown is None or unknown or confirmed or g.get("weapon_sets"):
            result.append(record)
    return result


def scenarios(xml, graph, requested=None):
    """Test allocated leaves only. Removing a bridge would change more than one node."""
    from p2f_tree_optimizer import spec_of
    root = ET.fromstring(xml)
    spec = spec_of(root)
    ids = set(spec.get("nodes", "").split(","))
    locked = set()
    for el in spec:
        if el.tag.startswith("WeaponSet"):
            locked.update(el.get("nodes", "").split(","))
    for el in spec.findall("Overrides/*"):
        locked.add(el.get("nodeId"))
        for k,v in el.attrib.items():
            if k.endswith("Nodes"):
                locked.update(v.split(","))
    picks = {}
    for key in sorted(ids):
        node = graph["nodes"].get(key)
        if not node or key in locked or node.get("asc") or node.get("t") not in ("核心天赋","小天赋"):
            continue
        if len(set(graph["_adj"].get(key, ())) & ids) != 1:
            continue
        if requested is not None:
            if key != str(requested):
                continue
        elif node.get("t") != "核心天赋" or not re.search("格挡|盛怒", str(node.get("s"))):
            continue
        picks[key] = node["n"]
    rows = {"base": xml}
    for key in list(picks)[:6]:
        spec.set("nodes", ",".join(sorted(ids-{key})))
        rows[key] = ET.tostring(root, encoding="unicode")
    if "32932" in rows and "14205" in ids and "14205" not in locked:
        # 0.26 does not recognise the ignite source. The injected flag enables the
        # simulator's rage control only, in *both* counterfactuals, never in production XML.
        for key in ("base", "32932"):
            trial = ET.fromstring(pc._inject_xml_tweaks(rows[key], "Gain 1 Rage on Melee Hit"))
            from p2f_expert_pob import active_config
            cfg = active_config(trial)
            for child in cfg.findall("Input"):
                if child.get("name") == "multiplierRage":
                    cfg.remove(child)
            ET.SubElement(cfg, "Input", name="multiplierRage", number="30")
            rows["rage_"+key] = ET.tostring(trial, encoding="unicode")
    return rows, picks


def summarize(rows, picks):
    base = rows["base"]
    st = base["stats"]
    if st.get("P2FWeaponSet") != 1 or not base.get("main_skill"):
        raise ValueError("主技能或武器组未验证")
    impact = []
    for key, name in picks.items():
        for prefix in ("", "rage_"):
            full, reduced = rows.get(prefix+"base"), rows.get(prefix+key)
            if not full or not reduced or any(
                r.get("main_skill") != base["main_skill"] or r["stats"].get("P2FWeaponSet") != 1
                or r.get("supports") != base.get("supports") for r in (full, reduced)
            ):
                continue
            if prefix and any(r["stats"].get("Rage") != 30 for r in (full,reduced)):
                continue
            result = dict(node=key, name=name, scenario="假设30盛怒，模拟启用获取盛怒条件，非实战覆盖率" if prefix else "默认")
            for field in ("CombinedDPS","TotalEHP"):
                a,b = (r["stats"].get(field) for r in (full,reduced))
                if a is not None and b and b>0:
                    result[field] = dict(with_node=a, without_node=b, gain_pct=round((a/b-1)*100,2))
            impact.append(result)
    return dict(main=base["main_skill"], stats={k:st[k] for k in (
        "Spirit","SpiritUnreserved","EffectiveBlockChance","Rage","P2FWeaponSet",
        "P2FUsingMeleeWeapon","P2FUsingTwoHandedWeapon","P2FUsingShield") if k in st},
        reservations=base.get("spirit_reservations",[]), point_tests=impact)


@lru_cache(maxsize=12)
def _measure(key, version, requested):
    import p2f_character_snapshot as cs
    import p2f_worn_pob as worn
    import p2f_build_importer as bi
    import p2f_snapshot_integrity as integrity
    frame = cs.read(key)
    if not frame or not frame.get("raw"):
        raise ValueError("缺少原始快照")
    integrity.require(integrity.status(frame))
    graph = bi._load_local_passive_graph()
    gear = frame["equipped_items"]
    info = dict(links=links(frame), jewels=jewel_evidence(worn.jewels(frame)), version=version)
    ids = set(map(str, frame["passive_tree"]["node_ids"]))
    info["keystones"] = [
        dict(name=n["n"], effects=n["s"], allocated=i in ids,
             items=[x["slot"] for x in gear if cn in (x.get("mods") or [])])
        for i,n in graph["nodes"].items() if n.get("is_keystone") or n.get("t")=="基石天赋"
        if (cn:=n["n"].split("(")[-1].rstrip(")")) and
        (i in ids or any(cn in (x.get("mods") or []) for x in gear))
    ]
    try:
        xml, row, skipped = worn.calibrated(frame)
        info["not_simulated"] = list(dict.fromkeys(skipped))
        scenes, names = scenarios(xml, graph, requested)
        if requested is not None and str(requested) not in scenes:
            raise ValueError("只可复核已点、非武器组专属且移除不影响连通的普通或核心天赋")
        if len(scenes)>1:
            group = int(ET.fromstring(xml).find("Build").get("mainSocketGroup"))
            run = pc.batch_what_if_pob_xml(xml,[dict(id=k,xml=v) for k,v in scenes.items()],
                                          main_skill_group=group,timeout_sec=18)
            if not run.get("ok"):
                raise ValueError("单点模拟失败")
            batch = run["batch"]
        else:
            batch = {"base":row}
        info["pob"] = summarize(batch,names)
    except (KeyError, TypeError, ValueError, RuntimeError, OSError, IndexError, AttributeError, ET.ParseError) as exc:
        info["warning"] = str(exc) if isinstance(exc,ValueError) else "PoB 现穿复核未完成"
    return info


def audit(frame, requested=None):
    key = frame.get("character_snapshot")
    if not key:
        return {"warning":"未绑定国服快照"}
    try:
        with _LOCK:
            return _measure(key, pc.get_local_pob2_version(), requested)
    except (OSError, KeyError, IndexError, TypeError, ValueError, RuntimeError, AttributeError):
        return {"warning":"快照不完整，无法复核"}
