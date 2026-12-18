"""Local single-active-plan store and UI adapter for the plugin launcher."""

from __future__ import annotations

import p2f_purchase_attributes as attributes
import p2f_purchase_evidence as evidence
import json
import re
import sys
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

import p2f_procurement_expert as pe
import p2f_purchase_goals as goals
import p2f_purchase_depth as depth
import p2f_staged_purchase as staged
import p2f_joint_search as joint
import p2f_portfolio as portfolio
import p2f_joint_transition as bridge
import p2f_purchase_preferences as prefs
import p2f_swap_roles as roles
import p2f_global_needs as needs
import p2f_weapon_market as weapons
import p2f_resistance as resistance
import p2f_affixes as affixes
import p2f_anoint as oils
import p2f_augments as augments
import p2f_pob_calc as pob_engine
import p2f_quest_panel as quests
import p2f_shopping_list as sl
import p2f_weapon_sets as ws
from p2f_purchase_solver import ATTR, RES, RUNE, jewel_slot, solve, spent, units

ROOT = Path(__file__).resolve().parent
DATA = ROOT / ".purchase_data"
LOCK = threading.RLock()
SLOTS = dict(
    zip(
        ("主手武器", "副手", "头盔", "胸甲", "手套", "鞋子", "项链", "左戒", "右戒", "腰带"),
        (
            "Weapon 1",
            "Weapon 2",
            "Helmet",
            "Body Armour",
            "Gloves",
            "Boots",
            "Amulet",
            "Ring 1",
            "Ring 2",
            "Belt",
        ),
    )
)
if sl.P2V_ROOT.is_dir() and str(sl.P2V_ROOT) not in sys.path:
    sys.path.append(str(sl.P2V_ROOT))
ENABLED = False


def read(name="active"):
    path = DATA / (name + ".json")
    return json.loads(path.read_text(encoding="utf8")) if path.is_file() else {}


def save(s, name="active"):
    DATA.mkdir(exist_ok=True)
    s["rev"] = uuid.uuid4().hex
    tmp = DATA / (name + ".tmp")
    tmp.write_text(json.dumps(s, ensure_ascii=False, default=list, allow_nan=False), encoding="utf8")
    tmp.replace(DATA / (name + ".json"))


SCOPE_SLOTS = [*SLOTS, "珠宝", *ws.SWAPS]


def validate_scope(slots):
    if not isinstance(slots, list) or any(k not in SCOPE_SLOTS for k in slots):
        raise ValueError("采购部位无效。")
    return list(dict.fromkeys(slots))


def scope():
    return read("scope").get("slots", [])


def preference():
    return read("scope").get("goal", "auto")


def set_goal(s, request):
    s["goal"], s["goal_source"] = goals.resolve_goal(request, s["profile"].get("expert_goal"))
    s["profile"].update(goal=s["goal"], goal_request=request)


def slot_of(entry):
    name = ws.canonical(str(entry.get("slot") or ""))
    if "珠宝" in name or "jewel" in name.lower():
        return name
    if entry.get("is_weapon_swap") or re.search("武器组[23]|Swap|Set 3", name):
        return name
    return {v.lower(): k for k, v in SLOTS.items()}.get(name.lower(), sl._resolve_slot_info(name)[2])


def target(slot, item):
    name = item.get("name") or slot
    base = re.search(r"[（(]([^()（）]+)[)）]$", name)
    return {
        "slot": slot,
        "name": name.split(" (")[0],
        "base_type": base[1] if base else "",
        "rarity": str(item.get("rarity") or "rare").lower(),
        "mods": item.get("mods", []),
    }


def generic_jewel(slot):
    return slot.strip().lower() in ("珠宝", "jewel", "jewels")


def bind_jewel_requests(items, worn):
    """A generic shopping request is a replacement, never proof of an extra socket."""
    explicit = {slot_of(e) for e in items if not generic_jewel(slot_of(e))}
    result = []
    for e in items:
        if not generic_jewel(slot_of(e)):
            result.append(e)
            continue
        for slot, old in worn.items():
            if not jewel_slot(slot) or generic_jewel(slot) or slot in explicit:
                continue
            if str(old.get("rarity", "")).lower() in ("unique", "relic", "暗金"):
                continue
            result.append(dict(e, slot=slot))
            explicit.add(slot)
    return result


def restrict(items, char, slots):
    worn = char.get("slots") or {}
    items = bind_jewel_requests(items, worn)
    if char.get("character_snapshot"):
        import p2f_build_importer as bi
        nodes = bi._load_local_passive_graph()["nodes"]
        real = set(worn)
        for node in (char.get("passive_tree") or {}).get("node_ids", []):
            if (nodes.get(str(node)) or {}).get("is_jewel_socket"):
                real.add(f"珠宝(孔{node})")
        unique = {}
        for entry in items:
            key = slot_of(entry)
            raw = ws.canonical(str(entry.get("slot") or ""))
            # Fuzzy type matching must not turn Ring 3 or a fourth weapon set
            # into a replacement for a real, occupied slot.
            if (re.search(r"\d",raw) and raw not in SCOPE_SLOTS and not jewel_slot(key)
                    and raw.casefold() not in {name.casefold() for name in SLOTS.values()}):
                continue
            if key in SCOPE_SLOTS or (jewel_slot(key) and key in real):
                unique.setdefault(key, entry)
        items = list(unique.values())
    items = [dict(e, slot=slot_of(e), is_weapon_swap=True) if slot_of(e) in ws.SWAPS else e for e in items]
    if not slots:
        return items
    by_slot = {slot_of(e): e for e in items}
    parts = [
        dict(
            by_slot.get(k) or target(k, char.get("slots", {}).get(k, {})),
            slot=k,
            **({"is_weapon_swap": True} if k in ws.SWAPS else {}),
        )
        for k in dict.fromkeys(slots)
        if k != "珠宝" and k in SCOPE_SLOTS
    ]
    if "珠宝" in slots:
        parts.extend(e for e in items if jewel_slot(slot_of(e)))
    return parts


def add_option(s, b, o, idx, keep=False):
    key = "" if keep else o.get("listing_id")
    if key is None or (
        not keep
        and (not key or o.get("is_keep") or (o.get("price_ex", 0) <= 0 and not o.get("owned_location")))
    ):
        return
    if key in b["options"] and not keep:
        return
    # A shared unique name alone cannot identify the intended base or weapon class.
    wanted = b["entry"]
    if (not keep and not o.get("is_transitional") and not b.get("lock")
            and str(wanted.get("rarity", "")).lower() in ("unique", "暗金")
            and o.get("live_item_name") and o["live_item_name"] == str(wanted.get("name")).split(" (")[0]
            and wanted.get("base_type") and o.get("live_base_type")
            and o["live_base_type"] != wanted["base_type"]):
        return
    slot = b["slot"]
    name = o.get("live_display_name") or o.get("name") or slot
    entry = dict(b["entry"], name=name, mods=o.get("mods", []))
    if o.get("is_transitional"):
        entry["rarity"] = o.get("rarity") or "rare"
    if keep:
        entry = target(slot, o)
    else:
        entry.update(live_reqs=o.get("live_reqs"), base_type=o.get("live_base_type") or "")
    raw = sl._lookup_item_reqs(entry, entry["name"], idx)
    req = (
        {}
        if keep and name == "空位"
        else sl._apply_item_req_modifiers(entry, entry["name"], raw, s["modifiers"])
    )
    own = sl._parse_mods_res_and_attrs(entry["mods"], o.get("mod_ids"))
    swap = slot in ws.SWAPS or entry.get("is_weapon_swap") or "副套::" in b["key"]
    delta = {k: 0 if keep or swap else own[k] - b["options"][""]["own"][k] for k in ATTR + RES}
    free = holes = 0
    replaceable = None
    choices = []
    unknown = False
    if (
        not swap
        and not augments.jewel_only(o)
        and name != "空位"
        and slot in ("头盔", "胸甲", "手套", "鞋子", "副手")
        and "箭袋" not in name
        and (slot != "副手" or any(t in name for t in ("盾", "轻圆盾", "Shield", "Buckler")))
    ):
        actual = o.get("sockets")
        if isinstance(actual, list):
            actual = len(actual)
        cap = o.get("max_sockets")
        missing = o.get("missing_sockets", o.get("corrupted_missing_sockets"))
        unknown = actual is None and (cap is None or (o.get("corrupted") and missing is None))
        if not unknown:
            normal = 2 if slot == "胸甲" else 1
            cap = normal if cap is None else min(cap, normal)
            if actual is None:
                actual = max(0, cap - missing) if missing is not None else 0
            occupied = o.get("socketed_items") or []
            mods = o.get("rune_mods") or [m for m in entry["mods"] if m.startswith("[符文]")]
            # An aggregate rune mod without item names cannot establish the number of free sockets.
            used = len(occupied) if occupied or not mods else actual
            free = max(0, actual - used)
            holes = (
                free if o.get("corrupted") or o.get("corrupted_missing_sockets") else max(free, cap - used)
            )
            from p2f_purchase_solver import rune_choices
            choices = rune_choices(slot, o, s["rates"])
            replaceable = choices[0] if choices else None
    b["options"][key] = dict(
        o,
        name=name,
        own=own,
        req=req,
        delta=delta,
        holes=holes,
        free=free,
        replaceable=replaceable, rune_choices=choices,
        unknown_sockets=unknown,
        quality=float(o.get("quality") or 0),
    )
    if jewel_slot(slot):
        option = b["options"][key]
        option["jewel"] = True
        if s.get("floors"):
            option["global_stats"] = needs.contributions(translated(option))
    if spec := b["entry"].get("weapon"):
        option = b["options"][key]
        option["weapon"] = o.get("weapon") or weapons.panel(o.get("props"))
        if keep:
            option["live_base_type"] = entry.get("base_type") or o.get("live_base_type")
            option["live_reqs"] = req
        if key and not weapons.eligible(option, spec):
            del b["options"][key]
            return
        if s.get("floors"):
            option["global_stats"] = needs.contributions(translated(option))


def refill_query(s, b):
    """For rares, use the missing contribution as a search filter, never as a synthetic mod."""
    query = b["query"]
    raw = (query or {}).get("query") or {}
    if raw and not raw.get("stats") and evidence.random_unique(b["entry"].get("name"), raw.get("name")):
        ids = evidence.target_stats(b["entry"], sl._load_cn_stats_map(), sl._norm_stat)
        if ids:
            return dict(query, query=dict(raw, stats=[{"type": "and", "filters": [{"id": ids[0]}]}]))
    if str(b["entry"].get("rarity", "")).lower() == "unique" or b["slot"] not in SLOTS:
        return query
    stats = dict(s["base"])
    needs = {k: int(s["extra"].get(k) or 0) for k in ATTR}
    for other in s["bundles"]:
        k = other["lock"]
        if k is None:
            candidates = {key: o for key, o in other["options"].items() if key and key not in s["excluded"]}
            k = max(candidates, key=lambda x: goals.utility(candidates[x], s.get("goal")), default="")
        o = other["options"][k]
        if other is b:
            for a in stats:
                stats[a] -= other["options"][""]["own"][a]
        else:
            for a in stats:
                stats[a] += o["delta"][a]
            for a in ATTR:
                need = o["req"].get("req_" + a, 0)
                if need:
                    needs[a] = max(needs[a], need + o["own"][a])
    pool = s.get("attr_pool", {})
    for a, floor in pool.get("skills", {}).items():
        needs[a] = max(needs[a], floor)
    # Do not spend a suffix searching for a gap an existing shared choice can cover.
    for pair, move in sorted(pool.get("moves", {}).items(), key=lambda x: -min(x[1]["dps"], x[1]["ehp"])):
        src, dst = pair[:3], pair[3:]
        if move["dps"] < -0.5 or move["ehp"] < -0.5:
            continue
        for _ in pool["nodes"][src]:
            if stats[dst] >= needs[dst] or stats[src]+move["diff"][src] < needs[src]:
                break
            for k, v in move["diff"].items():
                stats[k] += v
    gaps = [(needs[a] - stats[a], name) for a, name in zip(ATTR, ("力量", "敏捷", "智慧"))]
    gaps += [(75 - stats[a], "% " + name + "抗性") for a, name in zip(RES, ("火焰", "冰霜", "闪电"))]
    filters = []
    smap = sl._load_cn_stats_map()
    for gap, label in sorted(gaps, reverse=True):
        if gap <= 0 or len(filters) >= 2:
            break
        amount = min(35, max(5, round(gap)))
        sid, _ = sl._match_stat_id_and_val(f"+{amount} {label}".replace(" %", "%"), smap, 1)
        if sid:
            filters.append({"id": sid, "value": {"min": amount}})
    if not filters:
        return query
    q = dict(query["query"], stats=[{"type": "and", "filters": filters}])
    return dict(query, query=q)


def replace_market(s, b):
    """Replace a successful search snapshot once. Keep paid, worn and stash candidates."""
    status = s.get("_refresh")
    if status is None or b["lock"] is not None or status.get(b["slot"]) == "ok":
        return
    status[b["slot"]] = "ok"
    b["options"] = {k: o for k, o in b["options"].items()
                    if not k or k in s["paid"] or k == b["lock"] or o.get("owned_location")}


def refill(s, indices, payload=None, *, transition=None):
    """Only query requested slots. Credentials stay in the vault config."""
    config = sl._load_vault_config().get("poe_cn") or {}
    cookie = str(config.get("cookie") or "").strip()
    if not indices:
        return
    if not cookie or str(config.get("league") or s["league"]) != s["league"]:
        s["notice"] = "市集未连接或赛季已变化，本次未取得新挂单。"
        return False
    idx = sl._load_requirements_index()
    retry_budget = {"remaining": 4 if payload is None else 0}
    plans = {}
    if payload is None and "_refresh" in s:
        entries = [dict(b["entry"],slot=b["slot"]) for i in indices
                   if (b:=s["bundles"][i]).get("query") and b["lock"] is None]
        cap = None if s["budget"] is None else (s["budget"] - spent(s))/10
        plans = pe.planner.prepare(entries,s["profile"],s.get("xml"),cap,s)
    for i in indices:
        b = s["bundles"][i]
        if not b.get("query") and not transition:
            continue
        if b["entry"].get("weapon"):
            if payload is not None:
                continue
            pool, meta = weapons.scan(
                b["entry"]["weapon"],
                entry=b["entry"],
                profile=s["profile"],
                modifiers=s["modifiers"],
                market=(s["league"], s["currency"], s["div"]),
                remaining_ex=None if s["budget"] is None else (s["budget"] - spent(s)) / 10,
            )
            if not meta["complete"]:
                s["notice"] += "武器查询未完成，仅按已有候选计算。"
            elif payload is None:
                replace_market(s, b)
            for opt in pool:
                add_option(s, b, opt, idx)
            continue
        result = pe._fetch_and_pareto_prune(
            payload or (b["query"] if "_refresh" in s and b["entry"].get("rarity") == "rare"
                        else refill_query(s, b)),
            transition or b["entry"],
            str(config.get("base_url") or "https://poe.game.qq.com").rstrip("/"),
            s["league"],
            cookie,
            s["div"],
            rates=s["currency"],
            offense_profile=s["profile"],
            req_mods=s["modifiers"],
            char_lvl=s["level"],
            budget_ex=None if s["budget"] is None else (s["budget"] - spent(s)) / 10,
            retry_budget=retry_budget,
            search_plan=plans.get(b["slot"]),
            worn_score=pe.goals.utility(b["options"][""],s.get("goal")) if b["slot"] in plans else None,
            # An infeasible bundle needs new candidates, not a repeat of page one.
            unavailable=set(s["excluded"]) | set(s["paid"]) | (
                set() if "_refresh" in s and payload is None else set(b["options"])),
        )
        if "_refresh" in s and payload is None:
            b["exploration"] = result.get("exploration")
            b["search_rounds"] = 1
        b["search_rounds"] = max(b.get("search_rounds", 1), result.get("rounds", 1))
        if result.get("total") is None or "预估" in result.get("price_source", ""):
            delay=pe.market_cooldown(config.get("base_url") or "https://poe.game.qq.com")
            s["notice"] = (f"市集限流，约 {delay} 秒后可重新查价。本次仅按已取得的挂单计算。" if delay
                           else "部分市集查询未成功，仅按已取得的挂单计算。")
            if payload is not None:
                return False
        elif payload is None or b["entry"].get("swap_role"):
            replace_market(s, b)
        for opt in result.get("listings") or []:
            if transition:
                if str(opt.get("rarity", "rare")).lower() == "unique":
                    continue
                opt = dict(opt, is_transitional=True, rarity=opt.get("rarity") or "rare")
            add_option(s, b, opt, idx)
            key = opt.get("listing_id")
            if s.get("floors") and key in b["options"] and b["slot"] in SLOTS:
                o = b["options"][key]
                o["global_stats"] = needs.contributions(translated(o))


def prepare_swap_roles(s, retry, failed):
    for i, b in enumerate(s["bundles"]):
        if b["slot"] not in ws.SWAPS or b["lock"] is not None:
            continue
        entry = b["entry"]
        role = entry.get("requested_role") or entry.get("swap_role") or roles.infer(entry, s.get("xml"))
        if not role:
            continue
        entry["requested_role"] = role
        role = roles.effective(role, s)
        entry["swap_role"] = role
        if b.get("searched_role") == role and not retry and failed != i:
            continue
        queries = list(roles.queries(role, s["level"]))
        b["query"] = queries[0]
        for query in queries:
            if refill(s, [i], query) is False:
                break
        else:
            b["searched_role"] = role


def expand_preferences(s):
    deadline = time.monotonic() + depth.budget(s.get("profile")).preference_seconds
    for indices, query in prefs.queries(s):
        if time.monotonic() >= deadline:
            s["notice"] += "词条补查达到时间上限，已保留现有候选。"
            break
        i = indices[0]
        original = set(s["bundles"][i]["options"])
        if refill(s, [i], query) is False:
            break
        options = s["bundles"][i]["options"]
        for dest in indices[1:]:
            for key in options.keys() - original:
                add_option(s, s["bundles"][dest], options[key], sl._load_requirements_index())


def expand_market(s):
    if not s.get("matrix") or s.get("jewels_only"):
        return
    smap = sl._load_cn_stats_map()
    effort = depth.budget(s.get("profile"))
    deadline = time.monotonic() + effort.demand_seconds
    seen = set()
    for feedback, cap in ((False, 2 * effort.per_slot), (True, 2 * effort.single_slot)):
        incumbent = solve(s) if feedback and seen else None
        for i, q in needs.directions(s, smap, sl._match_stat_id_and_val, feedback, incumbent):
            token = (i, json.dumps(q, sort_keys=True))
            if token in seen or q == s["bundles"][i]["query"]:
                continue
            seen.add(token)
            if time.monotonic() >= deadline:
                s["notice"] += "扩展比价达到时间上限，已停止发起新查询。"
                return
            if refill(s, [i], q) is False:
                return
            if len(seen) >= cap:
                break


def translated(o):
    records = affixes.item_records(o)
    lines = [line for r in records for line in r.lines]
    lines.extend(r.item for r in records if r.item)
    if o.get("jewel"):
        # Jewel armour is global, unlike local armour on a body item.
        for mod in o["mods"]:
            if match := re.fullmatch(r"护甲提高 (\d+)%", mod):
                line = f"{match[1]}% increased Armour"
                if line not in lines:
                    lines.append(line)
    props = o.get("def_props") or {}
    for key, cn, en in (
        ("armour", "护甲", "Armour"),
        ("evasion", "闪避", "Evasion Rating"),
        ("es", "能量护盾", "Energy Shield"),
    ):
        amount = props.get(key, 0)
        for prop in o.get("props") or []:
            match = re.match(cn + r"(?:值)?[:：]\s*(\d+)", str(prop))
            if match:
                amount = int(match[1])
        if amount:
            lines = [
                line
                for line in lines
                if not line.endswith(" to maximum " + en) and not line.endswith(" to " + en)
            ]
            lines.append(f"+{int(amount)} to {'maximum ' if key == 'es' else ''}{en}")
    return lines


def simulate(s, plan, alternatives=()):
    """Remove target gear before applying actual translated stats, including fixed gear."""
    if not s.get("xml"):
        return {}
    try:
        root = ET.fromstring(s["xml"])
        quests.apply(root, s.get("questFlags"))
        items = root.find("Items")
        active = next(
            (
                item_set
                for item_set in items.findall("ItemSet")
                if item_set.get("id") == items.get("activeItemSet", "1")
            ),
            None,
        )
        if active is None:
            return {}
        active.set("weaponSet", "1")
        items.set("weaponSet", "1")
        for node in active.findall("Slot"):
            if node.get("name") in SLOTS.values() or ws.canonical(node.get("name", "")) in ws.SWAPS:
                node.set("itemId", "0")
        before, after = list(s.get("resCorrection", [])), list(s.get("resCorrection", []))
        if any(jewel_slot(b["slot"]) for b in s["bundles"]):
            # Never simulate an unfilled hole with the target build's jewel.
            if (s.get("tree_context") or {}).get("jewels") and not (s["tree_context"].get("seed") or s.get("_augments")):
                return {}
            for socket in root.findall("Tree/Spec/Sockets/Socket"):
                socket.set("itemId", "0")
        for b, key in zip(s["bundles"], plan["ids"]):
            if jewel_slot(b["slot"]):
                before.extend(translated(b["options"][""]))
                if b["options"][key]["name"] != "空位":
                    lines = translated(b["options"][key])
                    if not lines:
                        return {}
                    after.extend(lines)
                continue
            if b["slot"] not in SLOTS:
                continue
            before.extend(translated(b["options"][""]))
            after.extend(translated(b["options"][key]))
            if b["slot"] == "项链":
                original = oils.existing(b["options"][""])
                selected = plan.get("anoint") or oils.existing(b["options"][key])
                if original:
                    before.append(oils.line(original))
                if selected:
                    after.append(oils.line(selected))
        after.extend(plan.get("removed_rune_lines", []))
        after.extend(g["pob_line"] for g in plan["runes"])
        for k, name in zip(ATTR, ("Strength", "Dexterity", "Intelligence")):
            if plan["points"][k]:
                after.append(f"+{5 * plan['points'][k]} to {name}")
        if (
            alternatives
            or (s.get("tree_context") or {}).get("seed")
            or plan.get("finishes")
            or s.get("_augments")
            or any(g.get("augment") for g in plan["runes"])
        ):
            import p2f_tree_optimizer as tree

            seed = s["tree_context"]["seed"]

            def native(p):
                xml = tree.locked_xml(dict(s, current=p))
                xml = tree.variant(
                    xml, set(map(str, seed["node_ids"])), set(), attributes.layout(seed, p)
                )
                return bridge.apply(xml,p.get("joint_setup"))

            baseline = native({"ids": [""] * len(s["bundles"]), "runes": []})
            result = evidence.batch(
                baseline,
                [{"id": "before", "xml": baseline}, {"id": "after", "xml": native(plan)}]
                + [{"id": f"alt{i}", "xml": native(alt)} for i, alt in enumerate(alternatives)],
                timeout_sec=depth.budget(s.get("profile")).final_seconds,
            )
        else:
            result = evidence.batch(
                ET.tostring(root, encoding="unicode"),
                [
                    {"id": "before", "custom_mods": "\n".join(before)},
                    {"id": "after", "custom_mods": "\n".join(after)},
                ],
                timeout_sec=depth.budget(s.get("profile")).final_seconds,
            )
        if not result.get("ok"):
            return {}
        return {
            key: {
                **{k: result["batch"][key].get(k) for k in ("dps_after", "ehp_after", "main_skill", "unverified_skill")},
                "attributes": {k: result["batch"][key].get("stats", {}).get(k)
                               for k in ("Str", "Dex", "Int", "ReqStr", "ReqDex", "ReqInt", "P2FWeaponSet")},
                "metrics": {
                    k: result["batch"][key].get("stats", {}).get(k)
                    for k in ("Spirit", "SpiritUnreserved", "Life", "Armour", "EnergyShield",
                               "EffectiveMovementSpeedMod", "LifeCost", *evidence.MANA_FIELDS, "ChaosResist", "HitChance")
                },
                "resTotal": resistance.totals(result["batch"][key].get("stats", {})),
                "res": [
                    result["batch"][key].get("stats", {}).get(e + "Resist") for e in resistance.ELEMENTS
                ],
            }
            for key in ("before", "after", *(f"alt{i}" for i in range(len(alternatives))))
        }
    except (OSError, RuntimeError, ValueError, KeyError, AttributeError, ET.ParseError):
        return {}


def accept_plan(s, p):
    s["current"] = p
    s["proposal"] = None
    s["blocked"] = False


def refresh_legacy_ratings(s):
    profile = s["profile"]
    if (
        profile.get("source") == "rule_engine"
        and not profile.get("user_customized")
        and not profile.get("goal_scoring_version")
        and s.get("xml")
    ):
        import p2f_build_importer as bi

        snapshot = bi._parse_pob_xml(s["xml"], None)
        updated = pe.wa.build_rule_weight_profile(s["build"], [b["entry"] for b in s["bundles"]], snapshot)
        profile.update(updated)
        for b in s["bundles"]:
            for key, o in b["options"].items():
                if key:
                    o["offense_score"] = pe._parse_offense_mods(o.get("mods", []), profile)[0]
    for b in s["bundles"]:
        keep = b["options"][""]
        # Old order snapshots retain parsed totals. Rebuild them without changing purchases or exclusions.
        swap = b["slot"] in ws.SWAPS or b["entry"].get("is_weapon_swap") or "副套::" in b["key"]
        for o in b["options"].values():
            if "mods" in o:
                o["own"] = sl._parse_mods_res_and_attrs(o["mods"], o.get("mod_ids"))
        for key, o in b["options"].items():
            if "own" in o and "own" in keep:
                o["delta"] = {
                    a: o["own"][a] - keep["own"][a] if key and not swap else 0 for a in ATTR + RES
                }
        if "defense_score" not in keep:
            ratings = pe._score_worn_item(keep, b["slot"], offense_profile=profile)
            for field in ("defense_score", "offense_score"):
                keep[field] = ratings[field]


def check_protection(s, p):
    goal = s.get("goal")
    if goal not in ("offense", "defense"):
        return
    field, label = ("ehp_after", "EHP") if goal == "offense" else ("dps_after", "DPS")
    before = (p["pob"].get("before") or {}).get(field)
    after = (p["pob"].get("after") or {}).get(field)
    if not before or before <= 0 or after is None:
        p["goal_notice"] = (
            f"未取得可比较的 PoB {label}，本轮按装备评分保护{'生存' if goal == 'offense' else '输出'}。"
        )
    elif after < before:
        p["goal_risk"] = True
        p["goal_notice"] = (
            f"PoB 预计 {label} 从 {before:g} 降至 {after:g}（下降 {(1 - after / before) * 100:.1f}%）。"
        )


def place_bonus(s, plan, bonus, weapon):
    """Only charge and simulate bonuses that fit a real remaining socket."""
    slots = []
    for b, key in zip(s["bundles"], plan["ids"]):
        if not key:
            continue
        o = b["options"][key]
        slot = b["slot"]
        if slot == "主手武器":
            count = weapon
            actual = o.get("sockets")
            if isinstance(actual, list):
                actual = len(actual)
            free = (
                max(0, actual - len(o.get("socketed_items") or []))
                if actual is not None
                else max(0, count - (o.get("missing_sockets") or 0))
            )
        else:
            count, free = o["holes"], o["free"]
        used = sum(p["slot"] == slot and not p.get("old") for p in plan["placements"])
        slots.extend((slot, "空孔" if n < free else "打孔") for n in range(used, count))
    specific = {"a2e_cold": "头盔", "a2e_lightning": "鞋子", "chest_life_pct": "胸甲"}
    for gem in bonus:
        needed = "主手武器" if gem.get("slot_type") == "weapon" else specific.get(gem.get("rk"))
        matches = [x for x in slots if (x[0] == needed if needed else x[0] != "主手武器")]
        count = gem["cnt"]
        price = units(gem["cost_ex"])
        if count < 1 or len(matches) < count or plan["total"] + price > s["budget"]:
            continue
        for slot, action in matches[:count]:
            slots.remove((slot, action))
            plan["placements"].append({"slot": slot, "name": gem["name"], "action": action})
        plan["runes"].append(gem)
        plan["total"] += price


def add_bonus(s, p):
    if s.get("_augments") or s.get("goal") in ("cost", "value"):
        return
    if not p["res_gaps"] and not p["deferred"] and s["budget"] is not None and p["total"] < s["budget"]:
        armour = weapon = 0
        for b, key in zip(s["bundles"], p["ids"]):
            if not key:
                continue
            o = b["options"][key]
            armour += o["holes"]
            if b["slot"] == "主手武器" and not augments.jewel_only(o):
                weapon = max(
                    0,
                    o.get("max_sockets", 0)
                    - o.get("corrupted_missing_sockets", 0)
                    - len(o.get("socketed_items") or []),
                )
        capacities = {
            "armour_capacity": armour,
            "weapon_capacity": weapon,
            "rune_sockets_needed": sum(g["cnt"] for g in p["runes"]),
        }
        bonus, _, _ = pe._plan_bonus_socketables(
            [], [], capacities, s["profile"], (s["budget"] - p["total"]) / 10, s["tier"]
        )
        place_bonus(s, p, bonus, weapon)


@getattr(pob_engine, "warm_search", lambda fn: fn)
def upgrade_priorities(s):
    # Re-evaluate old orders only on a requested replan, using their original XML and locks.
    profile = s["profile"]
    if profile.get("goal_scoring_version") != 2 or profile.get("user_customized") or not s.get("xml"):
        return
    evidence = pe.priorities.measure(s["xml"])
    if not evidence:
        return
    profile["stat_weights"].setdefault("inc_attack", 0)
    pe.priorities.calibrate(profile, evidence)
    profile["goal_scoring_version"] = 3
    pool = pe.priorities.providers(getattr(sys.modules.get("web_ui"), "DB", None))
    templates = {v: k for k, v in sl._load_cn_stats_map().items()}
    for b in s["bundles"]:
        entry = b["entry"]
        if (b["lock"] is not None or not b.get("query") or b["slot"] in ws.SWAPS
                or entry.get("weapon") or str(entry.get("rarity") or "rare").lower() != "rare"):
            continue
        b["query"] = pe.priorities.direct(b["query"], b["slot"], profile, pool, pe._FILTER_STATS, templates)
        ratio = profile.get("slot_offense_ratio", {}).get(pe._slot_ratio_key(b["slot"], entry), 0.5)
        for option in b["options"].values():
            if not option.get("mods"):
                continue
            new_score = pe._parse_offense_mods(option["mods"], profile)[0]
            delta = new_score - option.get("offense_score", new_score)
            option["offense_score"] = new_score
            option["quality"] = max(0, option["quality"] + ratio * delta)


def analyze_demand(profile, entries, preferences, floors, observed, res, worn, locks):
    """Project current gear and paid replacements onto remaining needs before querying."""
    totals = dict(res)
    for slot, item in worn.items():
        if slot in SLOTS:
            for key, amount in needs.contributions(translated(item)).items():
                totals[key] = totals.get(key, 0) + amount
    for key, (label, _) in needs.PANELS.items():
        raw = str((observed or {}).get(label, "")).replace(",", "")
        if raw.isdigit():
            totals[key] = int(raw)
    for slot, item in locks.items():
        if slot in ws.SWAPS or item is worn.get(slot):
            continue
        for sign, option in ((-1, worn.get(slot, {})), (1, item)):
            for key, amount in (option.get("own") or {}).items():
                if key in needs.RES:
                    totals[key] = totals.get(key, 0) + sign * amount
            if slot in SLOTS:
                for key, amount in needs.contributions(translated(option)).items():
                    totals[key] = totals.get(key, 0) + sign * amount
    gaps = {k: v - totals.get(k, 0) for k, v in floors.items() if v > totals.get(k, 0)}
    for key in ("fire", "cold", "light"):
        if key in totals and totals[key] < 75:
            gaps[key] = max(gaps.get(key, 0), 75 - totals[key])
    if not profile.get("user_customized"):
        profile["res_caps"] = {
            key: max(0, max(75, floors.get(key, 0)) - totals.get(key, 0)
                     + sum(max(0, (worn.get(e["slot"], {}).get("own") or {}).get(key, 0))
                           for e in entries if e["slot"] not in ws.SWAPS))
            for key in needs.RES
        }
    prefs.allocate(profile, entries, preferences, gaps, locks.items())


def refresh_pool_queries(s):
    # Old orders have a saved BD profile but no per-class catalogue. Do not rerun chat.
    profile = s["profile"]
    if not (profile.get("stat_weights") or s.get("preferences") or s.get("floors") or profile.get("purchase_bias")):
        return
    pools = pe.affix_pools
    entries = [dict(b["entry"], slot=b["slot"]) for b in s["bundles"] if b["lock"] is None]
    db = getattr(sys.modules.get("web_ui"), "DB", None)
    previous = profile.get("affix_pools")
    if not previous:
        pools.assign(profile, pools.collect(entries, db))
    elif previous.get("version") != 2 or any(e["slot"] not in previous.get("slots", {}) for e in entries) or any(
            "explicit.stat_2704225257" in group.get("stats", {}) and not group.get("special")
            for group in previous.get("categories", {}).values()) or any(
            pools.category(e) in pools.unique.NAMES
            and previous["slots"].get(e["slot"]) != [pools.category(e)] for e in entries):
        data = pools.collect(entries, db)
        if data:
            pools.assign(profile, data)
            fresh = profile["affix_pools"]
            for cat, group in fresh["categories"].items():
                old = previous["categories"].get(cat) or {}
                if (previous.get("version") == 2 and old.get("variants")
                        and "explicit.stat_2704225257" not in old.get("stats", {})):
                    fresh["categories"][cat] = old
                elif old.get("expert"):
                    # Carry over only the same class, side and verified trade ID.
                    for row in group["variants"]:
                        prior = old.get("stats", {}).get(row["id"], {})
                        if not prior and row["id"] == "explicit.stat_3981240776":
                            prior = old.get("stats", {}).get("explicit.stat_2704225257", {})
                        if prior.get("side") == row["side"]:
                            row["weight"] = prior["weight"]
                            group["stats"][row["id"]]["weight"] = prior["weight"]
    analyze_demand(profile, entries, s.get("preferences", []), s.get("floors", {}),
                   s.get("observedStats"), {**s.get("reportedRes", {}), **s.get("manualRes", {})},
                   {b["slot"]: b["options"][""] for b in s["bundles"] if b.get("options")},
                   {b["slot"]: b["options"][b["lock"]] for b in s["bundles"] if b["lock"] is not None})
    for b in s["bundles"]:
        entry = b["entry"]
        if b["lock"] is None and b.get("query") and pools.unique.special(entry.get("name")):
            raw = b["query"]["query"]
            if raw.get("term"):
                _, cn, exact = sl._resolve_unique_cn(entry["name"], db, sl._load_cn_items_index())
                if exact:
                    raw.pop("term", None)
                    raw["name"] = cn
        if (b["lock"] is not None or not b.get("query") or b["slot"] in ws.SWAPS
                or entry.get("weapon") or str(entry.get("rarity") or "rare").lower() != "rare"):
            continue
        local = pe.affix_pools.for_item(profile, entry, b["slot"])
        if local.get("item_stats"):
            b["query"] = pe.priorities.direct(b["query"], b["slot"], local, {}, (), {})


def rate_random_uniques(s):
    """Measure actual rolls against the same worn item, including old cached listings."""
    candidates = []
    for i, b in enumerate(s["bundles"]):
        if b["lock"] is not None:
            continue
        for key, o in b["options"].items():
            if not key or key in s["excluded"] or key in s["paid"]:
                continue
            if not evidence.random_unique(o.get("live_item_name"), o.get("name"),
                                          b["entry"].get("name") if not o.get("is_transitional") else ""):
                continue
            keep = b["options"][""]
            o["random_verified"] = False
            o.pop("pre_pob_quality", None)
            for field in ("quality", "offense_score", "defense_score", "pob_net_dps_pct", "pob_net_ehp_pct"):
                o[field] = 0
            o["summary"] = "随机暗金 · 缺少可比收益"
            if not (s.get("tree_context") or {}).get("seed") or not s.get("xml") or not translated(o):
                continue
            ids = [slot["lock"] or "" for slot in s["bundles"]]
            ids[i] = key
            candidates.append((o, keep, dict(ids=ids, runes=[], points=dict.fromkeys(ATTR, 0)), i))
    if not candidates:
        return
    # Reserve room for target affixes even when a refill also returned cheaper unrelated rolls.
    def priority(row):
        o, _, _, index = row
        desired = {evidence.identity(line) for line in s["bundles"][index]["entry"].get("mods") or []}
        actual = {evidence.identity(line) for line in translated(o) + list(o.get("mods") or [])}
        return -len(desired & actual), o["price_ex"]

    # Round-robin by slot so the first cheap unique cannot crowd out every other class.
    per_slot = {}
    for row in sorted(candidates, key=priority):
        per_slot.setdefault(row[3], []).append(row)
    candidates = [rows[i] for i in range(12) for rows in per_slot.values() if i < len(rows)][:12]
    control = dict(candidates[0][2], ids=[b["lock"] or "" for b in s["bundles"]])
    rows = simulate(s, control, [v for _, _, v, _ in candidates])
    ref = rows.get("after", {})
    for i, (o, keep, _, _) in enumerate(candidates):
        row = rows.get(f"alt{i}", {})
        gain = evidence.gain(ref, row)
        if gain is None:
            continue
        d, e = gain
        o.update(pob_net_dps_pct=d, pob_net_ehp_pct=e,
                 summary=f"随机暗金 · 保守 DPS {d:+.2f}% / EHP {e:+.2f}%")
        net = evidence.net(d, e, units(o["price_ex"]), s)
        if net > 0:
            o.update(random_verified=True, quality=keep["quality"] + min(70, 5 * net),
                     offense_score=max(0, keep.get("offense_score", 0) + 4*d),
                     defense_score=max(0, keep.get("defense_score", 0) + 4*e))


def continuity_search(s, failed=None):
    """Search worn rare mechanics independently of a reference unique or a different base."""
    slots = []
    remaining = None if s["budget"] is None else (s["budget"] - spent(s)) / 10
    if remaining is not None and remaining <= 0:
        return
    for i, b in enumerate(s["bundles"]):
        slot = b["slot"]
        if (
            b["lock"] is not None
            or slot not in ("鞋子", "左戒", "右戒")
            or (failed is not None and failed != i)
            or b["entry"].get("swap_role")
            or (
                str(b["entry"].get("rarity", "")).lower() == "unique"
                and (b["required"] or not b.get("core"))
            )
        ):
            continue
        worn = b["options"][""]
        if str(worn.get("rarity", "")).lower() not in ("rare", "稀有"):
            continue
        entry = dict(slot=slot, name=slot, base_type="", rarity="rare", mods=[])
        profile = dict(s["profile"])
        pe.affix_pools.assign(profile, pe.affix_pools.collect([entry]))
        local = pe.affix_pools.for_item(profile, entry, slot)
        stats = local.get("item_stats") or {}
        if pe.planner.continuity_routes(entry, stats, worn, local):
            slots.append((i, entry, stats, worn, local))
    if not slots:
        return
    # A reference character may already be accuracy capped. Measure the buyer's actual kit.
    measured = {}
    if s.get("xml") and (s.get("tree_context") or {}).get("seed"):
        import p2f_tree_optimizer as tree

        try:
            baseline = dict(ids=[b["lock"] or "" for b in s["bundles"]], runes=[])
            measured = pe.priorities.measure(tree.locked_xml(dict(s, current=baseline)))
        except (ValueError, KeyError, ET.ParseError, OSError):
            pass
    for i, entry, stats, worn, local in slots:
        b = s["bundles"][i]
        if measured:
            local["marginal"] = measured
        routes = pe.planner.continuity_routes(entry, stats, worn, local)
        raw, _, _ = sl._build_trade2_query(entry, "starter", None, {}, {}, max_req_level=s["level"])
        for route in routes[: depth.budget(s.get("profile")).per_slot]:
            query = pe.planner.query(raw, route, stats, remaining)
            previous = set(b["options"])
            if refill(s, [i], query, transition=entry if b.get("core") else None) is False:
                return
            for key in b["options"].keys() - previous:
                b["options"][key]["continuity_probe"] = True


def optional_unique(s, bundle):
    """Only consider the player's replaceable armour or jewellery on the rescue pass."""
    worn = bundle["options"].get("") or {}
    if (not 1 <= (s.get("level") or 0) <= 80 or bundle.get("required") or bundle.get("core")
            or bundle["lock"] is not None or bundle["slot"] in s.get("required_slots", ())
            or bundle["slot"] not in ("手套", "鞋子", "腰带", "头盔", "胸甲", "左戒", "右戒", "项链")
            or str(worn.get("rarity", "")).lower() not in ("unique", "暗金")):
        return False
    return not worn.get("granted_skills") and not any(re.search(r"获得技能|赋予技能|Grants Skill|额外技能栏|[Jj]ewel [Ss]ocket|珠宝孔", str(line))
                   for line in worn.get("mods") or ())


def transition_search(s, attempted, force=False):
    """Compare affordable live alternatives before touching locks or proposing extra spend."""
    cap = None if s["budget"] is None else s["budget"] - spent(s)
    if cap is not None and cap <= 0:
        return
    targets = []
    minimum = 0
    for i, b in enumerate(s["bundles"]):
        if b["lock"] is not None:
            continue
        prices = [units(o.get("price_ex", 0)) for k, o in b["options"].items()
                  if k and k not in s["excluded"] and k not in s["paid"]
                  and not o.get("is_transitional") and not o.get("stale_reserved")
                  and (not s["level"] or o["req"].get("req_level", 0) <= s["level"])]
        floor = min(prices, default=None)
        if b.get("core") or b["required"]:
            minimum += floor or 0
        if (i not in attempted and (b.get("core") or (force and optional_unique(s,b)))
                and not b["entry"].get("swap_role") and not b["entry"].get("weapon")
                and b["slot"] not in ws.SWAPS and b["slot"] not in s.get("required_slots", ())
                and not (jewel_slot(b["slot"]) and "珠宝" in s.get("required_slots", ()))):
            targets.append((i, b, floor))
    for i, b, floor in targets:
        if not force and floor is not None and (cap is None or (minimum <= cap and floor <= cap * .65)):
            continue
        if any(k and k not in s["excluded"] and k not in s["paid"] and o.get("is_transitional")
               and (cap is None or units(o["price_ex"]) <= cap) for k, o in b["options"].items()):
            continue
        slot = b["slot"]
        base = ""
        if slot in ("主手武器", "副手"):
            # Never broaden a weapon to an arbitrary class or hand count.
            raw = b["entry"].get("base_type") or ""
            base = (sl._load_cn_items_index().get(raw.lower()) or {}).get("type")
            if not base:
                continue
            tiers = [[]]
        elif jewel_slot(slot):
            tiers = [[]]
        else:
            gaps = {k: max(0, 75 - s["base"][k] + b["options"][""]["own"][k]) for k in RES}
            spec = pe.transition_tiers(dict(b["entry"], slot=slot), gaps, s["profile"])
            if not spec:
                continue
            tiers = spec[2:]
        attempted.add(i)
        queries = []
        for mods in tiers:
            entry = dict(slot=slot, rarity="rare", name="过渡" + slot, mods=mods, base_type=base)
            query, _, _ = sl._build_trade2_query(entry, "starter", None, sl._load_cn_stats_map(),
                                                 {}, max_req_level=s["level"])
            if base:
                query["query"]["type"] = base
                query["query"]["filters"]["type_filters"]["filters"].pop("category", None)
            if query not in queries:
                queries.append(query)
        entry["mods"] = []
        if s.get("floors") and s.get("matrix"):
            # Reuse whole-build requirements with the rare query, never the unique name filter.
            bundles = list(s["bundles"])
            bundles[i] = dict(b, entry=entry, query=queries[0])
            routes = needs.directions(dict(s, bundles=bundles), sl._load_cn_stats_map(), sl._match_stat_id_and_val)
            focused = next((q for j, q in routes if j == i), None)
            if focused and focused not in queries:
                queries.insert(0, focused)
        for query in queries:
            if refill(s, [i], query, transition=entry) is False:
                return
            if any(k and k not in s["excluded"] and k not in s["paid"] and o.get("is_transitional")
                   and (cap is None or units(o["price_ex"]) <= cap * .35) for k, o in b["options"].items()):
                break


def transition_note(s, plan):
    deferred = []
    for b, key in zip(s["bundles"], plan["ids"]):
        if not b.get("core") or b["lock"] == "":
            continue
        o = b["options"][key]
        if key and not o.get("is_transitional"):
            continue
        action = "过渡装" if key else ("暂留空位" if o["name"] == "空位" else "保留现穿")
        deferred.append(f"{b['slot']}{action}，暂缓「{b['entry'].get('name') or '目标暗金'}」")
    if deferred:
        return "过渡方案：" + "；".join(deferred) + "。暂缺对应暗金的专属效果，依赖这些效果的技能或联动需另行确认。"
    return ""


def preview_resources(context, char, xml, cap):
    """Measure the buyer before search. Never commit a passive or oil from a preview."""
    if not xml or not char.get("passive_tree"):
        return
    import p2f_tree_optimizer as optimizer

    try:
        worn = context["worn"]
        state = dict(
            context,
            xml=xml,
            base=dict(context["base"]),
            level=char.get("level"),
            wegame_target=context.get("wegame_target"),
            bundles=[
                dict(slot=k, options={"": dict(v, name=v.get("name") or k)}) for k, v in worn.items() if v
            ],
        )
        state["tree_context"] = optimizer.snapshot(state, char)
        seed = state["tree_context"].get("seed")
        if not seed:
            return
        attributes.prepare(state)
        if state.get("attr_pool"):
            context.update(attr_pool=state["attr_pool"], base=state["base"])
        if cap and context.get("allow_anoint", True) and oils.eligible(worn.get("项链")):
            state["oil_market"] = oils.prices()
            if state["oil_market"].get("quotes"):
                candidates = oils.shortlist(state, seed, units(cap))
                if candidates:
                    context["oil_reserve_ex"] = candidates[0]["cost"] / 10
    except (OSError, ValueError, TypeError, RuntimeError, KeyError, AttributeError, ET.ParseError):
        # Missing measurements must not reduce the original market search.
        return


def repair_generic_jewels(s):
    """Rebind legacy unlocated requests only on a full market refresh."""
    from copy import deepcopy
    legacy = [b for b in s["bundles"] if generic_jewel(b["slot"])]
    if not legacy:
        return
    if any(b["lock"] for b in legacy):
        raise ValueError("旧单已购珠宝没有对应孔位，请先确认实际镶嵌位置并重新同步角色。")
    actual = [b for b in s["bundles"] if not generic_jewel(b["slot"])]
    worn = {b["slot"]:b["options"][""] for b in actual
            if b["lock"] == "" and b["options"][""].get("worn_jewel")}
    for b in legacy:
        for e in bind_jewel_requests([b["entry"]], worn):
            slot = e["slot"]
            target = next(x for x in actual if x["slot"] == slot)
            target.update(entry=e, query=deepcopy(b.get("query")), required=False,
                          lock=b["lock"], core=b.get("core", False))
            if b.get("scope_paused"):
                target["scope_paused"] = True
            worn.pop(slot)
    if not actual:
        raise ValueError("未取得可核实的珠宝孔，请先同步角色。")
    s.update(bundles=actual, current=None, proposal=None)
    s.pop("attr_pool", None)


@getattr(pob_engine, "warm_search", lambda fn: fn)
def replan(s, failed=None, retry=False, refresh=False):
    if refresh:
        repair_generic_jewels(s)
    if retry:
        upgrade_priorities(s)
    refresh_legacy_ratings(s)
    from p2f_purchase_solver import rune_choices
    for bundle in s["bundles"]:
        for option in bundle["options"].values():
            if "rune_choices" not in option and bundle["slot"] in augments.ARMOUR:
                choices = rune_choices(bundle["slot"], option, s["rates"])
                if choices:
                    option.update(rune_choices=choices, replaceable=choices[0])
    if "required_slots" not in s and "scope" in s:
        # Older orders promoted every suggested listing to mandatory, even before purchase.
        for b in s["bundles"]:
            if not jewel_slot(b["slot"]):
                b["required"] = False
        s["required_slots"] = []
    # Only keep the market snapshot in the order, never persist transient LP inputs.
    prior_plan=s.get("current") or {}
    prior_ids=prior_plan.get("ids") or []
    previous={b["slot"]:k for b,k in zip(s["bundles"],prior_ids)} if len(prior_ids)==len(s["bundles"]) else {}
    s.update(notice="", proposal=None, blocked=True)
    s.pop("reservation_candidate", None)
    s.pop("augment_info", None)
    check = s.get("panelCheck") or {}
    if check.get("attributeConflict"):
        s["notice"] += "现穿属性与国服不一致，请先核对天赋、技能和武器组。" + "、".join(check["attributeConflict"]) + "。"
    if (
        not s.get("jewels_only")
        and check.get("total") is not None
        and check.get("remaining") is not None
        and str(check.get("observed")) == str(int(check["total"]))
        and check["total"] > 0
        and (check["remaining"] >= 0 or not (s.get("tree_context") or {}).get("seed"))
        and not s.get("confirmed_reservation")
        and (s.get("floors") or s.get("goal") in ("cost", "value"))
    ):
        reserved = round(check["total"] - check["remaining"])
        if reserved > 0:
            s.setdefault("floors", {})
            s["floors"]["spirit"] = max(s["floors"].get("spirit", 0), reserved)
    try:
        attributes.prepare(s)
    except (OSError, ValueError, TypeError, RuntimeError, TimeoutError, KeyError, ET.ParseError):
        s["notice"] += "未取得属性点实算，按已知三维筛选。"
    for preference_row in s.get("preferences", []):
        if preference_row.get("id") == "explicit.stat_2704225257" and preference_row.get("slot", "") in ("", "胸甲", "项链"):
            preference_row["id"] = "explicit.stat_3981240776"
    refresh_pool_queries(s)
    if refresh:
        # Drop stale listings even when a market request fails. Rescue cannot use them either.
        for b in s["bundles"]:
            b["options"] = {k: o for k, o in b["options"].items()
                            if not k or k in s["paid"] or k == b["lock"] or o.get("owned_location")}
        s["current"] = None
        s.pop("oil_market", None)
        s.pop("augment_market", None)
        s["rates"] = sl._load_live_rune_and_socket_prices()
        s["_refresh"] = {b["slot"]: "failed" for b in s["bundles"] if b["lock"] is None}
    prepare_swap_roles(s, retry, failed)
    if refresh:
        refill(s, [i for i, b in enumerate(s["bundles"])
                   if b["lock"] is None and not b["entry"].get("swap_role")])
        status = s.pop("_refresh")
        errors = [slot for slot, state in status.items() if state != "ok"]
        empty = [b["slot"] for b in s["bundles"] if status.get(b["slot"]) == "ok"
                 and not any(k and k not in s["paid"] and k not in s["excluded"] and not o.get("owned_location")
                             for k, o in b["options"].items())]
        s["last_refresh"] = dict(time=time.strftime("%Y-%m-%d %H:%M:%S"), failed=errors, cached=[], empty=empty,
                                 count=len(status)-len(errors), total=len(status))
    if s.get("preferences") and (retry or s.get("searched_preferences") != s["preferences"]):
        expand_preferences(s)
        s["searched_preferences"] = s["preferences"]
    if s.get("floors"):
        if "matrix" not in s:
            s["matrix"] = needs.matrix(getattr(sys.modules.get("web_ui"), "DB", None))
        needs.configure(s, {"panelStats": s.get("observedStats")}, translated, SLOTS)
        if retry or s.get("searchedFloors") != s["floors"] or (failed is not None and not solve(s)):
            expand_market(s)
            s["searchedFloors"] = dict(s["floors"])
    if refresh or failed is not None or not s.get("current"):
        continuity_search(s, failed)
        if failed is None:
            deadline = time.monotonic() + depth.budget(s["profile"]).demand_seconds
            for i, query in joint.upper_band(s):
                options=s["bundles"][i]["options"]
                previous=set(options)
                if time.monotonic() >= deadline or refill(s, [i], query) is False:
                    break
                for k in options.keys()-previous:
                    options[k]["premium"]=True
    attempted = set()
    transition_search(s, attempted)
    rate_random_uniques(s)
    joint.reprice(s)
    import p2f_item_value
    try:
        p2f_item_value.rate(s)
    except (OSError, ValueError, KeyError, RuntimeError, TimeoutError, ET.ParseError):
        s["notice"] += "未完成同条件换装对比，已用本地评分初筛。"
    local = dict(s)
    if (s.get("tree_context") or {}).get("seed") and not s.get("jewels_only"):
        control = solve(s) or {"ids": [""] * len(s["bundles"]), "runes": []}
        try:
            local["_augments"] = augments.prepare(s, control)
            if local["_augments"]:
                local["augment_info"] = {
                    "tested": local["_augments"]["tested"],
                    "time": s["augment_market"]["time"],
                }
                local["augment_market"] = s["augment_market"]
                if local["_augments"]["attempted"] and not local["_augments"]["tested"]:
                    local["notice"] += "PoB 增幅器试算无可比结果，本轮仅比较属性和抗性。"
            else:
                local["notice"] += "增幅器缺少价格或有效档案，使用基础孔位方案。"
        except (ValueError, KeyError, OSError, TypeError, RuntimeError, ET.ParseError) as exc:
            print(f"[采购] 增幅器评估跳过 {exc}", flush=True)
            local["notice"] = "增幅器评估未完成，回退基础孔位方案。"
            local.pop("augment_info", None)
        try:
            import p2f_finishing

            if s.get("allow_finishing", True):
                local["_finishes"] = p2f_finishing.prepare(s, control)
        except (ValueError, KeyError, OSError, TypeError, RuntimeError, ET.ParseError) as exc:
            print(f"[采购] 确定性加工跳过 {exc}", flush=True)
            local["notice"] += "加工报价或实算不可用，已跳过。"
    local["_previous_selection"]=previous
    _plan_order(local, failed, retry and not refresh, attempted, refreshed=refresh)
    local.pop("_previous_selection",None)
    if (local.get("blocked") and local.get("xml") and not local.get("confirmed_reservation")
            and 1 <= (local.get("level") or 0) <= 80 and (local.get("tree_context") or {}).get("seed")
            and not local.get("_entry_reviewed")):
        transition_notice(local)
    local.pop("_entry_reviewed", None)
    local.pop("_finishes", None)
    local.pop("_augments", None)
    s.update(local)
    p = s.get("proposal") or s.get("current")
    if p and not s.get("final_tree"):
        actual = ((p.get("pob") or {}).get("after") or {}).get("resTotal") or []
        gaps = [
            label + f"{actual[i]:g}%"
            for i, (label, key) in enumerate(zip(("火抗", "冰抗", "电抗"), RES))
            if i < len(actual) and actual[i] is not None and actual[i] < 75 <= p["stats"][key]
        ]
        if gaps:
            p["verification_warning"] = (
                "PoB 复算" + "、".join(gaps) + "，低于采购估算。请核对角色快照与未封顶总抗后再购买。"
            )
            s["notice"] += p["verification_warning"]


def prefer_worn(s, candidate, plans):
    """Reject discretionary spending dominated by a verified, feasible keep plan."""
    if s.get("goal") not in ("balanced","offense","defense","value"):
        return candidate
    def keep(p):
        return all(not k or k == b["lock"] for k,b in zip(p["ids"],s["bundles"]))
    if keep(candidate) or any(b["required"] and b["lock"] is None for b in s["bundles"]):
        return candidate
    if candidate.get("utility_score") or candidate.get("preference_hits"):
        return candidate
    for other in plans:
        if not keep(other) or other["total"]>candidate["total"] or other.get("res_gaps"):
            continue
        delta = evidence.gain(other["pob"].get("after",{}),candidate["pob"].get("after",{}))
        if delta and max(delta)<=0:
            s["notice"] += "可选换装未提升 DPS 或 EHP，已保留现穿和已购装备。"
            return other
    return candidate


def previous_control(s, plans, prior):
    """Reprice a surviving selection and recalculate its runes and attribute choices."""
    if not prior or not any(prior.values()) or not set(prior).issubset(b["slot"] for b in s["bundles"]):
        return
    fixed = []
    for b in s["bundles"]:
        key = prior.get(b["slot"], "")
        if b["lock"] is not None and b["lock"] != key:
            return
        if key not in b["options"] or b["options"][key].get("stale_reserved"):
            return
        if key and (key in s["excluded"] or (key in s["paid"] and key != b["lock"])):
            return
        if not key and b["required"] and b["lock"] is None:
            return
        fixed.append(dict(b, lock=key))
    ids = [b["lock"] for b in fixed]
    if any(list(p["ids"]) == ids for p in plans):
        return
    alt = solve(dict(s, bundles=fixed))
    if (
        alt
        and not alt["deferred"]
        and not alt["removed_rune_lines"]
        and not alt["res_gaps"]
        and not alt["changes"]
        and not alt["extra"]
        and (s["budget"] is None or alt["total"] <= s["budget"])
    ):
        plans.append(alt)


def regular_control(s, plans):
    """Keep a normal-market comparison when new targeted hits displace the whole shortlist."""
    if not plans or not any(
        key and b["lock"] is None and (b["options"][key].get("replacement_probe") or b["options"][key].get("continuity_probe"))
        for b, key in zip(s["bundles"], plans[0]["ids"])
    ):
        return
    excluded = set(s["excluded"])
    excluded.update(k for b in s["bundles"] for k, o in b["options"].items()
                    if k and k not in s["paid"] and (o.get("replacement_probe") or o.get("continuity_probe")))
    alt = solve(dict(s, excluded=excluded))
    if (alt and not alt["deferred"] and not alt["removed_rune_lines"] and not alt["res_gaps"]
            and all(p["ids"] != alt["ids"] for p in plans)):
        plans.append(alt)


def rune_ring_trials(s, plans):
    """Test both the proposed basket and a control without discretionary purchases."""
    if not plans or s.get("goal") not in ("offense", "balanced", "value"):
        return
    anchor = plans[0]
    control = [key if b["required"] or b["lock"] is not None else ""
               for b, key in zip(s["bundles"], anchor["ids"])]
    if control != anchor["ids"]:
        ring_trials_at(s, plans, {"ids":control}, independent=True)
    ring_trials_at(s, plans, anchor)


def ring_trials_at(s, plans, anchor, independent=False):
    """Re-solve all socket costs while keeping non-ring slots at the chosen baseline."""
    if s.get("goal") not in ("offense", "balanced", "value") or not plans:
        return
    from p2f_purchase_solver import replacements
    selected = [b["options"][k] for b,k in zip(s["bundles"], anchor["ids"])]
    spare = sum(o.get("holes", 0) for o in selected)
    old = [r for o in selected for r in replacements(o)]
    fixed = [dict(b, lock=k) for b,k in zip(s["bundles"], anchor["ids"])]
    limits = depth.budget(s.get("profile"))
    seen = {tuple(p["ids"]) for p in plans}
    for i, b in enumerate(s["bundles"]):
        if b["slot"] not in ("左戒", "右戒") or b["lock"] is not None or b.get("core"):
            continue
        pool = []
        for key,o in b["options"].items():
            if not key or key in s["paid"] or key in s["excluded"] or o.get("stale_reserved"):
                continue
            if o.get("random_verified") is False:
                continue
            gaps = {}
            for stat in RES[:3]:
                base = s["base"][stat] + sum(x["delta"][stat] for x in selected) - selected[i]["delta"][stat]
                gaps[stat] = max(0, max(75,s.get("floors",{}).get(stat,0)) - base - o["delta"][stat])
            # An upper bound only. Each actual placement and price is checked by solve().
            if sum(gaps.values()) > 22 * spare + sum(22-r["amount"] for r in old if r["stat"] in gaps):
                continue
            attack = sum((int(m[1])+int(m[2]))/2 for line in o.get("mods", [])
                         if (m:=re.search(r"攻击附加\s*(\d+)\s*[-–]\s*(\d+).*伤害", line)))
            if not attack:
                continue
            trial = (o.get("fit") or {}).get("trial") or {}
            life = (o.get("global_stats") or {}).get("life", 0)
            if not life:
                life = sum(int(m[1]) for line in o.get("mods",[]) if (m:=re.search(r"\+(\d+) 生命上限",line)))
            score = attack + o.get("offense_score", 0) + 2*trial.get("dps",0) + min(life, 100)*.12
            # Reserve trials for rings that fit without an attack-speed or socket tax.
            # The native PoB check still decides actual sustain and survivability.
            speed = any("攻击速度" in line for line in o.get("mods", []))
            pool.append((speed, bool(sum(gaps.values())), -score, o.get("price_ex",0), key))
        ranked = sorted(pool, key=lambda row: row[2:])
        steady = sorted(pool)
        if independent or not any(anchor["ids"]):
            ranked = list(dict.fromkeys(row for pair in zip(steady, ranked) for row in pair))
        built = 0
        for *_,key in ranked[:limits.probes*3]:
            if len(plans) >= limits.final_plans or built >= limits.probes:
                break
            bundles = fixed.copy()
            bundles[i] = dict(b, lock=key)
            if tuple(x["lock"] for x in bundles) in seen:
                continue
            oil = anchor.get("anoint")
            cap = s["budget"]
            if cap is not None and oil:
                cap -= oil["cost"]
                if cap <= 0:
                    continue
            alt = solve(dict(s, bundles=bundles, budget=cap))
            if not alt or alt["res_gaps"] or alt["deferred"]:
                continue
            if oil:
                alt.update(anoint=oil, total=alt["total"]+oil["cost"])
            plans.append(alt)
            seen.add(tuple(alt["ids"]))
            built += 1


def single_upgrades(s, plans):
    """Re-solve promising measured swaps against worn gear and paid locks."""
    if s.get("goal") not in ("balanced", "offense", "defense"):
        return
    limit = depth.budget(s.get("profile")).probes
    candidates = []
    fixed = [dict(b, lock=b["lock"] or "") for b in s["bundles"]]
    for i, b in enumerate(s["bundles"]):
        if b["lock"] is not None or b["slot"] in ws.SWAPS:
            continue
        for key, o in b["options"].items():
            trial = (o.get("fit") or {}).get("trial")
            if not key or not trial or key in s["excluded"] or key in s["paid"]:
                continue
            d, e = trial["dps"], trial["ehp"]
            cost = units(o.get("price_ex", 0))
            if min(d, e) < 0 or max(d, e) <= 0 or (s["budget"] is not None and cost + spent(s) > s["budget"]):
                continue
            fit = o["fit"]
            # Reserve the limited single-item trials for swaps that already fit.
            # A risky item may still be recovered by the joint solver.
            penalty = bool(fit.get("swap_risk") or fit.get("swap_gaps"))
            candidates.append(((penalty, -evidence.net(d, e, cost, s)), cost, i, key))
    seen = {tuple(p["ids"]) for p in plans}
    count = 0
    for _, _, i, key in sorted(candidates)[:limit * 3]:
        bundles = fixed.copy()
        bundles[i] = dict(bundles[i], lock=key)
        ids = tuple(b["lock"] for b in bundles)
        if ids in seen:
            continue
        alt = solve(dict(s, bundles=bundles))
        if not alt or alt["deferred"] or alt["removed_rune_lines"] or alt["res_gaps"]:
            continue
        plans.append(alt)
        seen.add(ids)
        count += 1
        if count >= limit:
            break


def transition_notice(s):
    import p2f_entry_transition as entry
    import p2f_tree_optimizer as tree
    seed = s["tree_context"]["seed"]
    s["_entry_reviewed"] = True
    plan = {"ids": [b["lock"] or "" for b in s["bundles"]], "runes": []}
    try:
        xml = tree.variant(tree.locked_xml(dict(s, current=plan)), set(map(str, seed["node_ids"])),
                           set(), attributes.layout(seed, plan))
        protected = (s.get("profile") or {}).get("core_skills") or []
        choice = entry.suggest(xml, s["level"], protected)
        if choice:
            s["reservation_candidate"] = dict(transition=choice, skill=entry.describe(choice),
                    remaining=choice["remaining"], level=s["level"], protected=protected)
    except (KeyError, TypeError, OSError, ValueError, RuntimeError, ET.ParseError):
        s["notice"] += "未完成低等级过渡复核，技能配置保留。"


def reservation_notice(s, plan=None):
    """Show a what-if on the final selected equipment without changing any skills."""
    seed = (s.get("tree_context") or {}).get("seed")
    if not seed:
        return
    import p2f_tree_optimizer as tree

    if 1 <= (s.get("level") or 0) <= 80 and not s.get("confirmed_reservation"):
        if not s.get("_entry_reviewed"):
            transition_notice(s)
        return
    baseline = plan or {"ids": [b["lock"] or "" for b in s["bundles"]], "runes": []}
    try:
        xml = tree.variant(
            tree.locked_xml(dict(s, current=baseline)),
            set(map(str, seed["node_ids"])),
            set(),
            attributes.layout(seed, baseline),
        )
        suggestions = joint.spirit_review(xml, max(14, 2 * depth.budget(s.get("profile")).per_slot + 2))
        if suggestions and not s.get("confirmed_reservation"):
            first = suggestions[0]
            if first["remaining"] >= 0:
                s["reservation_candidate"] = first
            scope = "换装后" if plan is not None else "保留现穿与已购装备时"
            s["notice"] += (
                f"{scope}，PoB 试算停用「{first['skill']}」可释放 {first['released']:g} 精魂，"
                f"剩余 {first['remaining']:g}。请核对功能依赖，未自动停用。"
            )
    except (OSError, ValueError, KeyError, RuntimeError, TypeError, ET.ParseError):
        s["notice"] += "未能复核技能保留，未自动关闭技能。"


def verified_plan(s, p):
    # Enumerate only a small local shortlist. Never unlock a purchase on a failed PoB check.
    effort = depth.budget(s.get("profile"))
    search_end = time.monotonic() + effort.final_seconds
    import p2f_incumbent as incumbent
    plans = [p]
    seed = (s.get("tree_context") or {}).get("seed")
    compare_jewels = any(b["options"][""].get("worn_jewel") and b["lock"] is None for b in s["bundles"])
    if seed and s.get("xml") and not (p["changes"] or p["extra"] or p["deferred"]):
        if s.get("goal") in ("balanced", "offense", "defense","value"):
            optional = [i for i, (b, key) in enumerate(zip(s["bundles"], p["ids"]))
                        if key and b["lock"] is None and not b["required"]
                        and b["slot"] not in ws.SWAPS and not b["entry"].get("swap_role")
                        and (not b.get("core") or jewel_slot(b["slot"]) or b["options"][""].get("name") != "空位")
                        and not (b["slot"] == "项链" and p.get("anoint")
                                 and not oils.eligible(b["options"][""]))]
            # Re-solve socket/attribute constraints, keeping all other item IDs fixed.
            # Include a genuine no-spend baseline even if the upgrade carries a new oil.
            if optional and not any(b["required"] and b["lock"] is None for b in s["bundles"]):
                fixed = [dict(b,lock=b["lock"] or "") for b in s["bundles"]]
                keep = solve(dict(s,bundles=fixed))
                if keep and not keep["res_gaps"] and not keep["removed_rune_lines"] and not keep["deferred"]:
                    plans.append(keep)
            for drop in [[i] for i in optional] + ([optional] if len(optional) > 1 else []):
                fixed = [dict(b, lock="" if i in drop else key)
                         for i, (b, key) in enumerate(zip(s["bundles"], p["ids"]))]
                reduced = dict(s, bundles=fixed)
                if p.get("anoint") and s["budget"] is not None:
                    reduced["budget"] -= p["anoint"]["cost"]
                keep = solve(reduced)
                if not keep or keep["deferred"] or keep["removed_rune_lines"] or keep["res_gaps"]:
                    continue
                add_bonus(reduced, keep)
                if p.get("anoint"):
                    keep["anoint"] = p["anoint"]
                    keep["total"] += p["anoint"]["cost"]
                if s["budget"] is None or keep["total"] <= s["budget"]:
                    if not any(v["ids"]==keep["ids"] and v["total"]==keep["total"] for v in plans):
                        plans.append(keep)
        previous_control(s,plans,s.get("_previous_selection"))
        regular_control(s, plans)
        rune_ring_trials(s, plans)
        single_upgrades(s, plans)
        if s.get("goal") in ("balanced", "offense", "defense", "value"):
            portfolio.seeds(s, plans, search_end)
        # A low-cost feasible set can survive PoB verification when offensive picks fail.
        if (s.get("goal") != "cost" and len(plans) < depth.budget(s.get("profile")).final_plans
                and any(b["required"] and b["lock"] is None for b in s["bundles"])):
            cheap = solve(dict(s, goal="cost"))
            if cheap and not cheap["deferred"] and not any(r["ids"] == cheap["ids"] for r in plans):
                plans.append(cheap)
        joint.complementary(s, plans)
        effort = depth.budget(s.get("profile"))
        for _ in range(min(effort.per_slot, effort.final_plans - len(plans))):
            if time.monotonic() >= search_end:
                break
            alt = solve(dict(s, _rejected=[r["ids"] for r in plans]))
            if not alt or alt["deferred"]:
                break
            add_bonus(s, alt)
            plans.append(alt)
    replays = list(incumbent.restore(s,s.get("verified_controls",[]))) if seed and s.get("xml") else []
    plans[1:1] = replays
    unique = {}
    for row in plans:
        unique.setdefault(portfolio.signature(row), row)
    plans = list(unique.values())
    batch = simulate(s, p, plans[1:]) if len(plans) > 1 else simulate(s, p)
    if not batch and len(plans) > effort.final_plans:
        plans = plans[:effort.final_plans]
        batch = simulate(s, p, plans[1:])
    if not batch and replays and len(plans)>2:
        plans=[p,*[r for r in replays if portfolio.signature(r)!=portfolio.signature(p)]]
        batch=simulate(s,p,plans[1:])
    if not batch and len(plans) > 1:
        plans = [p]
        batch = simulate(s, p)
    primary = any(b["slot"] == "主手武器" and b["entry"].get("weapon") for b in s["bundles"])

    def review(plan, rows, key):
        plan["pob"] = (
            {"before": rows["before"], "after": rows[key]} if key in rows and "before" in rows else {}
        )
        errors = needs.verify(s, plan) + attributes.check(s, plan)
        if rows and not plan["pob"]:
            errors.append("缺少该组合的 PoB 复核结果")
        if any(isinstance(v, dict) and v.get("unverified_skill") for v in plan["pob"].values()):
            errors.append("PoB 主输出与目标技能组不符，请核对主技能")
        if plan["pob"] and seed and s.get("goal") in ("balanced", "offense", "defense", "value"):
            before, after = plan["pob"]["before"], plan["pob"]["after"]
            if before.get("main_skill") != after.get("main_skill"):
                errors.append("换装前后主技能不一致")
            old_set = before.get("attributes", {}).get("P2FWeaponSet")
            new_set = after.get("attributes", {}).get("P2FWeaponSet")
            if old_set and new_set and old_set != new_set:
                errors.append("换装前后主技能的实际武器组不同，无法确认收益")
        return errors

    verified = []
    for i, plan in enumerate(plans):
        errors = review(plan, batch, f"alt{i - 1}" if i else "after")
        if not errors and (not any(plan is r for r in replays) or (plan["pob"] and bridge.safe(s,plan))):
            verified.append(plan)
    balance = (batch.get("before", {}).get("metrics") or {}).get("SpiritUnreserved")
    if seed and balance is not None and not (p["changes"] or p["extra"] or p["deferred"]):
        # Add cost and spirit controls alongside the original candidates, never replace them untested.
        guided = []
        try:
            economy = staged.economical(s, balance)
            if economy and not any(economy["ids"] == q["ids"] and economy["transfers"] == q["transfers"]
                                   and economy["runes"] == q["runes"] for q in plans):
                guided.append(economy)
            controls = list(staged.candidates(s, balance))
            controls.extend(staged.conservative(s, balance))
            measured = staged.economical(s, balance, measured=True)
            if measured:
                controls.append(measured)
            balances = (v["pob"]["after"].get("metrics", {}).get("SpiritUnreserved")
                        for v in verified if v.get("pob"))
            if balance < 0 or not any(n is not None and n >= 0 for n in balances):
                for direction in staged.complementary_goals(s):
                    controls.extend(staged.candidates(dict(s, goal=direction), balance, include_cost=False))
            for alt in controls:
                if not any(all(alt.get(k) == q.get(k) for k in ("ids", "runes", "transfers", "anoint"))
                           for q in plans + guided):
                    guided.append(alt)
        except ValueError as exc:
            if "求解超时" not in str(exc):
                raise
            s["notice"] += "精魂组合求解超时，保留已复核方案。"
        if guided:
            checks = simulate(s, guided[0], guided[1:])
            if checks.get("before"):
                for i, alt in enumerate(guided):
                    if not review(alt, checks, "after" if not i else f"alt{i-1}"):
                        verified.append(alt)
                    plans.append(alt)
    joint_cache = {"swap_shortfall": any(
        (((v.get("pob") or {}).get("after") or {}).get("metrics",{}).get("SpiritUnreserved") or 0)<0
        for v in plans)}

    def step_for(alt):
        if (s.get("floors") or alt["total"]<=spent(s)
                or not portfolio.feasible(s,dict(alt,res_gaps={}))
                or joint.mechanism_review(s,alt) or augments.invalid_placements(s,alt)):
            return None
        return staged.progress(alt["pob"]["before"],alt["pob"]["after"])

    steps = []
    def test_controls(seconds):
        if not (batch.get("before") and bridge.eligible(s)) or p["changes"] or p["extra"]:
            return
        try:
            seen_plans = {portfolio.signature(v) for v in plans}
            controls = [v for v in bridge.panel_controls(s,batch["before"],seconds,joint_cache)
                        if portfolio.signature(v) not in seen_plans]
            if controls:
                for phase in range(2):
                    checks = simulate(s,controls[0],controls[1:])
                    if not checks.get("before"):
                        s["notice"] += "联合调整未取得 PoB 结果，保留常规候选。"
                        break
                    for i,alt in enumerate(controls):
                        plans.append(alt)
                        if review(alt,checks,"after" if not i else f"alt{i-1}"):
                            continue
                        if bridge.safe(s,alt):
                            verified.append(alt)
                        elif step:=step_for(alt):
                            alt.update(progress=step,unverified=True)
                            steps.append(alt)
                    if phase:
                        break
                    controls = list(bridge.corrections(s,controls,joint_cache.get("sockets"),
                                                       time.monotonic()+min(12,seconds)))
                    if not controls:
                        break
        except (KeyError,ValueError,TypeError,OSError,RuntimeError,ET.ParseError) as exc:
            s["notice"] += "联合调整未完成，保留常规候选。"
            print(f"[采购] 联合调整跳过 {exc}",flush=True)
    test_controls(effort.final_seconds)
    rounds = []
    if seed and batch and s.get("goal") in ("offense", "defense", "balanced", "value") and portfolio.feasible(s,p):
        for _ in range(1 if effort is depth.LOW else 2):
            children = portfolio.refine(s, plans, portfolio.frontier(verified), search_end)
            if not children:
                break
            checks = simulate(s, children[0], children[1:])
            if not checks.get("before"):
                break
            rounds.append(len(children))
            for i, alt in enumerate(children):
                if not review(alt, checks, "after" if not i else f"alt{i-1}"):
                    verified.append(alt)
    if (
        seed
        and batch
        and s.get("profile", {}).get("affix_pools")
        and not (p["changes"] or p["extra"] or p["deferred"])
    ):
        effort = depth.budget(s["profile"])
        deadline = time.monotonic() + effort.demand_seconds
        seen = {tuple(plan["ids"]) for plan in plans}
        searched = set()
        refreshed = False
        for _ in range(effort.feedback_rounds):
            if time.monotonic() >= deadline:
                break

            def improved(plan):
                pob = plan["pob"]
                change = evidence.gain(pob.get("before", {}), pob.get("after", {}))
                return (
                    change
                    and min(change) >= 0
                    and max(change) > 0
                    and not evidence.tradeoffs(pob["before"], pob["after"])
                )

            if any(improved(plan) and not joint.mechanisms(s, plan) for plan in verified):
                # One bounded repair query for a rejected but stronger measured candidate.
                if effort is depth.LOW or searched or not any(
                    joint.deficits(v["pob"]["before"], v["pob"]["after"])
                    and (portfolio.measured(v) or (0,))[0] > 0 for v in verified if v.get("pob")
                ):
                    break
            route = joint.next_feedback(s, plans, searched)
            if not route or time.monotonic() >= deadline:
                break
            i, key, query, relaxed = route
            searched.add((i, key, relaxed))
            b = s["bundles"][i]
            old_keys = set(b["options"])
            if refill(s, [i], query) is False:
                break
            added = b["options"].keys() - old_keys - set(s["excluded"]) - set(s["paid"])
            refreshed |= bool(added)
            if not added or time.monotonic() >= deadline:
                continue
            joint.reprice(s)
            # Require a new hit in this slot, let the integer solver compensate elsewhere.
            restricted = list(s["bundles"])
            restricted[i] = dict(
                b, required=True, options={k: o for k, o in b["options"].items() if not k or k in added}
            )
            try:
                alt = staged.economical(dict(s, bundles=restricted), balance) if key == "budget" else None
                if not alt:
                    alt = solve(dict(s, bundles=restricted, _spirit_balance=balance))
                if not alt and balance is not None:
                    alt = solve(dict(s, bundles=restricted))
            except ValueError as exc:
                if "求解超时" not in str(exc):
                    raise
                s["notice"] += "补查组合求解超时，保留已复核结果。"
                break
            if (
                not alt
                or alt["deferred"]
                or alt["res_gaps"]
                or tuple(alt["ids"]) in seen
            ):
                continue
            if time.monotonic() >= deadline:
                break
            retries = [alt]
            if key in ("spirit_repair","spread_repair","resource_repair","continuity_repair") and balance is not None and balance<0:
                for control in staged.conservative(dict(s, bundles=restricted),balance):
                    if tuple(control["ids"]) not in seen and control["ids"] != alt["ids"]:
                        retries.append(control)
                        break
                    if time.monotonic() >= deadline:
                        break
            checked = simulate(s, alt, retries[1:]) if len(retries)>1 else simulate(s, alt)
            if "after" not in checked or "before" not in checked:
                break
            for j, candidate in enumerate(retries):
                seen.add(tuple(candidate["ids"]))
                errors = review(candidate, checked, "alt0" if j else "after")
                plans.append(candidate)
                if not errors:
                    verified.append(candidate)
        if refreshed and "variants" in joint_cache:
            # Reuse the same skill and tree probes, but solve with all fresh listings.
            test_controls(effort.demand_seconds)
        if searched:
            s["notice"] += f"按 PoB 实测缺口补查 {len(searched)} 次。"
    if "variants" in joint_cache and not s.get("accepted_swap"):
        extras=list(bridge.complement(s,verified,joint_cache["variants"]))
        if extras:
            checks=simulate(s,extras[0],extras[1:])
            if checks.get("before"):
                for i,alt in enumerate(extras):
                    plans.append(alt)
                    if not review(alt,checks,"after" if not i else f"alt{i-1}") and bridge.safe(s,alt):
                        verified.append(alt)
    if seed and not any((v.get("pob", {}).get("after", {}).get("metrics", {}).get("SpiritUnreserved") or 0) >= 0
                        and v.get("pob") and not joint.deficits(v["pob"].get("before", {}), v["pob"].get("after", {}))
                        for v in verified):
        # One retry only. Never persist the measured shortfall as a user requirement.
        for plan in plans:
            if plan["changes"] or plan["extra"] or plan["deferred"]:
                continue
            correction = staged.correction(s, plan, balance)
            if correction is None:
                continue
            alt = solve(correction)
            if alt and not alt["deferred"]:
                add_bonus(s, alt)
                checked = simulate(s, alt)
                if checked.get("after", {}).get("attributes") and "before" in checked:
                    errors = review(alt, checked, "after")
                    plans.append(alt)
                    if not errors:
                        verified.append(alt)
                        s["notice"] += "已按 PoB 实测缺口联合调整属性、抗性和精魂并复核。"
            break
    if seed and batch:
        # Never let a simulation with oversubscribed Spirit displace an affordable wearable plan.
        ready = [v for v in verified if (v["pob"]["after"].get("metrics", {}).get("SpiritUnreserved") or 0) >= 0
                 and not v.get("res_gaps")]
        if bridge.eligible(s):
            for v in verified:
                if v.get("res_gaps") and v.get("pob") and (step:=step_for(v)):
                    v.update(progress=step,unverified=True)
                    steps.append(v)
        healthy = [v for v in ready if v.get("pob") and bridge.safe(s,v)] if bridge.eligible(s) and "budget" in s else []
        if healthy:
            verified = healthy + [v for v in ready if v["total"]==spent(s) and v.get("pob")
                                  and not joint.deficits(v["pob"]["before"],v["pob"]["after"]).keys()
                                  & {"fire","cold","light","spirit","str","dex","int"}]
        elif steps:
            verified = [max(steps,key=lambda v:(v["progress"]["reduced"],-v["total"]))]
        elif ready:
            verified = ready
        elif balance is not None and not s.get("floors") and not s.get("jewels_only") and not (p["changes"] or p["extra"]):
            for alt in staged.candidates(s, balance, partial=True):
                check = simulate(s, alt)
                if not check.get("before") or review(alt, check, "after") or joint.mechanisms(s, alt):
                    continue
                step = staged.progress(check["before"], check["after"])
                if step and alt["total"] > spent(s):
                    alt["progress"] = step
                    alt["unverified"] = True
                    plans.append(alt)
                    verified = [alt]
                    break
    if not verified:
        s["notice"] += "PoB 复核未通过，已暂停采购。" + "、".join(errors)
        spirit = (batch.get("before", {}).get("metrics") or {}).get("SpiritUnreserved")
        if spirit is not None and spirit < 0:
            s["notice"] += f"。现穿已缺 {-spirit:g} 精魂，请先核对常驻技能和武器组的保留配置。"
            reservation_notice(s)
        return None
    if len(verified) < len(plans):
        s["notice"] += f"PoB 已排除 {len(plans) - len(verified)} 套未达标组合。"
    safe = [v for v in verified if not joint.mechanisms(s,v)]
    if safe and len(safe) < len(verified):
        s["notice"] += "已优先保留现有技能、暗金效果和偷取来源。"
        verified = safe
    plan = verified[0]
    if primary or compare_jewels or len(plans) > 1:
        if primary and not batch:
            s["notice"] += "武器尚无可用 PoB 复算，面板 DPS 不代表技能输出。"
        elif batch and s.get("goal") in ("balanced", "offense", "defense", "value"):
            for v in verified:
                v["utility_score"] = sum(roles.score(b["entry"]["swap_role"], b["options"][key], s)
                                         for b, key in zip(s["bundles"], v["ids"]) if b["entry"].get("swap_role"))
            if s.get("preferences"):
                for v in verified:
                    v["preference_hits"] = sum(min(r["matched"], r["count"]) for r in prefs.progress(s, v))
            if s["goal"] != "value":
                front = portfolio.frontier(verified)
                import p2f_premium
                comparison={}
                plan = weapons.pob_choice(front, s["goal"], budget=s.get("budget"),
                                          premium_cash=p2f_premium.available(s),comparison=comparison)
                if comparison:
                    plan["marginal_comparison"]=comparison
    plan = prefer_worn(s,plan,verified)
    if batch and seed:
        if delta:=plan.get("marginal_comparison"):
            s["notice"] += (f"已选较低价组合。更高价方案需多花 {delta['extra_ex']:,.1f} E，"
                            f"预计 DPS {delta['dps']:+.2f}%、EHP {delta['ehp']:+.2f}%，增益未达加价门槛。")
        plan["search_report"] = dict(tried=len(plans), verified=len(verified),
                                     frontier=len(portfolio.frontier(verified)), refinement=rounds)
    if all(not k or k == b["lock"] for b, k in zip(s["bundles"], plan["ids"])):
        for alt in verified:
            if alt is plan or alt["total"] <= plan["total"]:
                continue
            before = plan.get("pob", {}).get("after", {})
            after = alt.get("pob", {}).get("after", {})
            change = evidence.gain(before, after)
            risks = evidence.tradeoffs(before, after)
            if change and min(change) >= 0 and max(change) > 0 and risks:
                s["notice"] += (f"已保留现穿。换装可提高 DPS {change[0]:.1f}%、EHP {change[1]:.1f}%，"
                                + "但" + "，".join(risks) + "。")
                break
    if p.get("oil_note") and not plan.get("oil_note"):
        plan["oil_note"] = p["oil_note"]
    if plan.get("pob") and seed:
        plan["pob"]["steady"] = True
        plan["pob"]["margins"] = []
        for v in verified:
            diff = [i for i, (x, y) in enumerate(zip(plan["ids"], v["ids"])) if x != y]
            if len(diff) != 1 or v["ids"][diff[0]] or bool(v.get("anoint")) != bool(plan.get("anoint")):
                continue
            gain = evidence.gain(v["pob"].get("after", {}), plan["pob"]["after"])
            if gain:
                plan["pob"]["margins"].append(dict(slot=s["bundles"][diff[0]]["slot"],
                    dps=round(gain[0], 2), ehp=round(gain[1], 2), cost=plan["total"]-v["total"]))
    if any(row["source"] == "估算" for row in plan["checks"]):
        s["notice"] += "部分门槛缺少 PoB 核验，仅按装备差值估算，请在购买前确认。"
        plan["unverified"] = True
    if seed and "budget" in s and plan.get("pob") and bridge.safe(s,plan):
        saved = incumbent.record(s,plan)
        if saved:
            s["verified_controls"] = [saved] + [r for r in s.get("verified_controls",[])
                                                 if r["digest"] != saved["digest"]][:3]
    return plan


def expand_coverage(s):
    """Bounded cross-slot recovery before asking the user to unlock purchases."""
    if not s.get("profile") or s.get("jewels_only"):
        return None
    effort = depth.budget(s["profile"])
    deadline = time.monotonic() + effort.demand_seconds
    count = 0
    for i, query in pe.planner.coverage_routes(s):
        if count >= 2 * effort.single_slot or time.monotonic() >= deadline:
            break
        if refill(s, [i], query) is False:
            break
        count += 1
        if count % effort.per_slot == 0:
            plan = solve(s)
            if plan and not plan.get("deferred"):
                s["notice"] += f"补查双抗、属性与抗性组合 {count} 次，已找到可复核方案。"
                return plan
    if count:
        s["notice"] += f"已补查双抗、属性与抗性组合 {count} 次。"
        return solve(s)
    return None


def _plan_order(s, failed, retry, attempted, refreshed=False):
    retried = set()
    if retry:
        retried.update(
            i for i, b in enumerate(s["bundles"]) if b["lock"] is None and b["entry"].get("weapon")
        )
        retried.update((s.get("current") or {}).get("deferred", []))
        retried.update(
            i
            for i, key in enumerate((s.get("current") or {}).get("ids", []))
            if not key and s["bundles"][i]["lock"] is None
        )
    p = solve(s)
    retried = {i for i in retried if not s["bundles"][i]["entry"].get("swap_role")}
    if (failed is not None and not s["bundles"][failed]["entry"].get("swap_role")
            and (not p or p.get("deferred") or not p["ids"][failed])):
        retried.add(failed)
    if retried:
        refill(s, sorted(i for i in retried if s["bundles"][i]["lock"] is None))
        rate_random_uniques(s)
        p = solve(s)
    if not p:
        eligible = [i for i, b in enumerate(s["bundles"]) if b["lock"] is None]
        remaining = [] if refreshed else [i for i in eligible if i not in retried]
        if remaining:
            refill(s, remaining)
            rate_random_uniques(s)
            p = solve(s)
    if not p:
        previous = len(attempted)
        transition_search(s, attempted, force=True)
        if len(attempted) > previous:
            p = solve(s)
    if not p and (s.get("tree_context") or {}).get("seed") and s.get("profile", {}).get("affix_pools"):
        # No first solution means there is no after-state for verified_plan to inspect.
        # Probe actual locked items before relaxing anything.
        locked = {"ids": [b["lock"] or "" for b in s["bundles"]], "runes": [], "points": dict.fromkeys(ATTR, 0)}
        check = simulate(s, locked)
        if check.get("after"):
            effort = depth.budget(s["profile"])
            end = time.monotonic() + effort.demand_seconds
            searched = set()
            for _ in range(effort.feedback_rounds):
                route = joint.next_feedback(s, [{"pob": check}], searched)
                if not route or time.monotonic() > end:
                    break
                i, key, query, relaxed = route
                searched.add((i, key, relaxed))
                if refill(s, [i], query) is False:
                    break
                joint.reprice(s)
                p = solve(s)
                if p:
                    break
            if searched:
                s["notice"] += f"按锁定装备实测缺口补查 {len(searched)} 次。"
    if not p:
        p = expand_coverage(s)
    if not p and bridge.eligible(s) and s.get("augment_market"):
        # Try a priced resource repair before proposing a shortfall or breaking a lock.
        try:
            pool = bridge.resources(s)
            if pool:
                p = solve(dict(s,_augments=pool,_optional_stage=True))
        except (ValueError,KeyError,OSError,RuntimeError) as exc:
            s["notice"] += "资源补缺试算未完成。"
            print(f"[采购] 资源补缺跳过 {exc}",flush=True)
    if not p:
        # An explicitly requested slot without any offer cannot be fixed by selling other gear.
        missing = [
            b["slot"]
            for b in s["bundles"]
            if b["required"]
            and not jewel_slot(b["slot"])
            and b["lock"] is None
            and not any(key and key not in s["excluded"] for key in b["options"])
        ]
        if (
            not missing
            and eligible
            and all(jewel_slot(s["bundles"][i]["slot"]) for i in eligible)
            and not any(
                key and key not in s["excluded"] and key not in s["paid"]
                for i in eligible
                for key in s["bundles"][i]["options"]
            )
        ):
            s["notice"] += "暂无可用珠宝挂单，已保留原装备，可稍后重算。"
            return
        if missing:
            s["notice"] += "暂无可用挂单：" + "、".join(missing) + "。已保留现有装备，可稍后重算。"
            return
        if not s.get("floors") and s.get("xml") and (s.get("tree_context") or {}).get("seed"):
            p = next(staged.candidates(s, (s.get("attr_pool") or {}).get("spirit"), partial=True), None)
        if not p and not s.get("floors"):
            p = solve(s, allow_shortfall=True)
    if not p and bridge.eligible(s):
        import p2f_transition_path as path
        if path.entry_budget(s):
            # No ordinary seed exists. Probe the actual locked setup before any rescue.
            keep={"ids":[b["lock"] or "" for b in s["bundles"]],"runes":[],"points":dict.fromkeys(ATTR,0)}
            before=simulate(s,keep).get("after")
            if before:
                probes=bridge.panel_controls(s,before,depth.budget(s.get("profile")).final_seconds)
                if probes:
                    p=probes[0]
    if not p and ((s.get("panelCheck") or {}).get("remaining") or 0) < 0 and not s.get("confirmed_reservation"):
        reservation_notice(s)
    if not p:
        # Only now may the solver consider replacing owned equipment.
        refill(s, [i for i, b in enumerate(s["bundles"]) if b["lock"] is not None])
        p = solve(s, rescue=True)
        if not p and not s.get("floors"):
            p = solve(s, rescue=True, allow_shortfall=True)
    if not p:
        demands = "、".join(f"{needs.LABELS[k]}≥{v}" for k, v in s.get("floors", {}).items())
        s["notice"] += (
            "已取得的挂单中未找到同时满足穿戴、孔位、三元素抗性和整套需求的组合。已保留全部锁定。" + demands
        )
        return
    if p.get("deferred") and not any(p["ids"]):
        s["notice"] += "暂无符合要求的珠宝挂单，保留现穿，空孔待补。"
    add_bonus(s, p)
    try:
        p = oils.compete(s, p, add_bonus)
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, ET.ParseError) as exc:
        print(f"[采购] 涂油比较跳过 {exc}", flush=True)
        p["oil_note"] = "涂油计算未完成，未追加材料费用。"
    if s.get("floors") or ((s.get("tree_context") or {}).get("seed") and s.get("xml")) or any(b["entry"].get("weapon") or b["options"][""].get("worn_jewel") for b in s["bundles"]):
        p = verified_plan(s, p)
        if p is None:
            return
    else:
        p["pob"] = simulate(s, p)
    if any(isinstance(row, dict) and row.get("unverified_skill") for row in p["pob"].values()):
        p["unverified"] = True
        s["notice"] += "主技能组未通过 PoB 核验，不能确认输出收益。"
    if (p.get("progress") or p.get("res_gaps")) and p.get("pob") and (s.get("tree_context") or {}).get("seed"):
        pair = p["pob"]
        step = staged.progress(pair.get("before", {}), pair.get("after", {}))
        if step and not joint.mechanisms(s, p):
            p["progress"] = step
            gaps = "、".join(f"{label}差{v:g}%" for label, v in zip(("火抗","冰抗","电抗"), step["after"]) if v)
            s["notice"] += f"分阶段补抗，缺口共减少 {step['reduced']:g} 个百分点。仍有{gaps}，请确认后再采购。"
        else:
            s["notice"] += "未验证出无损补抗方案，请核对剩余缺口。"
        p["unverified"] = True
    check_protection(s, p)
    if p.get("goal_risk") and not (p["changes"] or p["extra"] or p.get("unverified")):
        # One local retry, no market fetch or relaxation of purchase locks.
        alt = solve(dict(s, goal="balanced"), allow_shortfall=bool(p["res_gaps"]))
        if (
            alt
            and alt["ids"] != p["ids"]
            and len(alt["deferred"]) <= len(p["deferred"])
            and not alt["removed_rune_lines"]
            and sum(alt["res_gaps"].values()) <= sum(p["res_gaps"].values())
        ):
            alt["pob"] = simulate(s, alt)
            check_protection(s, alt)
            if (
                not alt.get("goal_notice")
                and not any(isinstance(row, dict) and row.get("unverified_skill") for row in alt["pob"].values())
                and not needs.verify(s, alt)
                and not attributes.check(s, alt)
                and not any(row["source"] == "估算" for row in alt["checks"])
            ):
                p = alt
                p["goal_notice"] = "优先方案会降低受保护指标，已改用通过 PoB 对比的均衡方案。"
    if (s.get("tree_context") or {}).get("seed") and p.get("pob"):
        risks = evidence.tradeoffs(p["pob"].get("before", {}), p["pob"].get("after", {}), confirm=True)
        change = evidence.gain(p["pob"].get("before", {}), p["pob"].get("after", {}))
        if change and min(change) < -.001 and not any("DPS " in msg for msg in risks):
            risks.append(f"DPS {change[0]:+.2f}%、EHP {change[1]:+.2f}%")
        if risks:
            p["unverified"] = True
            p["tradeoffs"] = risks
            s["notice"] += "PoB 复核需确认取舍：" + "，".join(risks) + "。"
    if ((p.get("pob") or {}).get("after", {}).get("metrics", {}).get("SpiritUnreserved") or 0) < 0:
        p["unverified"] = True
        reservation_notice(s, p)
    if (s.get("panelCheck") or {}).get("attributeConflict") and any(
        key and b["lock"] is None for b,key in zip(s["bundles"],p["ids"])
    ):
        p["unverified"] = True
        s["notice"] += "属性差异可能引起多买，确认前保留现穿及已购装备。"
    p["mechanisms"] = joint.mechanism_review(s, p)
    issues = [r["message"] for r in p["mechanisms"]]
    if issues:
        s["notice"] += "；".join(issues) + "。"
        p["unverified"] = True
    uncertain = [b["slot"] for b, key in zip(s["bundles"], p["ids"])
                 if key and b["lock"] is None and b["options"][key].get("random_verified") is False]
    if uncertain:
        p["unverified"] = True
        s["notice"] += "、".join(uncertain) + "的随机暗金未验证出足够收益，请核对指定需求后再确认。"
    if (p.get("pob") and (s.get("tree_context") or {}).get("seed")
            and evidence.steady(s["xml"]) != s["xml"]):
        conditional_preview(s, p)
    if p.get("joint_setup"):
        s.pop("reservation_candidate",None)
        s["_entry_reviewed"]=True
    if p.get("joint_setup") or p["changes"] or p["extra"] or p["removed_rune_lines"] or p.get("goal_risk") or p.get("unverified"):
        s["proposal"] = p
    else:
        accept_plan(s, p)


def conditional_preview(s, plan):
    """Show imported conditions after selection, never as evidence for purchasing."""
    import p2f_tree_optimizer as tree
    import p2f_pob_calc as pc

    seed = s["tree_context"]["seed"]
    try:
        xml = tree.variant(tree.locked_xml(dict(s, current=plan)),
                           set(map(str, seed["node_ids"])), set(), attributes.layout(seed, plan))
        xml=bridge.apply(xml,plan.get("joint_setup"))
        scenarios = [dict(id="imported", xml=xml)]
        root = ET.fromstring(evidence.steady(xml))
        for node in root.iter("Input"):
            if node.get("name") == "multiplierRage":
                node.set("number", "1")
                scenarios.append(dict(id="oneRage", xml=ET.tostring(root, encoding="unicode")))
                break
        result = pc.batch_what_if_pob_xml(xml, scenarios, timeout_sec=12)
        if result.get("ok"):
            for k, row in result["batch"].items():
                if evidence.gain(plan["pob"]["after"], row) is not None:
                    plan["pob"][k] = row["dps_after"]
    except (OSError, ValueError, RuntimeError, KeyError, ET.ParseError):
        return


def fully_paid(s):
    """Use actual locks, including legacy orders blocked by a later failed replan."""
    plan = s.get("current") or {}
    ids = plan.get("ids") or []
    bundles = s.get("bundles") or []
    paid = s.get("paid") or {}
    return bool(
        paid and not s.get("proposal") and not plan.get("deferred")
        and len(ids) == len(bundles) and set(filter(None, ids)) == set(paid)
        and all(not key or (b.get("lock") == key and key not in s.get("excluded", []))
                for b, key in zip(bundles, ids))
    )


def new_order_error(s, rebuild=False):
    if s.get("rev") in JOBS:
        return "当前订单正在优化天赋，本次采购未执行。请等待计算完成。"
    if not rebuild and (s.get("paid") or s.get("retired")) and not fully_paid(s):
        return "当前订单仍有已购记录和未完成事项，本次采购未执行。可以继续原单，或告诉专家按新条件重建采购单。"
    return ""


def publish_order(s, start_rev, rebuild=False):
    """Never replace the previous order until the new solve is ready and still current."""
    with LOCK:
        previous = read()
        if previous.get("rev") != start_rev:
            raise ValueError("采购进度已变化，保留最新操作。")
        if error := new_order_error(previous, rebuild):
            raise ValueError(error)
        if rebuild and previous and not (s.get("proposal") or (s.get("current") and not s.get("blocked"))):
            raise ValueError("新条件未求出可用方案，原采购单和已购记录已保留。" + str(s.get("notice") or ""))
        if previous and (rebuild or fully_paid(previous)):
            archive = "history-" + previous["rev"]
            save(previous, archive)
            s["previous_order"] = archive
        save(s)


def create(
    bundles,
    char,
    targets,
    tier,
    budget,
    prior,
    extra,
    modifiers,
    profile,
    league,
    currency,
    div,
    chaos,
    db,
    build,
    selected,
    start_rev,
    required_slots=(),
    floors=None,
    rebuild=False,
):
    import p2f_snapshot_integrity as integrity
    integrity.require(char.get("snapshot_integrity") or {})
    idx = sl._load_requirements_index()
    tree = sl._compute_ai_tree_attr_adjustment() if char.get("ok") else {}
    base = {**dict.fromkeys(ATTR + RES, 0), **char.get("attrs", {}), **char.get("res", {})}
    profile = dict(profile, search_depth=profile.get("search_depth", read("scope").get("search_depth", "low")))
    overrides = resistance.validate(read("scope").get("uncapped", {}))
    for k, v in overrides.items():
        if v < base[k]:
            raise ValueError("未封顶总抗不能低于角色生效抗性，请核对采购范围中的输入。")
    base.update(overrides)
    for k in ATTR:
        base[k] += tree.get("fixed_delta", {}).get(k, 0)
    import p2f_character_snapshot as cs
    xml = ROOT / "last_pob_debug.xml"
    s = {
        "bundles": [],
        "floors": needs.validate(floors if floors is not None else read("scope").get("floors", {})),
        "preferences": read("scope").get("preferences", []),
        "matrix": needs.matrix(db),
        "observedStats": char.get("panelStats") or {},
        "tier": tier,
        "character": char.get("name", ""),
        "character_snapshot": char.get("character_snapshot"),
        "character_fetched_at": char.get("character_fetched_at"),
        "build": build,
        "paid": {},
        "retired": [],
        "excluded": [],
        "base": base,
        "reportedRes": dict(char.get("res") or {}),
        "manualRes": overrides,
        "prior": units(prior),
        "budget": None if budget is None else units(budget),
        "rates": sl._load_live_rune_and_socket_prices(),
        "level": char.get("level", 0),
        "flex": max(0, tree.get("delta_flex_pts", 0) // 5),
        "adaptive": modifiers.get("adaptive_capability", False),
        "modifiers": modifiers,
        "profile": profile,
        "league": league,
        "currency": currency,
        "div": div,
        "chaos": chaos,
        "extra": extra or {},
        "xml": cs.reference_xml(xml),
        "wegame_target": (cs.WG_TARGET.get() or {}).get("character_snapshot"),
        "scope": selected,
        "required_slots": list(required_slots),
        "allow_owned": read("scope").get("allow_owned", True),
        "allow_finishing": read("scope").get("allow_finishing", True),
        "allow_anoint": read("scope").get("allow_anoint", True),
        "current": None,
        "timestamp": time.time(),
    }
    set_goal(s, profile.get("goal_request", preference()))
    worn = {ws.canonical(k): v for k, v in char.get("slots", {}).items()}
    known = {slot_of(e): e for e in targets}
    # Include even occupied sockets outside the search scope in the PoB baseline.
    for slot, jewel in worn.items():
        if jewel_slot(slot) and not any(slot_of(b["entry"]) == slot for b in bundles):
            bundles.append({"entry": target(slot, jewel), "slot_key": slot, "fixed": True, "options": []})
    for slot in [*SLOTS, *ws.SWAPS]:
        if slot in worn and not any(slot_of(b["entry"]) == slot for b in bundles):
            e = known.get(slot) or target(slot, worn[slot])
            query = sl._build_trade2_query(
                e, tier, db, sl._load_cn_stats_map(), sl._load_cn_items_index(), max_req_level=s["level"]
            )[0]
            bundles.append(
                {"entry": e, "slot": slot, "slot_key": slot, "query": query, "fixed": True, "options": []}
            )
    jewels_only = any(not b.get("fixed") for b in bundles) and all(
        b.get("fixed") or jewel_slot(slot_of(b["entry"])) for b in bundles
    )
    s["jewels_only"] = jewels_only
    for bundle in bundles:
        e = bundle["entry"]
        slot = slot_of(e)
        fixed = bundle.get("fixed") or bundle.get("purchased")
        core = str(e.get("rarity", "")).lower() == "unique" and not bundle.get("already_owned")
        b = {
            "slot": slot,
            "key": bundle["slot_key"],
            "entry": e,
            "query": bundle.get("query"),
            "search_rounds": (bundle.get("live_info") or {}).get("rounds", 1),
            "exploration": (bundle.get("live_info") or {}).get("exploration"),
            "lock": "" if fixed else None,
            "required": not fixed
            and (
                slot in required_slots
                or (jewel_slot(slot) and ("珠宝" in required_slots or (slot not in worn and (jewels_only or slot in selected))))
            ),
            "options": {},
            "core": core,
        }
        keep = dict(worn.get(slot) or {"name": "空位", "mods": []})
        ratings = pe._score_worn_item(worn.get(slot), slot, offense_profile=profile)
        for field in ("quality", "offense_score", "defense_score"):
            keep[field] = ratings[field]
        add_option(s, b, keep, idx, True)
        for o in list(bundle["options"][1:]) + list(bundle.get("pool", [])):
            if core and o.get("is_transitional") and (fixed or slot in required_slots
                    or (jewel_slot(slot) and "珠宝" in required_slots)):
                continue
            add_option(s, b, o, idx)
        s["bundles"].append(b)
    import p2f_owned

    p2f_owned.include(s, idx)
    import p2f_tree_optimizer as optimizer

    try:
        s["tree_context"] = optimizer.snapshot(s, char)
    except (ValueError, KeyError, AttributeError, OSError, ET.ParseError) as exc:
        s["tree_context"] = {"error": str(exc)}
    if overrides or char.get("panelStats"):
        s["panelCheck"] = {"observed": (char.get("panelStats") or {}).get("精魂")}
        try:
            optimizer.calibrate_worn(s, char)
        except (ValueError, KeyError, AttributeError, OSError, ET.ParseError):
            pass  # The panel explicitly reports the missing calibration.
    replan(s)
    with LOCK:
        try:
            publish_order(s, start_rev, rebuild)
        except ValueError as exc:
            return {"ok": False, "purchase_panel": False, "error": str(exc)}
        settings = read("scope")
        if s["preferences"] and settings.get("preferences") == s["preferences"]:
            settings.pop("preferences")
            save(settings, "scope")
        if settings.get("floors") and all(
            s["floors"].get(k, 0) >= v for k, v in settings["floors"].items()
        ):
            settings.pop("floors")
            save(settings, "scope")
        if overrides and settings.get("uncapped") == overrides:
            settings.pop("uncapped")
            save(settings, "scope")
    return summary(s)


def summary(s):
    msg = "采购面板已更新。"
    if s["proposal"]:
        msg = "采购面板有待确认的调整方案。"
    elif s["blocked"]:
        msg = s["notice"]
    elif (s.get("current") or {}).get("deferred"):
        msg = f"采购面板已更新，{len(s['current']['deferred'])} 个珠宝孔待补。"
        msg += "其余可继续购买。" if any(s["current"]["ids"]) else "保留现穿，无需新购。"
    elif s.get("current") and not any(s["current"]["ids"]):
        msg = "无需购买装备，保留现穿与空位。请核对加工、增幅器和涂油。"
    plan = s.get("proposal") or s.get("current")
    if plan and (s.get("proposal") or not s["blocked"]) and transition_note(s, plan):
        msg += transition_note(s, plan) + "请简述影响及升级顺序，不列清单。"
    return {
        "ok": True,
        "purchase_panel": True,
        "scope": s["scope"],
        "budget_e": s["budget"] / 10 if s["budget"] is not None else None,
        "blocked": s["blocked"],
        "previous_archived": bool(s.get("previous_order")),
        "status": ("旧单及已购记录已归档，新单独立计费。" if s.get("previous_order") else "") + msg,
        "preferences": prefs.progress(s, s.get("proposal") or s.get("current")),
        "optimization_goal": goals.GOALS[s.get("goal", "balanced")],
        "goal_source": s.get("goal_source", "默认"),
        "goal_notice": (s.get("proposal") or s.get("current") or {}).get("goal_notice", ""),
        "instruction": "仅简述采购策略，不输出清单、表格、装备明细或市集链接。",
    }


def order_key(s, p, i):
    # Count only direct substitutes keeping other choices, sockets and points unchanged.
    b = s["bundles"][i]
    key = p["ids"][i]
    if key in s["paid"]:
        return (-1, i)
    old = b["options"][key]
    count = 0
    for k, o in b["options"].items():
        if not k or o.get("stale_reserved") or k in p["ids"] or k in s["excluded"] or k in s["paid"]:
            continue
        if o["holes"] < old["holes"] or (s["level"] and o["req"].get("req_level", 0) > s["level"]):
            continue
        if s["budget"] is not None and p["total"] + units(o["price_ex"] - old["price_ex"]) > s["budget"]:
            continue
        stats = {a: p["stats"][a] + o["delta"][a] - old["delta"][a] for a in ATTR + RES}
        if min(stats[a] for a in RES[:3]) < 75:
            continue
        if any(
            (
                stats[a]
                if a in RES
                else p.get("achieved", {}).get(a, 0)
                + o.get("global_stats", {}).get(a, 0)
                - old.get("global_stats", {}).get(a, 0)
            )
            < v
            for a, v in s.get("floors", {}).items()
        ):
            continue
        gear = [
            v["options"][k if j == i else vkey] for j, (v, vkey) in enumerate(zip(s["bundles"], p["ids"]))
        ]
        gear.append({"own": {}, "req": {"req_" + a: s["extra"].get(a, 0) for a in ATTR}})
        if all(
            max(stats[t] - item["own"].get(t, 0) for t in (ATTR if s["adaptive"] else (a,)))
            >= item["req"].get("req_" + a, 0)
            for item in gear
            for a in ATTR
            if item["req"].get("req_" + a)
        ):
            count += 1
    return (count, i)


def view(s):
    result = {
        "slots": SCOPE_SLOTS,
        "allowOwned": read("scope").get("allow_owned", True),
        "allowFinishing": read("scope").get("allow_finishing", True),
        "ownedNote": s.get("owned_note", ""),
        "reservationCandidate": s.get("reservation_candidate"),
        "confirmedReservation": s.get("confirmed_reservation"),
        "nextDepth": read("scope").get("search_depth", "low"),
        "searchDepth": s.get("profile", {}).get("search_depth", "low") if s else "low",
        "allowAnoint": read("scope").get("allow_anoint", True),
        "scope": scope(),
        "rev": s.get("rev"),
        "goals": goals.GOALS,
        "weaponTypes": list(weapons.CATEGORIES),
        "floorLabels": needs.LABELS,
        "weights": [{"name": pe.wa._STAT_CN.get(k, k), "weight": w,
                     "gain": s["profile"].get("marginal", {}).get("gains", {}).get(k)}
                    for k, w in sorted(s.get("profile", {}).get("stat_weights", {}).items(), key=lambda kv: -kv[1])],
        "weightSkill": s.get("profile", {}).get("marginal", {}).get("skill"),
        "weightPools": s.get("profile", {}).get("affix_pools"),
        "purchaseBias": s.get("profile", {}).get("purchase_bias", {}),
        "nextPreferences": read("scope").get("preferences", []),
        "preferences": prefs.progress(s, s.get("proposal") or s.get("current")),
        "nextFloors": read("scope").get("floors", {}),
        "floors": s.get("floors", {}),
        "preference": preference(),
        "uncapped": read("scope").get("uncapped", {}),
        "goal": s.get("goal", "balanced"),
        "goalSource": s.get("goal_source", "默认"),
        "goalRequest": s.get("profile", {}).get("goal_request", "auto"),
    }
    if not s:
        return result
    result["unlocatedJewel"] = any(generic_jewel(b["slot"]) for b in s["bundles"])
    result["snapshotLevel"] = s.get("level")
    result["snapshotTime"] = s.get("character_fetched_at")
    if s.get("character"):
        import p2f_wegame_importer as wg
        latest = wg.load_saved_my_character(refresh=False)
        ov = latest.get("overview") or {}
        if latest.get("ok") and (s.get("level") != ov.get("level") or s.get("character") != ov.get("name")
                or (s.get("character_snapshot") and latest.get("character_snapshot") != s["character_snapshot"])):
            result["otherSnapshot"] = dict(level=ov.get("level"), time=ov.get("fetched_at"))
    result["finalTree"] = s.get("final_tree")
    result["treeStatus"] = JOBS.get(s["rev"], "")
    result["treeError"] = s.get("tree_error", "")
    result["lockedJewels"] = list((s.get("tree_context") or {}).get("jewels", []))
    for b in s["bundles"]:
        keep = b["options"][""]
        if keep.get("worn_jewel"):
            result["lockedJewels"].append(f"{b['slot']} · {keep['name']} · " + " / ".join(keep["mods"]))
    p = s.get("proposal") or s.get("current")
    result.update(
        chaos=s["chaos"],
        character=s["character"],
        build=s["build"],
        div=s["div"],
        budget=s["budget"],
        spent=spent(s),
        notice=s["notice"] + (transition_note(s, p) if p and (s.get("proposal") or not s["blocked"]) else ""),
        lastRefresh=s.get("last_refresh"),
        pending=bool(s["proposal"]),
        blocked=s["blocked"],
        rows=[],
        deferred=[],
        fixed=[],
        empty=[],
        retired=s["retired"],
        changes=[],
        planScope=s["scope"],
        orderOptions=dict(owned=s.get("allow_owned", True), finishing=s.get("allow_finishing", True),
                          anoint=s.get("allow_anoint", True)),
        orderSlots=list(dict.fromkeys("珠宝" if jewel_slot(b["slot"]) else b["slot"] for b in s["bundles"])),
        fullyPaid=fully_paid(s),
        previousArchived=bool(s.get("previous_order")),
        searches=[dict(b["exploration"],slot=b["slot"]) for b in s["bundles"] if b.get("exploration")],
        relaxed=[f"{b['slot']} · {b['search_rounds']} 轮" for b in s["bundles"] if not b.get("exploration") and b.get("search_rounds", 1) > 1],
        requiredSlots=[k for k in s.get("required_slots", [])
                       if not s["scope"] or k in s["scope"] or (jewel_slot(k) and "珠宝" in s["scope"])],
        manualRes=s.get("manualRes", {}),
        panelCheck=s.get("panelCheck"),
        affixIssues=[],
        rawWornRes=s.get("rawWornRes", {}),
        limitedRes=[
            k
            for k in RES
            if k not in s.get("manualRes", {})
            and (s.get("reportedRes") or s.get("base", {})).get(k, 0) >= 75
        ],
    )
    if not p:
        result["fixed"] = [
            b["slot"] + " · " + b["options"][""]["name"]
            for b in s["bundles"]
            if b["lock"] == "" and b["options"][""]["name"] != "空位"
        ]
        return result
    if augments.invalid_placements(s, p):
        result.update(
            blocked=True,
            pending=False,
            finalTree=None,
            notice="旧方案把武器宝石孔当作增幅器孔，请重算剩余装备。",
        )
        return result
    if oils.conflicts(s, p):
        result.update(blocked=True, pending=False, finalTree=None,
                      notice=f"旧方案涂油「{p['anoint']['name']}」与目标天赋树重复，请重算剩余装备。已购记录保留。")
        return result
    pob = p.get("pob") or {}
    result["transition"] = p.get("progress")
    result["jointSetup"] = bridge.describe(p.get("joint_setup") or {}) if s.get("proposal") else ""
    result["acceptedSwap"] = (s.get("accepted_swap") or {}).get("label")
    result["tradeoffs"] = p.get("tradeoffs", [])
    result["manaBalance"] = evidence.mana_balance((pob.get("after") or {}).get("metrics") or {})
    if not (s.get("blocked") or p.get("unverified") or p.get("changes") or p.get("extra")):
        result["efficiency"] = evidence.efficiency(
            pob.get("before") or {}, pob.get("after") or {}, p.get("total", 0) / 10
        )
    result["checks"] = p.get("checks", [])
    result["searchReport"] = p.get("search_report", {})
    result["mechanisms"] = p.get("mechanisms", [])
    result["augmentInfo"] = s.get("augment_info")
    result["finishes"] = p.get("finishes", [])
    result["anoint"] = p.get("anoint")
    original = ((s.get("tree_context") or {}).get("seed") or {}).get("attr_choices", {})
    result["transfers"] = [dict(node=k, old=original.get(k), new=v) for k, v in p.get("transfers", {}).items()]
    result["oilNote"] = p.get("oil_note", "")
    result["placements"] = p.get("placements", [])
    result["notice"] += p.get("goal_notice", "")
    if p.get("res_gaps") and not p.get("progress"):
        labels = {"fire": "火", "cold": "冰", "light": "电"}
        gap = "、".join(f"{labels[k]}抗差 {v:g}%" for k, v in p["res_gaps"].items())
        result["notice"] += f"补抗后仍未满 75%，{gap}。"
        if any(b["options"][key].get("unknown_sockets") for b, key in zip(s["bundles"], p["ids"])):
            result["notice"] += "部分装备孔位未知，请重新同步角色后生成清单。"
    result["deferred"] = [s["bundles"][i]["slot"] for i in p.get("deferred", [])]
    result.update({k: p[k] for k in ("stats", "points", "sockets", "runes", "total", "extra", "pob")})
    for change in p["changes"] if s["proposal"] else []:
        i = change["i"]
        b = s["bundles"][i]
        old = change["old"]
        result["changes"].append(
            {
                "slot": b["slot"],
                "name": b["options"][old]["name"],
                "paid": s["paid"].get(old),
                "resale": change["resale"],
                "loss": change["loss"],
                "new": b["options"][p["ids"][i]]["name"],
            }
        )
    for i in sorted(range(len(p["ids"])), key=lambda j: order_key(s, p, j) if p["ids"][j] else (9999, j)):
        b = s["bundles"][i]
        key = p["ids"][i]
        o = b["options"][key]
        result["affixIssues"].extend(dict(issue, slot=b["slot"]) for issue in affixes.audit(o))
        role = b["entry"].get("swap_role")
        if not key:
            if role and not roles.eligible(role, o):
                result["notice"] += f" {b['slot']}未满足功能需求（{role['skill'] or role['base']}），保留原状。"
            if o["name"] != "空位":
                result["fixed"].append(b["slot"] + " · " + o["name"])
            elif i not in p.get("deferred", []):
                result["empty"].append(b["slot"])
            continue
        result["rows"].append(
            {
                "i": i,
                "slot": b["slot"],
                "name": o["name"],
                "mods": o["mods"],
                "function": roles.label(role, o) if role and roles.eligible(role, o) else "",
                "contribution": " · ".join(
                    f"{needs.LABELS[a]} {amount:+g}"
                    for a in s.get("floors", {})
                    if (amount := (o["own"] if a in RES else o.get("global_stats", {})).get(a, 0))
                    and b["slot"] in SLOTS
                ),
                "weapon": o.get("weapon"),
                "owned": o.get("owned_location"),
                "price": s["paid"].get(key, units(o["price_ex"])),
                "paid": key in s["paid"],
                "dead": key in s["excluded"],
                "url": o.get("exact_trade_url") or o.get("trade_url") or "",
                "tag": o.get("req_tag", ""),
                "fit": o.get("fit"),
            }
        )
    return result


def money(body):
    v = units(body.get("amount"))
    if v <= 0:
        raise ValueError("请输入大于零的 E 金额。")
    return v


JOBS = {}


def start_tree(s):
    import p2f_tree_optimizer as optimizer

    if s.get("blocked") or s.get("proposal") or not s.get("current"):
        raise ValueError("请先处理未完成的换装方案。")
    ids = s["current"]["ids"]
    if (
        len(ids) != len(s["bundles"])
        or not ids
        or any(
            key and (key not in s["paid"] or b["lock"] != key or key in s["excluded"])
            for b, key in zip(s["bundles"], ids)
        )
    ):
        raise ValueError("还有未确认购买的装备或珠宝。")
    if s.get("tree_context", {}).get("error"):
        raise ValueError(s["tree_context"]["error"])
    if not s.get("tree_context", {}).get("seed"):
        raise ValueError("缺少角色天赋或目标 PoB 快照，请导入角色和目标 PoB 后生成新计划。")
    rev = s["rev"]
    JOBS[rev] = "正在锁定装备、珠宝与符文"

    def progress(text):
        with LOCK:
            JOBS[rev] = text

    def worker():
        try:
            result = optimizer.optimize(s, progress)
            with LOCK:
                if read().get("rev") != rev:
                    return
                s["final_tree"] = result
                s.pop("tree_error", None)
                save(s)
                optimizer.publish(s, result)
        except Exception as exc:
            with LOCK:
                if read().get("rev") == rev:
                    s["tree_error"] = str(exc)[:220]
                    save(s)
        finally:
            with LOCK:
                JOBS.pop(rev, None)

    threading.Thread(target=worker, name="P2F-PoB-tree", daemon=True).start()


def apply_order_scope(s, body):
    """Edit this order without replacing its paid ledger or another order's defaults."""
    slots = validate_scope(body["slots"])
    before = set(s["scope"] or SCOPE_SLOTS)
    allowed = set(slots or SCOPE_SLOTS)
    manual = resistance.validate(body.get("uncapped", s.get("manualRes", {})))
    reported = s.get("reportedRes", {})
    raw = s.get("rawWornRes") or {}
    if manual != s.get("manualRes", {}):
        for key in set(s.get("manualRes", {})) | set(manual):
            if key in manual and manual[key] < reported.get(key, 0):
                raise ValueError("未封顶总抗不能低于角色生效抗性。")
            s["base"][key] = manual.get(key, reported.get(key, 0))
        s["manualRes"] = manual
        s["resCorrection"] = [
            f"{manual[k] - raw[k]:+g}% to {element} Resistance"
            for k, element in zip(resistance.KEYS, resistance.ELEMENTS)
            if k in manual and raw.get(k) is not None and manual[k] != raw[k]
        ]
    for field, param in (("allow_owned","allowOwned"), ("allow_finishing","allowFinishing"),
                         ("allow_anoint","allowAnoint")):
        if param in body:
            s[field] = body[param] is True
    available = set()
    for b in s["bundles"]:
        part = "珠宝" if jewel_slot(b["slot"]) else b["slot"]
        available.add(part)
        if b["lock"]:
            continue
        if part not in allowed:
            if b["lock"] is None:
                b.update(lock="", scope_paused=True, prior_required=b["required"], required=False)
        elif b["lock"] == "" and (b.get("scope_paused") or part not in before):
            if not b.get("query"):
                db = getattr(sys.modules.get("web_ui"), "DB", None)
                b["query"] = sl._build_trade2_query(
                    b["entry"], s["tier"], db, sl._load_cn_stats_map(), sl._load_cn_items_index(),
                    max_req_level=s["level"])[0]
            if not b.get("query"):
                raise ValueError(f"{b['slot']} 缺少可用的市集查询，请补充目标装备。")
            b["lock"] = None
            b["required"] = b.pop("prior_required", False)
            b.pop("scope_paused", None)
    missing = [k for k in slots if k not in available and k not in before]
    if missing:
        raise ValueError("本单没有以下部位的角色或目标数据，请重新生成方案：" + "、".join(missing))
    s["scope"] = slots
    active = [b for b in s["bundles"] if b["lock"] is None]
    s["jewels_only"] = bool(active) and all(jewel_slot(b["slot"]) for b in active)
    for b in s["bundles"]:
        b["options"] = {k:o for k,o in b["options"].items()
                        if not k or k in s["paid"] or k == b["lock"] or not o.get("owned_location")}
    s.pop("owned_note", None)
    s.pop("attr_pool", None)


def apply_conditions(s, body):
    goal = body.get("goal", s["profile"].get("goal_request", "auto"))
    preferences = prefs.validate(body["preferences"], SCOPE_SLOTS) if "preferences" in body else s.get("preferences", [])
    floors = needs.validate(body["floors"]) if "floors" in body else s.get("floors", {})
    search = depth.validate(body.get("searchDepth", s["profile"].get("search_depth", "low")))
    changed = (search != s["profile"].get("search_depth", "low") or goal != s["profile"].get("goal_request", "auto") or
               preferences != s.get("preferences", []) or floors != s.get("floors", {}))
    set_goal(s, goal)
    s["profile"]["search_depth"] = search
    s.update(preferences=preferences, floors=floors)
    return changed


def action(body):
    with LOCK:
        s = read()
        if body.get("rev") != s.get("rev"):
            raise ValueError("采购进度已更新，请按最新面板操作。")
        cmd = body["action"]
        if cmd == "scope":
            save(
                {
                    "slots": validate_scope(body["slots"]),
                    "search_depth": depth.validate(body.get("searchDepth", read("scope").get("search_depth", "low"))),
                    "preferences": prefs.validate(body.get("preferences", read("scope").get("preferences", [])), SCOPE_SLOTS),
                    "allow_owned": body.get("allowOwned", read("scope").get("allow_owned", True)) is True,
                    "allow_finishing": body.get(
                        "allowFinishing", read("scope").get("allow_finishing", True)
                    )
                    is True,
                    "allow_anoint": body.get("allowAnoint", read("scope").get("allow_anoint", True))
                    is True,
                    "uncapped": resistance.validate(
                        body.get("uncapped", read("scope").get("uncapped", {}))
                    ),
                    "floors": needs.validate(body.get("floors", read("scope").get("floors", {}))),
                    "goal": goals.validate_goal(body.get("goal", preference())),
                },
                "scope",
            )
            return view(s)
        if not s:
            raise ValueError("暂无采购计划。")
        if s["rev"] in JOBS:
            raise ValueError("PoB 正在计算，请等待本轮完成。")
        if cmd in ("finish", "accept", "buy", "miss") and any(generic_jewel(b["slot"]) for b in s["bundles"]):
            raise ValueError("旧单存在未定位珠宝，收益可能虚高，请先应用条件并重新查价。")
        if cmd in ("finish", "accept", "buy") and oils.conflicts(s, s.get("proposal") or s.get("current")):
            raise ValueError("旧方案涂油与目标天赋树重复，请先重算剩余装备。")
        if cmd in ("finish", "accept", "buy") and augments.invalid_placements(
            s, s.get("proposal") or s.get("current")
        ):
            raise ValueError("旧方案误用宝石孔，请先重算剩余装备。")
        if cmd == "finish":
            if (s.get("proposal") or s.get("current") or {}).get("progress"):
                raise ValueError("过渡方案仍有抗性缺口，请先重算下一阶段。")
            if (s.get("current") or {}).get("deferred") and body.get("allow_partial") is not True:
                raise ValueError("仍有待补珠宝，请先确认是否按当前已购方案计算。")
            if not s.get("final_tree"):
                start_tree(s)
            return view(s)
        if cmd == "reopen":
            s.pop("final_tree", None)
            s.pop("tree_error", None)
            save(s)
            return view(s)
        if cmd == "replan" and (augments.invalid_placements(s, s.get("current")) or oils.conflicts(s, s.get("current"))):
            s.pop("final_tree", None)
        if s.get("final_tree") and cmd != "archive":
            raise ValueError("已锁定最终方案。需要修改时请先返回采购。")
        s.pop("tree_error", None)
        if cmd == "archive":
            save(s, "history-" + s["rev"])
            (DATA / "active.json").unlink()
            return view({})
        if cmd in ("confirm_reservation", "reset_reservation"):
            apply_conditions(s, body)
            if cmd == "confirm_reservation":
                choice = s.get("reservation_candidate")
                if not choice or choice["remaining"] < 0 or s.get("confirmed_reservation"):
                    raise ValueError("请先复核技能保留")
                if choice.get("transition") and choice["level"] != s["level"]:
                    raise ValueError("角色等级已变化，请重新试算")
                joint.apply_reservation(s["xml"], choice)
                s["confirmed_reservation"] = choice
            else:
                bridge.reset(s)
            s.pop("attr_pool", None)
            replan(s, retry=True, refresh=True)
        elif cmd == "accept" and s["proposal"]:
            p = s["proposal"]
            bridge.confirm(s,p)
            # Future simulations already use the confirmed reservation and seed.
            p.pop("joint_setup",None)
            if p["extra"]:
                s["budget"] += p["extra"]
            for item in p["changes"]:
                b = s["bundles"][item["i"]]
                old = item["old"]
                if old and b["options"][old].get("owned_location"):
                    s["paid"].pop(old, None)
                    s["excluded"].append(old)
                elif old:
                    s["retired"].append(
                        {
                            "name": b["options"][old]["name"],
                            "slot": b["slot"],
                            "cost": s["paid"].pop(old),
                            "listing": old,
                        }
                    )
                    s["excluded"].append(old)
                b["lock"] = None
            accept_plan(s, p)
        elif cmd == "cancel" and s["proposal"]:
            s["proposal"] = None
            s["notice"] = "已保留原锁定。失效挂单仍排除，请调整预算或重算。"
        elif cmd in ("goal", "replan", "increase"):
            if cmd == "increase":
                if s["budget"] is None:
                    raise ValueError("本单不限预算。")
                s["budget"] += money(body)
            apply_conditions(s, body)
            if cmd == "replan" and "slots" in body:
                apply_order_scope(s, body)
            if s.get("league") and s.get("allow_owned", True):
                import p2f_owned

                p2f_owned.include(s, sl._load_requirements_index())
            replan(s, retry=True, refresh=True)
        elif cmd in ("buy", "undo", "miss") and not s["proposal"] and s["current"]:
            p = s["current"]
            i = int(body["i"])
            if not 0 <= i < len(s["bundles"]):
                raise ValueError("部位不存在。")
            key = p["ids"][i]
            b = s["bundles"][i]
            if not key or key in s["excluded"]:
                raise ValueError("挂单已失效。")
            if cmd == "undo" and b["lock"] == key:
                original = units(b["options"][key]["price_ex"])
                p["total"] += original - s["paid"].pop(key)
                b["lock"] = None
                part = "珠宝" if jewel_slot(b["slot"]) else b["slot"]
                outside = bool(s.get("scope")) and part not in s["scope"] and b["slot"] not in s["scope"]
                if outside:
                    b.update(lock="", scope_paused=True, prior_required=b["required"], required=False)
                if outside or s["blocked"] or (s["budget"] is not None and p["total"] > s["budget"]):
                    replan(s, retry=True, refresh=True)
            elif cmd == "buy" and b["lock"] is None and not s["blocked"]:
                actual = 0 if b["options"][key].get("owned_location") else money(body)
                s["paid"][key] = actual
                b["lock"] = key
                p["total"] += actual - units(b["options"][key]["price_ex"])
                if s["budget"] is not None and p["total"] > s["budget"]:
                    s["blocked"] = True
                    save(s)
                    replan(s, retry=True, refresh=True)
            elif cmd == "miss" and b["lock"] is None and not s["blocked"]:
                changed = apply_conditions(s, body)
                s["excluded"].append(key)
                s["blocked"] = True
                if not changed:
                    save(s)
                replan(s, None if changed else i, retry=changed, refresh=changed)
            else:
                raise ValueError("当前操作不可用。")
        else:
            raise ValueError("当前操作不可用。")
        save(s)
        return view(s)


def clean_reply(text):
    """Remove purchase detail that may have been copied from an older chat turn."""
    lines = []
    skip = False
    for line in str(text or "").splitlines():
        if re.match(r"^#{1,6}\s", line):
            skip = bool(re.search("购物清单|采购清单|采购明细|购买顺序|装备采购表|购物列表", line))
        if skip or re.search(r"/trade2/|精准直达|前往采购|主选 #|[|｜].*[|｜]", line):
            continue
        if re.search(r"(?:^[-*+]|^\d+[.、]|^\*\*).*(?:备选|[0-9]\s*[ED]\b)", line, re.IGNORECASE):
            continue
        lines.append(line)
    return "\n".join(lines).strip() or "请在采购面板查看当前方案。"


def install():
    global ENABLED
    if ENABLED:
        return
    from functools import wraps

    import p2f_build_importer as importer
    import web_ui

    def chat_adapter(fn):
        @wraps(fn)
        def run(*args, **kwargs):
            result = fn(*args, **kwargs)
            if isinstance(result, dict) and not result.get("cancelled"):
                trace = result.get("tool_trace") or []
                order = next((t["summary"] for t in reversed(trace) if isinstance(t, dict)
                              and isinstance(t.get("summary"), dict) and "purchase_panel" in t["summary"]), {})
                if order.get("purchase_panel") is False and order.get("error"):
                    return dict(result, reply=clean_reply(result.get("reply")) + "\n\n**采购状态** " + order["error"])
                if any(
                    any(
                        name in str(t.get("name", ""))
                        for name in (pe.BUDGET_OPT_TOOL_NAME, sl.SHOPPING_TOOL_NAME)
                    )
                    for t in trace
                    if isinstance(t, dict)
                ):
                    result = dict(result, reply=clean_reply(result.get("reply")))
            return result

        return run

    web_ui.run_chat = chat_adapter(web_ui.run_chat)
    web_ui.run_multi_agent = chat_adapter(web_ui.run_multi_agent)
    handler = web_ui.Handler
    old_get, old_post = handler.do_GET, handler.do_POST

    def get(h):
        if h.path == "/api/purchase":
            with LOCK:
                return h._send_json(view(read()))
        return old_get(h)

    def post(h):
        if h.path != "/api/purchase":
            return old_post(h)
        if h.headers.get("X-P2F-Panel") != "1":
            return h._send_json({"error": "请从采购面板操作。"}, 403)
        try:
            body = h._read_json()
            if body.get("action") == "stats":
                return h._send_json({"rows": prefs.search(body.get("query"))})
            out = weapons.compare(body.get("spec")) if body.get("action") == "weapon" else action(body)
        except (ValueError, KeyError, IndexError, TypeError, OverflowError) as exc:
            return h._send_json({"error": str(exc)}, 409)
        except Exception:
            import traceback

            traceback.print_exc()
            return h._send_json({"error": "重算未完成，请检查本地服务日志。"}, 500)
        return h._send_json(out)

    importer._P2F_EXT_BRIDGE_SCRIPT += (ROOT / "p2f_purchase_panel.html").read_text(encoding="utf8")
    handler.do_GET, handler.do_POST = get, post
    ENABLED = True
