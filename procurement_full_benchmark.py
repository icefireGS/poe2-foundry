"""Full gear procurement smoke test. Public XML in, isolated CN listing snapshots out."""

import argparse
import json
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import p2f_build_importer as importer
import p2f_purchase_evidence as evidence
import p2f_purchase_panel as panel
import p2f_tree_optimizer as tree
import p2f_weapon_sets as ws
import p2f_weight_architect as architect
from p2f_purchase_solver import ATTR, RES, solve, units
from p2f_search_planner import coverage_queries
from procurement_benchmark import fingerprint, gaps

pe = panel.pe


def targets(xml):
    data = importer._parse_pob_xml(xml, None)
    gear = []
    for name, v in data["equipped_items"].items():
        slot = panel.slot_of({"slot": name})
        if match := re.search(r"天赋孔(\d+)", slot):
            slot = f"珠宝(孔{match[1]})"
        if slot not in panel.SLOTS and not panel.jewel_slot(slot):
            continue
        gear.append(dict(v, slot=slot, rarity=v["rarity"].lower()))
    profile = architect.build_rule_weight_profile(target_items=gear, pob_data=data)
    entries = [v for v in gear if v["rarity"] == "rare"]
    pe.affix_pools.assign(profile, pe.affix_pools.collect(entries))
    profile.update(goal="balanced")
    return data, entries, profile


def category(e):
    slot = e["slot"]
    cat = pe.affix_pools.category(e)
    if slot in ("主手武器", "副手"):
        if cat in panel.weapons.CATEGORIES:
            return "weapon." + panel.weapons.CATEGORIES[cat]
        return {
            "法杖": "weapon.wand",
            "长杖": "weapon.staff",
            "权杖": "weapon.sceptre",
            "法器": "armour.focus",
            "塔盾": "armour.shield",
            "箭袋": "armour.quiver",
        }.get(cat)
    return panel.sl._resolve_slot_info(slot)[0]


def market_page(folder, board, live, xml, request, local, e, level):
    """Cache the sanitized listings for an exact, reproducible query."""
    slot, cat = e["slot"], category(e)
    rates = board["rates"]
    file = folder / (fingerprint([xml, board, request, local.get("stat_weights")]) + ".json")
    if not file.exists():
        if not live:
            raise ValueError("Incomplete capture " + slot)
        config = panel.sl._load_vault_config()["poe_cn"]
        if config["league"] != board["league"]:
            raise ValueError("league changed")
        time.sleep(1.5)
        page = pe._fetch_market_page(
            request,
            e,
            config["base_url"].rstrip("/"),
            board["league"],
            config["cookie"],
            rates["divine"],
            rates,
            local,
            {},
            level,
        )
        if page["total"] is None or "预估" in page["price_source"]:
            raise RuntimeError("Trade2 unavailable " + slot + " " + cat)
        for item in page["listings"]:
            for key in ("account", "trade_url", "exact_trade_url", "listing_url"):
                item.pop(key, None)
        file.write_text(json.dumps(page["listings"], ensure_ascii=False), "utf8")
    return json.loads(file.read_bytes())


def capture(
    xml,
    folder,
    board,
    live,
    refill=False,
    coverage=False,
    *,
    scope=None,
    buyer_level=None,
    bands=False,
    replacement=None,
):
    data, entries, profile = targets(xml)
    if scope is not None:
        entries = [e for e in entries if e["slot"] in scope]
    level = buyer_level if buyer_level is not None else int(data["overview"]["level"])
    config = panel.sl._load_vault_config()["poe_cn"] if live else {}
    if live and config["league"] != board["league"]:
        raise ValueError("league changed")
    rates = board["rates"]
    cap = rates["divine"] * 5
    groups = {}
    for e in entries:
        slot = e["slot"]
        cat = category(e)
        if not cat:
            raise ValueError("Unknown category " + e["base_type"])
        local = pe.affix_pools.for_item(profile, e, slot)
        raw = {
            "query": {
                "status": {"option": "any"},
                "filters": {
                    "type_filters": {
                        "filters": {
                            "category": {"option": cat},
                            "rarity": {"option": "rare"},
                        }
                    },
                    "req_filters": {"filters": {"lvl": {"max": level}}},
                    "trade_filters": {
                        "filters": {
                            "collapse": {"option": "true"},
                            "price": {"max": cap},
                        }
                    },
                },
            },
            "sort": {"price": "asc"},
        }
        base = pe.priorities.direct(raw, slot, local, {}, (), {})
        requests = [base]
        if coverage and slot in (
            "腰带",
            "左戒",
            "右戒",
            "项链",
            "头盔",
            "胸甲",
            "手套",
            "鞋子",
        ):
            requests.extend(coverage_queries(raw, local["item_stats"]))
        if refill and slot in ("腰带", "左戒", "右戒", "头盔"):
            for stat in ("str_stack", "int_stack"):
                sid = next(
                    (k for k, v in local["item_stats"].items() if v["key"] == stat),
                    None,
                )
                if sid:
                    filters = [{"id": sid, "value": {"min": 20}}]
                    requests.append(
                        dict(
                            raw,
                            query=dict(
                                raw["query"],
                                stats=[{"type": "and", "filters": filters}],
                            ),
                        )
                    )
        if refill and slot in ("头盔", "胸甲", "手套", "鞋子"):
            requests.append(dict(raw, sort={"ev": "desc"}))
        if bands:
            routes = pe.planner.routes(e, local)
            if routes:
                core = next(
                    (r for r in routes if r["name"] == "高阶核心与空位"), routes[0]
                )
                route = core if slot in ("手套", "项链", "左戒", "右戒") else routes[0]
                for minimum, maximum in ((0.2, 1), (1.01, 5), (5.01, 25)):
                    tier = pe.planner.query(raw, route, local["item_stats"], cap, 0.85)
                    tier["query"]["filters"]["trade_filters"]["filters"]["price"] = {
                        "option": "divine",
                        "min": minimum,
                        "max": maximum,
                    }
                    requests.append(tier)
        focused = None
        if replacement:
            worn, totals = replacement
            route = pe.planner.replacement_route(e, local["item_stats"], worn.get(slot), totals, {}, "balanced")
            if route:
                focused = pe.planner.query(raw, route, local["item_stats"], cap)
                requests.append(focused)
        pool = {}
        for request in requests:
            for item in market_page(folder, board, live, xml, request, local, e, level):
                if request is focused and item["listing_id"] not in pool:
                    item["replacement_probe"] = True
                pool[item["listing_id"]] = item
            if not pool and request == base and request != raw:
                requests.append(raw)
        groups[slot] = list(pool.values())
        print(slot, cat, len(pool), flush=True)
    return data, entries, profile, groups


def remove_slots(xml, slots):
    root = ET.fromstring(xml)
    active = ws.container(root.find("Items"))
    for slot in slots:
        if slot in panel.SLOTS:
            active.find(f"Slot[@name='{panel.SLOTS[slot]}']").set("itemId", "0")
        elif m := re.search(r"孔(\d+)", slot):
            ws.spec(root).find(f"Sockets/Socket[@nodeId='{m[1]}']").set("itemId", "0")
    return ET.tostring(root, encoding="unicode")


def fitted(xml, state, plan):
    # Reuse the production gear serializer, then restore the untouched fixed slots.
    donor = ET.fromstring(
        tree.locked_xml(dict(state, xml=xml, current=plan, tree_context={"jewels": []}))
    )
    original = ET.fromstring(xml)
    donor_items = donor.find("Items")
    active = ws.container(donor_items)
    src = ws.container(original.find("Items"))
    replaced = {panel.SLOTS[k] for k in state["scope"] if k in panel.SLOTS}
    saved = {el.get("name"): el for el in src.findall("Slot")}
    for slot in active.findall("Slot"):
        name = slot.get("name")
        if name not in replaced and name in saved:
            slot.set("itemId", saved[name].get("itemId", "0"))
    for node in (donor_items, active):
        node.set("weaponSet", str(ws.active(original.find("Items"))))
    for old in ws.spec(original).findall("Sockets/Socket"):
        node = old.get("nodeId")
        if "珠宝(孔" + node + ")" not in state["scope"]:
            ws.spec(donor).find(f"Sockets/Socket[@nodeId='{node}']").set(
                "itemId", old.get("itemId", "0")
            )
    return ET.tostring(donor, encoding="unicode")


def evaluate(key, xml, folder, board, data, entries, profile, groups):
    empty = remove_slots(xml, groups)
    metrics = evidence.batch(
        xml, [{"id": "base"}, {"id": "empty", "xml": empty}], timeout_sec=35
    )["batch"]
    a = metrics["empty"]["stats"]
    original_set = metrics["base"]["stats"].get("P2FWeaponSet")
    if original_set == 1 and a.get("P2FWeaponSet") in (2, 3):
        # A missing bow can auto-switch the skill to the backup bow. Isolate set one
        # for this measurement only. All real trials retain the secondary weapons.
        isolated = ET.fromstring(empty)
        for slot in ws.container(isolated.find("Items")).findall("Slot"):
            if ws.canonical(slot.get("name", "")) in ws.SWAPS:
                slot.set("itemId", "0")
        probe = evidence.batch(
            xml, [{"id": "isolated", "xml": ET.tostring(isolated, encoding="unicode")}]
        )
        measured = probe["batch"]["isolated"]["stats"]
        if measured.get("P2FWeaponSet") == 1:
            a = measured
    base = {k: a[k.title()] for k in ATTR}
    base.update(
        {
            k: a[tag + "ResistTotal"]
            for k, tag in zip(RES, ("Fire", "Cold", "Lightning", "Chaos"))
        }
    )
    level = int(data["overview"]["level"])
    div = board["rates"]["divine"]
    state = {
        "bundles": [],
        "profile": profile,
        "level": level,
        "prior": 0,
        "paid": {},
        "retired": [],
        "excluded": [],
        "adaptive": False,
        "modifiers": {},
        "base": base,
        "extra": {k: a["Req" + k.title()] for k in ATTR},
        "rates": board["runes"],
        "flex": 0,
        "chaos": 0,
        "scope": list(groups),
    }
    idx = panel.sl._load_requirements_index()
    for e in entries:
        slot = e["slot"]
        b = {
            "entry": e,
            "slot": slot,
            "options": {},
            "key": slot,
            "lock": None,
            "required": True,
        }
        panel.add_option(
            state, b, {"name": "空位", "mods": [], "quality": 0}, idx, True
        )
        for item in groups[slot]:
            panel.add_option(state, b, item, idx)
        state["bundles"].append(b)
    report = {
        "id": key,
        "overview": data["overview"],
        "main": metrics["base"]["main_skill"],
        "slots": {k: len(v) for k, v in groups.items()},
        "base": base,
        "original_gaps": gaps(metrics["base"]),
        "weapon_set": original_set,
        "empty_set": a.get("P2FWeaponSet"),
        "baseline": {k: metrics["base"].get(k) for k in ("dps_after", "ehp_after")},
        "cases": [],
    }
    # Compare five objectives on identical listings. Deduplicate actual PoB scenarios.
    variants, plans = {}, {}
    for amount in (1, 5, 25):
        state["budget"] = units(amount * div)
        for goal in ("cost", "balanced", "offense", "defense", "value"):
            state["goal"] = goal
            try:
                plan = solve(state)
            except ValueError as exc:
                report["cases"].append(
                    {"budget": amount, "goal": goal, "found": False, "error": str(exc)}
                )
                continue
            row = {"budget": amount, "goal": goal, "found": bool(plan)}
            report["cases"].append(row)
            if not plan:
                continue
            ids = [k for k in plan["ids"] if k]
            if len(set(ids)) != len(ids) or plan["total"] > state["budget"]:
                raise ValueError("Duplicate listing or budget overflow")
            token = "v" + fingerprint([plan["ids"], plan["runes"]])[:12]
            row.update(
                ex=plan["total"] / 10, deferred=len(plan["deferred"]), variant=token
            )
            plans[token] = plan
            if token not in variants:
                try:
                    variants[token] = fitted(xml, state, plan)
                except ValueError as exc:
                    row["error"] = str(exc)
    if variants:
        trial = evidence.batch(
            xml, [{"id": k, "xml": v} for k, v in variants.items()], timeout_sec=65
        )
        retries = {}
        for row in report["cases"]:
            if not row["found"]:
                continue
            token = row["variant"]
            measured = trial.get("batch", {}).get(token, {}).get("stats", {})
            fix = panel.attributes.retry_state(state, plans[token], measured)
            if not fix:
                continue
            row["initial_gaps"] = gaps({"stats": measured})
            fix.update(goal=row["goal"], budget=units(row["budget"] * div))
            alt = solve(fix)
            if not alt or alt["deferred"]:
                continue
            ids = [k for k in alt["ids"] if k]
            if len(set(ids)) != len(ids) or alt["total"] > fix["budget"]:
                raise ValueError("Invalid retry")
            new = "r" + fingerprint([alt["ids"], alt["runes"]])[:12]
            if new not in retries:
                try:
                    retries[new] = fitted(xml, state, alt)
                except ValueError as exc:
                    row["retry_error"] = str(exc)
                    continue
            row.update(variant=new, ex=alt["total"] / 10, deferred=0)
        if retries:
            results = evidence.batch(
                xml, [{"id": k, "xml": v} for k, v in retries.items()], timeout_sec=65
            )
            trial.setdefault("batch", {}).update(results.get("batch", {}))
        for row in report["cases"]:
            if not row["found"]:
                continue
            after = trial.get("batch", {}).get(row["variant"], {})
            delta = evidence.gain(metrics["base"], after)
            row.update(
                weapon_set=after.get("stats", {}).get("P2FWeaponSet"),
                skill=after.get("main_skill"),
                dps=after.get("dps_after"),
                ehp=after.get("ehp_after"),
            )
            row.update(
                gain=delta,
                gaps=gaps(after),
                valid=bool(
                    delta
                    and report["main"]
                    and row["skill"] == report["main"]
                    and row["weapon_set"] == original_set
                    and not after.get("unverified_skill")
                    and not row["deferred"]
                    and all(n == 0 for n in gaps(after).values())
                ),
            )
            # Isolate the production final guard. This does not simulate mixed purchases.
            if row["valid"] and all(n == 0 for n in report["original_gaps"].values()):
                optional = dict(
                    state,
                    goal=row["goal"],
                    notice="",
                    bundles=[dict(b, required=False) for b in state["bundles"]],
                )
                keep = {
                    "ids": [""] * len(groups),
                    "total": 0,
                    "pob": {"after": metrics["base"]},
                }
                buy = {
                    "ids": ["swap"] * len(groups),
                    "total": units(row["ex"]),
                    "pob": {"after": after},
                }
                row["optional_keep"] = (
                    panel.prefer_worn(optional, buy, [buy, keep]) is keep
                )
    print(
        key,
        report["main"],
        base,
        sum(r["found"] for r in report["cases"]),
        sum(bool(r.get("valid")) for r in report["cases"]),
        flush=True,
    )
    (folder / (key + ".report")).write_text(
        json.dumps(report, ensure_ascii=False, indent=2), "utf8"
    )


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("folder", type=Path)
    cli.add_argument("xml", nargs="+", type=Path)
    cli.add_argument("--live", action="store_true")
    cli.add_argument(
        "--refill",
        action="store_true",
        help="Extra strength, intelligence and evasion pages for dexterity builds",
    )
    cli.add_argument(
        "--coverage",
        action="store_true",
        help="Add two-resist and attribute-plus-resist pages",
    )
    args = cli.parse_args()
    args.folder.mkdir(parents=True, exist_ok=True)
    boardfile = args.folder / "board.json"
    if not boardfile.exists() and args.live:
        state = panel.read()
        boardfile.write_text(
            json.dumps(
                {
                    "rates": state["currency"],
                    "league": state["league"],
                    "runes": state["rates"],
                }
            ),
            "utf8",
        )
    board = json.loads(boardfile.read_bytes())
    for path in args.xml:
        print(path.stem, flush=True)
        xml = path.read_text("utf8")
        captured = capture(
            xml, args.folder, board, args.live, args.refill, args.coverage
        )
        if not args.live:
            evaluate(
                path.stem
                + ("-refill" if args.refill else "")
                + ("-coverage" if args.coverage else ""),
                xml,
                args.folder,
                board,
                *captured,
            )


if __name__ == "__main__":
    main()
