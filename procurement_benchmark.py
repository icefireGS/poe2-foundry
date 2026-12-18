"""Isolated PoB / CN Trade2 procurement audit. No order writes or purchases."""

import argparse
import hashlib
import itertools
import json
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from unittest.mock import patch

import p2f_build_importer as importer
import p2f_purchase_evidence as evidence
import p2f_purchase_panel as panel
import p2f_weight_architect as architect
from p2f_purchase_solver import ATTR, RES, RUNE, solve, units

pe = panel.pe
SLOTS = {"手套": ("Gloves", "armour.gloves"), "左戒": ("Ring 1", "accessory.ring")}


def fingerprint(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def run(path, directory, live, market):
    xml = path.read_text("utf8")
    data = importer._parse_pob_xml(xml, None)
    gear = [
        dict(v, slot=panel.slot_of({"slot": k}), rarity=v["rarity"].lower())
        for k, v in data["equipped_items"].items()
    ]
    entries = [g for g in gear if g["slot"] in SLOTS and g["rarity"] == "rare"]
    info = data["overview"]
    level = int(info["level"])
    baseline = evidence.batch(xml, [{"id": "base"}], timeout_sec=25).get("batch", {}).get("base", {})
    result = {
        "source": path.stem,
        "overview": info,
        "gear": len(gear),
        "xml": fingerprint(xml),
        "main": baseline.get("main_skill"),
        "dps": baseline.get("dps_after"),
        "ehp": baseline.get("ehp_after"),
        "warnings": data["export_warnings"],
        "runs": [],
    }
    print(path.stem, result["main"], [e["slot"] for e in entries], flush=True)
    if len(entries) != 2:
        raise ValueError("Missing gloves and ring")
    profile = architect.build_rule_weight_profile(target_items=gear, pob_data=data)
    profile.update(goal="balanced")
    pe.affix_pools.assign(profile, pe.affix_pools.collect(entries))
    config = panel.sl._load_vault_config()["poe_cn"] if live else {}
    if live and config["league"] != market["league"]:
        raise ValueError("League changed. Start a fresh capture directory.")
    rates = market["rates"]
    cap = rates["divine"] * 5
    snapshot = directory / (path.stem + ".xml")
    if snapshot.exists() and snapshot.read_text("utf8") != xml:
        raise ValueError("Use a fresh capture directory for different input")
    if not snapshot.exists():
        snapshot.write_text(xml, "utf8")
    for depth in ("low", "high"):
        start = time.monotonic()
        profile["search_depth"] = depth
        plans = pe.planner.prepare(entries, profile, xml, cap)
        record = {"depth": depth, "slots": {}, "prepare_seconds": round(time.monotonic() - start, 2)}
        for entry in entries:
            slot = entry["slot"]
            if slot not in plans:
                record["slots"][slot] = {"error": "no legal routes"}
                continue
            local = pe.affix_pools.for_item(profile, entry, slot)
            raw = {
                "query": {
                    "status": {"option": "any"},
                    "filters": {
                        "type_filters": {
                            "filters": {
                                "category": {"option": SLOTS[slot][1]},
                                "rarity": {"option": "nonunique"},
                            }
                        },
                        "req_filters": {"filters": {"lvl": {"max": level}}},
                        "trade_filters": {"filters": {"collapse": {"option": "true"}}},
                    },
                },
                "sort": {"price": "asc"},
            }
            base = pe.priorities.direct(raw, slot, local, {}, (), {})

            def fetch(payload, entry=entry, local=local):
                cache = directory / (
                    fingerprint([market, entry, profile["stat_weights"], payload]) + ".json"
                )
                if cache.exists():
                    return json.loads(cache.read_bytes())
                if not live:
                    raise ValueError("missing market page " + cache.name)
                page = pe._fetch_market_page(
                    payload,
                    entry,
                    config["base_url"].rstrip("/"),
                    config["league"],
                    config["cookie"],
                    rates["divine"],
                    rates,
                    local,
                    {},
                    level,
                )
                if page["total"] is None or "预估" in page["price_source"]:
                    raise RuntimeError("Trade2 unavailable, stopping")
                for item in page["listings"]:
                    for key in ("account", "trade_url", "exact_trade_url", "listing_url"):
                        item.pop(key, None)
                safe = {"total": page["total"], "listings": page["listings"]}
                cache.write_text(json.dumps(safe, ensure_ascii=False), "utf8")
                return safe

            with patch.object(
                pe.planner, "time", time if live else type("Clock", (), {"sleep": lambda delay: None})
            ):
                page = pe.planner.explore(base, plans[slot], fetch, cap, "balanced", set(), 0)
            audit = page["exploration"]
            audit["offers"] = page["listings"]
            audit["ids"] = [x["listing_id"] for x in page["listings"]]
            record["slots"][slot] = audit
            print(slot, depth, len(audit["trials"]), len(audit["history"]), audit["eligible"], flush=True)
        result["runs"].append(record)
        (directory / (path.stem + ".result")).write_text(
            json.dumps(result, ensure_ascii=False, indent=2), "utf8"
        )
    return result


def skill_check(xml, actual):
    """A numerical result alone is insufficient when the selected skill did not load."""
    from p2f_expert_pob import selected

    root = ET.fromstring(xml)
    try:
        group = selected(root, int(root.find("Build").get("mainSocketGroup", "1")))
    except (ValueError, AttributeError):
        return False
    return bool(
        actual
        and any(
            (
                g.get("nameSpec") == actual
                or (g.get("nameSpec"), actual) == ("Demon Magus", "Summon Demon Magus")
            )
            and "SupportGem" not in g.get("gemId", "")
            and g.get("enabled") != "false"
            and not g.get("skillId", "").startswith("Support")
            for g in group.findall("Gem")
        )
    )


def fixture(record, pool, level, depth):
    # Controlled fixture isolates market reach and constraints from character translation.
    # No sockets, oil or future crafting. Two empty slots must be filled.
    state = {
        "bundles": [],
        "profile": {"search_depth": depth},
        "goal": "cost",
        "base": {},
        "rates": {code: 10 for _, code, *_ in RUNE},
        "prior": 0,
        "retired": [],
        "paid": {},
        "excluded": [],
        "level": level,
        "extra": {},
        "flex": 0,
        "adaptive": False,
        "modifiers": {},
        "chaos": 0,
    }
    idx = panel.sl._load_requirements_index()
    for slot, sample in record["slots"].items():
        b = {
            "slot": slot,
            "key": slot,
            "entry": {"slot": slot, "rarity": "rare"},
            "options": {},
            "required": True,
            "lock": None,
        }
        panel.add_option(state, b, {"name": "空位", "mods": [], "quality": 0}, idx, True)
        for key in sample["ids"]:
            panel.add_option(state, b, pool[key], idx)
        for o in b["options"].values():
            o.update(holes=0, free=0, replaceable=None)
        state["bundles"].append(b)
    return state


def oracle(state):
    """Exhaustive reference on the same two small candidate sets, independent of PuLP."""
    valid = {}
    for picks in itertools.product(*(list(b["options"].items()) for b in state["bundles"])):
        ids = tuple(k for k, o in picks)
        if len(set(ids)) != len(ids) or not all(ids) or set(ids) & set(state["excluded"]):
            continue
        if any(b["lock"] is not None and b["lock"] != k for b, k in zip(state["bundles"], ids)):
            continue
        items = [o for _, o in picks]
        price = sum(units(o["price_ex"]) for o in items)
        if price > state["budget"] or any(o["req"].get("req_level", 0) > state["level"] for o in items):
            continue
        if any(state["base"][k] + sum(o["own"][k] for o in items) < 75 for k in RES[:3]):
            continue
        if any(
            state["base"][a] + sum(v["own"][a] for v in items if v is not o) < o["req"].get("req_" + a, 0)
            for o in items
            for a in ATTR
        ):
            continue
        valid[ids] = price
    return valid


def cases(record, pool, level, div):
    state = fixture(record, pool, level, record["depth"])
    rows = []

    def test(label):
        valid = oracle(state)
        winner = solve(state)
        best = min(valid.values(), default=None)
        total = winner["total"] if winner else None
        ok = best == total and (not winner or valid.get(tuple(winner["ids"])) == total)
        rows.append({"name": label, "combinations": len(valid), "minimum": best, "actual": total, "ok": ok})
        return winner

    for name, attrs, res in [("normal", 180, 75), ("short", 110, 55), ("hard", 75, 35)]:
        state["base"] = {**dict.fromkeys(ATTR, attrs), **dict.fromkeys(RES, res)}
        for budget in [1, div, 5 * div]:
            state["budget"] = units(budget)
            win = test(f"{name}/{budget}E")
        if name == "normal" and win:
            left, right = win["ids"]
            state["bundles"][0]["lock"] = left
            state["paid"] = {left: units(pool[left]["price_ex"])}
            state["excluded"] = [right]
            test("locked_missing")
            state["bundles"][0]["lock"] = None
            state["paid"] = {}
            state["excluded"] = []
    return rows


def all_slots(xml):
    """Audit generated combinations on every supported slot without contacting Trade2."""
    from p2f_affix_rules import fits, limits

    data = importer._parse_pob_xml(xml, None)
    gear = [
        dict(v, slot=panel.slot_of({"slot": k}), rarity=v["rarity"].lower())
        for k, v in data["equipped_items"].items()
    ]
    profile = architect.build_rule_weight_profile(target_items=gear, pob_data=data)
    pe.affix_pools.assign(profile, pe.affix_pools.collect(gear))
    summary = {}
    for entry in gear:
        slot = entry["slot"]
        if slot in panel.ws.SWAPS or entry["rarity"] != "rare":
            continue
        local = pe.affix_pools.for_item(profile, entry, slot)
        stats = local.get("item_stats", {})
        counts = {}
        for depth in ("low", "high"):
            routes = pe.planner.routes(entry, dict(local, search_depth=depth))
            counts[depth] = len(routes)
            for route in routes:
                ids = route["ids"]
                if not fits(ids, stats, limits(entry)) or any(
                    i not in stats or stats[i]["weight"] <= 0 for i in ids
                ):
                    raise ValueError("Illegal combination on " + slot)
        summary[slot] = counts
    return summary


def gaps(row):
    stats = row.get("stats", {})
    floors = {k: stats.get("Req" + k) for k in ("Str", "Dex", "Int")}
    floors.update({k + "Resist": 75 for k in ("Fire", "Cold", "Lightning")})
    return {k: (None if v is None or k not in stats else max(0, v - stats[k])) for k, v in floors.items()}


def swap_xml(state, xml, plan):
    """Use production item conversion, retaining every other original PoB slot."""
    import p2f_tree_optimizer as tree
    from p2f_weapon_sets import container

    target = ET.fromstring(xml)
    items = target.find("Items")
    active = container(items)
    fitted = ET.fromstring(tree.locked_xml(dict(state, xml=xml, current=plan, tree_context={"jewels": []})))
    donor = fitted.find("Items")
    for slot in SLOTS:
        name = panel.SLOTS[slot]
        selector = f"Slot[@name='{name}']"
        new_id = container(donor).find(selector).get("itemId")
        if new_id in ("0", None):
            raise ValueError("missing slot " + slot)
        items.append(donor.find(f"Item[@id='{new_id}']"))
        active.find(selector).set("itemId", new_id)
    return ET.tostring(target, encoding="unicode")


def actual_panel(xml):
    from p2f_weapon_sets import container

    root = ET.fromstring(xml)
    active = container(root.find("Items"))
    for slot in SLOTS:
        active.find(f"Slot[@name='{panel.SLOTS[slot]}']").set("itemId", "0")
    sample = ET.tostring(root, encoding="unicode")
    stats = evidence.batch(xml, [{"id": "empty", "xml": sample}], timeout_sec=25)["batch"]["empty"]["stats"]
    base = {k: stats[k.title()] for k in ATTR}
    base.update(
        {k: stats[tag + "ResistTotal"] for k, tag in zip(RES, ("Fire", "Cold", "Lightning", "Chaos"))}
    )
    return {"base": base, "extra": {k: stats["Req" + k.title()] for k in ATTR}}


def compare_swaps(xml, state, div, actual=None):
    # Separate check: same character, real equipped gear everywhere else.
    state.update(
        base={**dict.fromkeys(ATTR, 180), **dict.fromkeys(RES, 75)}, budget=units(div * 5), goal="balanced"
    )
    if actual:
        state.update(actual)
    trials = [{"id": "base", "xml": xml}]
    plans = []
    for i in range(4):
        plan = solve(dict(state, _rejected=[p["ids"] for p in plans]))
        if not plan:
            break
        trials.append({"id": "swap" + str(i), "xml": swap_xml(state, xml, plan)})
        plans.append(plan)
    if not plans:
        return []
    rows = evidence.batch(xml, trials, timeout_sec=35).get("batch", {})
    output = []
    for i, p in enumerate(plans):
        row = rows.get("swap" + str(i), {})
        delta = evidence.gain(rows.get("base", {}), row)
        stats = row.get("stats", {})
        req_ok = all(
            k in stats and "Req" + k in stats and stats[k] >= stats["Req" + k]
            for k in ("Str", "Int", "Dex")
        )
        output.append(
            {
                "cost": p["total"],
                "gain": delta,
                "attributes_ok": req_ok,
                "baseline_gaps": gaps(rows.get("base", {})),
                "gaps": gaps(row),
                "elements": [stats.get(k + "Resist") for k in ("Fire", "Cold", "Lightning")],
            }
        )
    return output


def evaluate(directory, swaps=False):
    market = json.loads((directory / "market.json").read_bytes())
    lookup = defaultdict(list)
    for f in sorted(directory.glob("*.json")):
        for o in json.loads(f.read_bytes()).get("listings", []):
            lookup[o["listing_id"]].append(o)
    report = []
    for f in sorted(directory.glob("*.result")):
        data = json.loads(f.read_bytes())
        xml = next(
            (
                p
                for p in (
                    directory / (f.stem + ".xml"),
                    directory.parent / (f.stem + ".xml"),
                    Path(".purchase_data/ninja_exports") / (f.stem + ".xml"),
                )
                if p.is_file()
            ),
            None,
        )
        skill_ok = bool(
            xml
            and fingerprint(xml.read_text("utf8")) == data["xml"]
            and skill_check(xml.read_text("utf8"), data["main"])
        )
        if not xml or fingerprint(xml.read_text("utf8")) != data["xml"]:
            raise ValueError("Missing or changed XML: " + f.stem)
        matrix = all_slots(xml.read_text("utf8"))
        if [r["depth"] for r in data["runs"]] != ["low", "high"]:
            raise ValueError("Incomplete low/high pair: " + f.stem)
        actual = actual_panel(xml.read_text("utf8")) if skill_ok and swaps and data.get("dps") else None
        for run in data["runs"]:
            if set(run["slots"]) != set(SLOTS) or any("error" in v for v in run["slots"].values()):
                raise ValueError(f"Missing routes in {f.name}")
            # Reject an inconsistent snapshot instead of silently choosing a different price.
            ids = {k for v in run["slots"].values() for k in v["ids"]}
            pool = {o["listing_id"]: o for slot in run["slots"].values() for o in slot["offers"]}
            for k in ids:
                rows = lookup[k]
                if len({fingerprint([o["price_ex"], o["mods"], o["live_reqs"]]) for o in rows}) != 1:
                    raise ValueError("Conflicting listing data")
                if pool[k] not in rows:
                    raise ValueError("Capture does not match listing page")
            rows = cases(run, pool, int(data["overview"]["level"]), market["rates"]["divine"])
            result = {
                "source": f.stem,
                "matrix": matrix,
                "depth": run["depth"],
                "main": data["main"],
                "skill_ok": skill_ok,
                "trials": sum(len(v["trials"]) for v in run["slots"].values()),
                "queries": sum(len(v["history"]) for v in run["slots"].values()),
                "eligible": sum(v["eligible"] for v in run["slots"].values()),
                "cases": rows,
            }
            if skill_ok and swaps and data.get("dps") and data["dps"] > 0:
                result["swaps"] = compare_swaps(
                    xml.read_text("utf8"),
                    fixture(run, pool, int(data["overview"]["level"]), run["depth"]),
                    market["rates"]["divine"],
                )
                result["actual"] = actual
                result["actual_swaps"] = compare_swaps(
                    xml.read_text("utf8"),
                    fixture(run, pool, int(data["overview"]["level"]), run["depth"]),
                    market["rates"]["divine"],
                    actual,
                )
            report.append(result)
            print(
                f.stem[:12],
                run["depth"],
                data["main"],
                skill_ok,
                result["trials"],
                result["eligible"],
                sum(r["ok"] for r in rows),
                len(rows),
                [r["minimum"] for r in rows],
                flush=True,
            )
    (directory / "audit.report").write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf8")
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("directory", type=Path)
    cli.add_argument("xml", nargs="*", type=Path)
    cli.add_argument("--live", action="store_true")
    cli.add_argument("--evaluate", action="store_true", help="Audit existing paired captures")
    cli.add_argument("--swaps", action="store_true", help="Also run native conditional swap checks")
    args = cli.parse_args()
    if not args.xml and not args.evaluate:
        cli.error("Provide XML files or --evaluate")
    if args.swaps and not args.evaluate:
        cli.error("--swaps needs --evaluate")
    args.directory.mkdir(exist_ok=True, parents=True)
    board = args.directory / "market.json"
    if not board.exists() and args.live:
        current = panel.read()
        if not current.get("currency"):
            cli.error("A local order with a currency snapshot is required for live capture")
        board.write_text(
            json.dumps({"league": current["league"], "rates": current["currency"], "time": time.time()}),
            "utf8",
        )
    for path in args.xml:
        run(path, args.directory, args.live, json.loads(board.read_bytes()))
    if args.evaluate:
        results = evaluate(args.directory, args.swaps)
        if not results or any(not c["ok"] for r in results for c in r["cases"]):
            raise SystemExit("Missing results or reference mismatch")
