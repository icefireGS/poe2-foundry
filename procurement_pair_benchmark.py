"""Cross-player PoB tests. Read-only with respect to live orders; use a dedicated snapshot folder."""

import argparse
import time
import p2f_portfolio as baskets
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote, urlsplit

import p2f_expert_pob as expert
import p2f_joint_search as search
import p2f_staged_purchase as staged
import p2f_purchase_attributes as attributes
import p2f_pob_calc as pc
import procurement_full_benchmark as full
from p2f_item_value import coverage_probes, prioritize_coverage
from p2f_purchase_solver import ATTR, RES, solve, units

ev = full.evidence


def source(path):
    text = path.with_suffix(".source").read_text("utf8").strip()
    if text.startswith("{"):
        text = json.loads(text)["url"]
    url = urlsplit(text if "://" in text else "https://" + text)
    if url.hostname != "poe.ninja" or "/character/" not in url.path:
        raise ValueError("Expected a poe.ninja character source")
    account = unquote(url.path.split("/character/")[1].split("/")[0]).casefold()
    if not account:
        raise ValueError("Missing account")
    return account


def metrics(row):
    st = row["stats"]
    return {
        "skill": row.get("main_skill"),
        "set": st.get("P2FWeaponSet"),
        "dps": row.get("dps_after"),
        "ehp": row.get("ehp_after"),
        "chaos": st.get("ChaosResist"),
        "hit": st.get("HitChance"),
        "movement": st.get("EffectiveMovementSpeedMod"),
        "mana": st.get("ManaCost"),
        "life_cost": st.get("LifeCost"),
        "spirit_total": st.get("Spirit"),
        "spirit": st.get("SpiritUnreserved"),
        "gaps": full.gaps(row),
    }


def eligible(row):
    return not failed_requirements(metrics(row))


def failed_requirements(panel):
    failures = [key for key, value in panel["gaps"].items() if value != 0]
    if panel["spirit"] is None:
        failures.append("unknown_spirit")
    elif panel["spirit"] < 0:
        failures.append("spirit")
    return failures


def batch(xml, scenarios):
    if not scenarios:
        return {}
    data = ev.batch(
        xml, [{"id": k, "xml": v} for k, v in scenarios.items()], timeout_sec=90
    )
    rows = data.get("batch", {})
    if not data.get("ok") or not scenarios.keys() <= rows.keys():
        raise RuntimeError("incomplete PoB batch")
    return rows


def supports(root):
    group = int(root.find("Build").get("mainSocketGroup"))
    return group, [
        g
        for g in expert.selected(root, group).findall("Gem")
        if g.get("enabled") != "false" and g.get("skillId", "").startswith("Support")
    ]


def links(low, high, strict):
    group, current = supports(low)
    _, target = supports(high)
    linked = {g.get("skillId") for g in current}
    other = {
        g.get("skillId")
        for g in low.iter("Gem")
        if g not in current and g.get("enabled") != "false"
    }
    index = pc.get_pob2_gem_and_skill_index()["gems"]
    pool = []
    for gem in target:
        name = gem.get("nameSpec", "")
        sid = gem.get("skillId")
        if (
            sid not in linked | other
            and index.get(name.casefold(), {}).get("skillId") == sid
        ):
            pool.append(name)
    if not pool or not current:
        return {}
    shared = {g.get("skillId") for g in target} & linked
    keep = (
        [g.get("nameSpec") for g in current if g.get("skillId") in shared]
        if strict
        else []
    )
    plan = expert.sets.generate(
        low,
        group,
        expert.selected,
        {"support_pool": pool, "max_changes": 2, "keep": keep},
    )
    return {
        k: (ids, ET.tostring(root, encoding="unicode"))
        for k, (ids, root) in plan["cases"].items()
        if k != "control"
    }


def costs_ok(base, row):
    a,b = base["stats"],row["stats"]
    return (all(v.get(k) is not None for v in (a,b) for k in ("LifeCost","ManaCost"))
            and b["LifeCost"] <= a["LifeCost"] and not ev.mana_issue(a,b))


def safe_gain(base, row, strict=True):
    change = ev.gain(base, row)
    if not change or min(change) < -0.001 or not row.get("stats"):
        return None
    if strict and not costs_ok(base, row):
        return None
    # A partial BD trial may retain existing deficits but may never increase them.
    for key, value in full.gaps(row).items():
        old = full.gaps(base)[key]
        if value is None or old is None or value > old:
            return None
    spirit = row["stats"].get("SpiritUnreserved")
    old = base["stats"].get("SpiritUnreserved")
    if spirit is None or old is None or spirit < min(0, old):
        return None
    return change


def optimize(xml, target, base, report, strict=True):
    root = ET.fromstring(xml)
    choices = links(root, ET.fromstring(target), strict)
    scenes = {k: v for k, (_, v) in choices.items()}
    tree_error = None
    try:
        report["frozen_unknown_nodes"] = []
        for i, (_, trial, _, _) in enumerate(expert.tree_trials(root, None, frozen=report["frozen_unknown_nodes"])):
            scenes["tree" + str(i)] = ET.tostring(trial, encoding="unicode")
    except ValueError as exc:
        tree_error = str(exc)
    rows = batch(xml, scenes)
    best = {}
    for k, row in rows.items():
        if k in choices and set(choices[k][0]) != set(row.get("supports", [])):
            continue
        gain = safe_gain(base, row, strict)
        kind = "links" if k in choices else "tree"
        if gain and sum(gain) > best.get(kind, (0,))[0]:
            best[kind] = (sum(gain), k)
    if len(best) == 2:
        combo = ET.fromstring(scenes[best["links"][1]])
        combo.remove(combo.find("Tree"))
        combo.append(ET.fromstring(scenes[best["tree"][1]]).find("Tree"))
        scenes["joint"] = ET.tostring(combo, encoding="unicode")
        row = batch(xml, {"joint": scenes["joint"]})["joint"]
        gain = safe_gain(base, row, strict)
        if gain and set(row["supports"]) == set(choices[best["links"][1]][0]):
            best["joint"] = (sum(gain), "joint")
            rows["joint"] = row
    key = max(best.values(), default=(0, "keep"))[1]
    selected = rows.get(key, base)
    report.update(
        links=len(choices),
        trees=sum(k.startswith("tree") for k in scenes),
        tree_error=tree_error,
        best=key,
        bd=metrics(selected),
        bd_gain=ev.gain(base, selected),
        supports=selected.get("supports"),
        original=base.get("supports"),
    )
    return scenes.get(key, xml), selected


def fitted(xml, s, plan):
    # Retained English PoB items must stay native, including their existing sockets and anoints.
    changed = [(b, k) for b, k in zip(s["bundles"], plan["ids"], strict=True) if k]
    if plan.get("transfers"):
        import p2f_tree_optimizer as tree
        seed = attributes.native_seed(xml)
        xml = tree.variant(xml, set(seed["node_ids"]), set(), attributes.layout(seed, plan))
    if plan.get("joint_setup"):
        from p2f_joint_transition import apply
        xml = apply(xml,plan["joint_setup"])
    if not changed:
        return xml
    slim = dict(
        s, bundles=[b for b, k in changed], scope=[b["slot"] for b, k in changed]
    )
    return full.fitted(xml, slim, dict(plan, ids=[k for b, k in changed]))


def stats(row):
    st = row["stats"]
    return {
        **{k: st[k.title()] for k in ATTR},
        **{
            k: st[name + "ResistTotal"]
            for k, name in zip(RES, ("Fire", "Cold", "Lightning", "Chaos"), strict=True)
        },
    }


def load_pair(low, high, supplemental=False):
    if supplemental:
        if low.read_bytes() == high.read_bytes():
            raise ValueError("duplicate snapshot")
        imports = [ET.parse(p).find("Import") for p in (low, high)]
        hashes = [x.get("lastCharacterHash") if x is not None else None for x in imports]
        if hashes[0] and hashes[0] == hashes[1]:
            raise ValueError("same character")
        if all(p.with_suffix(".source").exists() for p in (low, high)):
            raise ValueError("use verified mode for ninja pairs")
    elif source(low) == source(high):
        raise ValueError("same account")
    xml, target = (p.read_text("utf8") for p in (low, high))
    builds = [ET.fromstring(x).find("Build") for x in (xml, target)]
    classes = [x.get("ascendClassName") for x in builds]
    if classes[0] in (None, "", "None") or classes[0] != classes[1]:
        raise ValueError("ascendancy mismatch")
    a = batch(xml, {"low": xml})["low"]
    h = batch(target, {"high": target})["high"]
    if (
        not a["main_skill"]
        or a["main_skill"] != h["main_skill"]
        or not 0 < (a["dps_after"] or 0) < (h["dps_after"] or 0)
    ):
        raise ValueError("main skill mismatch or no DPS gap")
    if not 0 < (a.get("ehp_after") or 0) < (h.get("ehp_after") or 0):
        raise ValueError("reference must also have higher EHP")
    report = {
        "cohort": "supplemental" if supplemental else "ninja",
        "low": metrics(a),
        "high": metrics(h),
        "levels": [int(x.get("level")) for x in builds],
        "class": classes[0],
    }
    return xml, target, a, report


def production_choice(record, can_keep, div):
    """Replay the production shortlist ranker on the verified changes, including a valid keep."""
    before = {"main_skill": "same", "dps_after": 100, "ehp_after": 100}
    plans = []
    pool = list(record.get("candidates", []))
    if record.get("joint_verified"):
        safe=[c for c in pool if not c.get("risks") and not c.get("mechanisms") and c.get("costs_ok")
              and min(c["gain"])>=0 and ev.net(*c["gain"],units(c["cost"]),
                  dict(goal=record["goal"],budget=units(div*record["budget"])))>0]
        if safe:
            pool=safe
    if can_keep:
        pool.append({"gain": [0, 0], "cost": 0, "slots": [], "costs_ok": True})
    for candidate in pool:
        d, e = candidate["gain"]
        after = dict(before, dps_after=100 + d, ehp_after=100 + e, metrics=candidate.get("metrics", {}))
        before["metrics"] = record.get("baseline", {})
        plans.append(
            {
                "total": units(candidate["cost"]),
                "pob": {"before": before, "after": after},
                "candidate": candidate,
            }
        )
    if not plans:
        return None
    return full.panel.weapons.pob_choice(
        plans, record["goal"], budget=units(div * record["budget"]),
        premium_cash=units(div*record["budget"]) if record["budget"]>=100 else 0
    )["candidate"]


def procurement(xml, base, board, entries, groups, profile, level, report, original=None, *, low_only=False, budgets=None, portfolio=False, combined=False):
    worn = {e["slot"]: e for e in full.targets(xml)[1]}
    before = stats(base)
    s = {
        "bundles": [],
        "level": level,
        "profile": profile,
        "prior": 0,
        "paid": {},
        "retired": [],
        "excluded": [],
        "adaptive": False,
        "modifiers": {},
        "base": before,
        "extra": {k: base["stats"]["Req" + k.title()] for k in ATTR},
        "rates": board["runes"],
        "div": board["rates"]["divine"],
        "flex": 0,
        "chaos": max(0, min(75, before["chaos"])),
    }
    idx = full.panel.sl._load_requirements_index()
    # Strip one native item at a time only to measure its contribution. Never rebuild a kept item from translations.
    stripped = batch(
        xml,
        {
            f"slot{i}": full.remove_slots(xml, [e["slot"]])
            for i, e in enumerate(entries)
        },
    )
    probes = {}
    refs = {}
    probe_slots = {}
    extra_probes=set()
    report["offers"] = {}
    for i, e in enumerate(entries):
        slot = e["slot"]
        empty = stats(stripped[f"slot{i}"])
        own = {k: before[k] - empty[k] for k in before}
        keep = {
            "name": "现穿",
            "rarity": e.get("worn_rarity", "rare"),
            "measured_spirit": base["stats"].get("Spirit", 0) - stripped[f"slot{i}"]["stats"].get("Spirit", 0),
            "mods": worn.get(slot, {}).get("mods", []),
            "req": {},
            "quality": 0,
            "own": own,
            "delta": dict.fromkeys(before, 0),
            "holes": 0,
            "free": 0,
        }
        bundle = {
            "slot": slot,
            "entry": e,
            "key": slot,
            "options": {"": keep},
            "lock": None,
            "required": False,
        }
        s["bundles"].append(bundle)
        for o in groups[slot]:
            full.panel.add_option(s, bundle, o, idx)
        offers = [
            (k, o)
            for k, o in bundle["options"].items()
            if k and o["req"].get("req_level", 0) <= level
        ]
        report["offers"][slot] = len(offers)
        div = board["rates"]["divine"]
        report.setdefault("prices", {})[slot] = [
            sum(lo < o["price_ex"] <= hi for _, o in offers)
            for lo, hi in ((0, div), (div, 5 * div), (5 * div, 25 * div))
        ]
        continuity = [(k, o) for k, o in offers if o.get("continuity_probe")]
        # Premium bands have a dedicated batch. They must not occupy the
        # ordinary probe quota or evict the original low-budget controls.
        ordinary=[(k,o) for k,o in offers if not o.get("premium")]
        regular, focused = full.pe.planner.probe_order((k, o) for k, o in ordinary if not o.get("continuity_probe"))
        report.setdefault("focused", {})[slot] = len(focused)
        picked = dict(regular[:6] + focused[:2] + continuity[:6])
        # Verify every new price-band offer, including those outside the cheap shortlist.
        picked.update((k, o) for k, o in offers if o.get("price_band"))
        for key in coverage_probes(dict(s, budget=units((max(budgets) if budgets else 25) * div)), bundle, ordinary):
            if key not in picked:
                extra_probes.add((i, key))
            picked[key] = bundle["options"][key]
        for key, o in picked.items():
            if budgets and units(o.get("price_ex")) > units(max(budgets) * div):
                continue
            token = "p" + str(len(probes))
            probes[token] = fitted(
                xml, dict(s, bundles=[bundle]), {"ids": [key], "runes": []}
            )
            refs[token] = o
            probe_slots[token] = (i, key)
    singles = []
    report["single_controls"] = []
    probe_rows = batch(xml, probes)
    measured_xml = {v: probe_rows[k] for k,v in probes.items()}
    for key, row in probe_rows.items():
        gain = ev.gain(base, row)
        if gain:
            if (
                eligible(row)
                and costs_ok(base, row)
                and min(gain) >= 0
                and max(gain) > 0
            ):
                i, item = probe_slots[key]
                cost = units(refs[key]["price_ex"])
                # Independent counterfactual: fix the other slots to actual worn items,
                # constrain this slot to this listing, and require no untested socket changes.
                fixed = [dict(b, lock="") for b in s["bundles"]]
                fixed[i] = dict(
                    s["bundles"][i],
                    required=True,
                    options={
                        k: v
                        for k, v in s["bundles"][i]["options"].items()
                        if k in ("", item)
                    },
                )
                test = solve(dict(s, bundles=fixed, goal="cost", budget=cost))
                accepted = bool(
                    test
                    and test["ids"][i] == item
                    and test["total"] == cost
                    and not test["runes"]
                )
                report["single_controls"].append(
                    {
                        "slot": fixed[i]["slot"],
                        "spent": cost / 10,
                        "gain": gain,
                        "solver_ok": accepted,
                        "before": metrics(base),
                        "after": metrics(row),
                    }
                )
                if accepted:
                    singles.append((cost, gain))
            refs[key]["fit"] = {
                "baseline": 0,
                "trial": {"dps": gain[0], "ehp": gain[1]},
                "swap_risk": ev.swap_risk(base, row),
                "mana_delta": ev.mana_delta(base,row),
                "swap_gaps": search.deficits(base, row),
            }
    report.update(probes=len(probes), positive_probes=len(singles))
    report["band_trials"] = [
        dict(slot=s["bundles"][probe_slots[key][0]]["slot"], cap=o["price_band"], price=o["price_ex"],
             trial=(o.get("fit") or {}).get("trial"))
        for key,o in refs.items() if o.get("price_band")
    ]
    extra_fits = [
        (refs[k], refs[k]["fit"])
        for k, pair in probe_slots.items()
        if pair in extra_probes and "fit" in refs[k]
    ]
    # Retain unprobed options in the full pool, verify the final combinations natively.
    trials = {}
    cases = []
    guided = dict(s, xml=xml, base=dict(before), tree_context=dict(seed=attributes.native_seed(xml)))
    attributes.prepare(guided, native=xml)
    report["travel_moves"] = list(guided.get("attr_pool", {}).get("moves", {}))
    remaining = base["stats"].get("SpiritUnreserved")
    if combined:
        import p2f_joint_transition as bridge
        setups = bridge.configurations(xml,guided,base)
        guided["augment_market"]=board["augment_market"]
        sockets = bridge.resources(guided)
        report["joint_setups"] = setups
        report["joint_controls"] = 0
    extra = {}
    for amount in budgets or ((0.5, 1) if low_only else (0.5, 1, 5, 10, 25)):
        for goal in ["balanced", "offense", "defense"]:
            s.update(goal=goal, budget=units(amount * board["rates"]["divine"]))
            for offer, fit in extra_fits:
                if prioritize_coverage(goal):
                    offer["fit"] = fit
                else:
                    offer.pop("fit", None)
            search.reprice(s)
            primary = solve(s)
            plans = [primary] if primary else []
            guided.update(goal=goal, budget=s["budget"])
            if portfolio:
                baskets.seeds(guided, plans, time.monotonic()+35)
            if primary or guided.get("attr_pool"):
                full.panel.regular_control(s, plans)
                full.panel.single_upgrades(guided, plans)
                search.complementary(guided, plans)
            if amount not in extra:
                extra[amount] = list(staged.candidates(dict(guided, goal="cost"), remaining))
                if not extra[amount]:
                    extra[amount] = list(staged.candidates(guided, remaining, partial=True))
            economical = staged.economical(guided, remaining)
            controls = extra[amount] + list(staged.candidates(guided, remaining, include_cost=False))
            if economical:
                controls.append(economical)
            if combined and goal=="balanced":
                generated=list(bridge.controls(guided,setups,remaining,sockets,time.monotonic()+30))
                import p2f_transition_path as path
                generated.extend(path.paths(guided,setups,remaining,sockets,time.monotonic()+12))
                report["joint_controls"]+=len(generated)
                controls.extend(generated)
            if goal == "balanced":
                controls.extend(staged.conservative(guided, remaining))
                measured = staged.economical(guided, remaining, measured=True)
                if measured:
                    controls.append(measured)
            if goal == "offense":
                for index, b in enumerate(guided["bundles"]):
                    in_band = {k:o for k,o in b["options"].items() if o.get("price_band") == amount
                               and (o.get("fit") or {}).get("trial", {}).get("dps", 0) > 0}
                    if not in_band:
                        continue
                    restricted = list(guided["bundles"])
                    restricted[index] = dict(b, required=True, options={"": b["options"][""], **in_band})
                    alternative = staged.economical(dict(guided, bundles=restricted), remaining)
                    if alternative:
                        controls.append(alternative)
            for plan in controls:
                if not any(all(plan.get(k) == q.get(k) for k in ("ids", "runes", "transfers","joint_setup")) for q in plans):
                    plans.append(plan)
            if combined:
                import p2f_incumbent as incumbent
                prior=report.get("prior_recipes",{}).get(f"{float(amount)}/{goal}",[])
                for restored in incumbent.restore(guided,prior):
                    plans.append(restored)
                    report["restored"]=report.get("restored",0)+1
            previous=report.get("prior_controls",{}).get(f"{amount}/{goal}")
            if previous:
                full.panel.previous_control(guided,plans,previous)
            for plan in plans:
                ids = [k for k in plan["ids"] if k]
                if len(ids) != len(set(ids)) or plan["total"] > s["budget"]:
                    raise ValueError("Duplicate item or budget overflow")
                token = "v" + full.fingerprint([plan["ids"], plan["runes"], plan.get("transfers"),plan.get("joint_setup")])[:14]
                plan["token"] = token
                if token not in trials:
                    trials[token] = fitted(xml, s, plan)
            cases.append((amount, goal, plans))
    # Exact matches only, in this buyer's unchanged main skill and baseline.
    reused = {k:measured_xml[v] for k,v in trials.items() if v in measured_xml}
    rows = {**reused, **batch(xml, {k:v for k,v in trials.items() if k not in reused})}
    if portfolio:
        feedback = {}
        for amount,goal,plans in cases:
            state = dict(guided,goal=goal,budget=units(amount*board["rates"]["divine"]))
            for p in plans:
                p["pob"] = dict(before=base, after=rows[p["token"]])
            parents = [p for p in plans if eligible(p["pob"]["after"]) and not search.mechanisms(state,p)]
            added = baskets.refine(state, plans, baskets.frontier(parents), time.monotonic()+20)
            if combined and goal=="balanced":
                repaired=list(bridge.corrections(state,plans,sockets,time.monotonic()+12))
                plans.extend(repaired)
                added=added+repaired
                report["joint_repaired"]=report.get("joint_repaired",0)+len(repaired)
            for p in added:
                token = "v"+full.fingerprint([p["ids"],p["runes"],p.get("transfers"),p.get("joint_setup")])[:14]
                p["token"] = token
                if token not in rows and token not in feedback:
                    feedback[token] = fitted(xml,state,p)
        rows.update(batch(xml,feedback))
        report["refined_trials"] = len(feedback)
        if combined:
            extra_trials = {}
            for amount,goal,plans in cases:
                state=dict(guided,goal=goal,budget=units(amount*board["rates"]["divine"]))
                for plan in plans:
                    plan["pob"]=dict(before=base,after=rows[plan["token"]])
                for p in list(bridge.complement(state,plans,setups)):
                    token="v"+full.fingerprint([p["ids"],p["runes"],p.get("transfers"),p["joint_setup"]])[:14]
                    p["token"]=token
                    if token not in rows and token not in extra_trials:
                        extra_trials[token]=fitted(xml,state,p)
                    plans.append(p)
            if extra_trials:
                rows.update(batch(xml,extra_trials))
            report["complement_trials"]=len(extra_trials)
    report["reused_probes"] = len(reused)
    report["cases"] = []
    standalone = {}
    # A cheaper verified alternative can compete in every larger cap. Never borrow
    # candidates from a higher budget, a different buyer or a different archive.
    for amount, goal, _ in cases:
        plans = list({p["token"]: p for limit, _, options in cases if limit <= amount
                      for p in options if p["total"] <= units(amount * board["rates"]["divine"])}.values())
        record = {
            "budget": amount,
            "goal": goal,
            "baseline": {k: base["stats"].get(k) for k in ("EffectiveMovementSpeedMod", *ev.MANA_FIELDS, "LifeCost", "ChaosResist")},
            "solved": len(plans),
            "valid": 0,
            "spent": 0,
            "slots": [],
            "gain": None,
            "status": "keep" if eligible(base) else "unresolved",
        }
        score = 0
        record["repairs"] = 0
        record["dominated"] = 0
        record["probe_upgrade"] = any(
            cost <= units(amount * board["rates"]["divine"])
            and ev.net(
                *delta,
                cost,
                dict(s, goal=goal, budget=units(amount * board["rates"]["divine"])),
            )
            > 0
            for cost, delta in singles
        )
        record["blocked_by"] = blocked = {}
        for p in plans:
            row = rows[p["token"]]
            gain = ev.gain(base, row)
            failures = failed_requirements(metrics(row))
            if not gain:
                failures.append("missing_gain")
            if p["deferred"]:
                failures.append("deferred")
            if failures:
                step = staged.progress(base, row)
                if (step and costs_ok(base,row) and not p["deferred"] and p["total"] > 0 and not search.mechanisms(s, p)
                        and step["reduced"] > record.get("progress", {}).get("reduced", 0)):
                    record["progress"] = dict(step, spent=p["total"]/10, after_panel=metrics(row),
                                              transfers=p.get("transfers"), gain=gain, setup=p.get("joint_setup"),
                                              slots=[b["slot"] for b,k in zip(s["bundles"],p["ids"]) if k],
                                              augments=[[g.get("slot"),g["name"],g["cnt"],g["cost_ex"]] for g in p["runes"]])
                for key in failures:
                    blocked[key] = blocked.get(key, 0) + 1
                continue
            issues = search.mechanisms(s, p)
            if issues:
                blocked["mechanism"] = blocked.get("mechanism", 0) + 1
                record.setdefault("warnings", []).append(issues)
                record.setdefault("review_only", []).append({
                    "issues": issues, "gain": gain, "spent":p["total"]/10,
                    "tradeoffs":ev.tradeoffs(base,row), "after":metrics(row),
                })
                continue
            record["valid"] += 1
            record.setdefault("candidates", []).append(
                {
                    "token": p["token"],
                    "setup":p.get("joint_setup"),
                    "augments":[[g.get("slot"),g["name"],g["cnt"],g["cost_ex"]] for g in p["runes"]],
                    "mechanisms": search.mechanism_review(s, p),
                    "gain": gain,
                    "cost": p["total"] / 10,
                    "parts": {b["slot"]: b["options"][k]["price_ex"] for b,k in zip(s["bundles"],p["ids"]) if k},
                    "costs_ok": costs_ok(base, row),
                    "metrics": {k: row["stats"].get(k) for k in record["baseline"]},
                    "risks": ev.tradeoffs(base, row),
                    "slots": [
                        b["slot"]
                        for b, k in zip(s["bundles"], p["ids"], strict=True)
                        if k
                    ],
                }
            )
            if not eligible(base):
                record["repairs"] += 1
            if max(gain) <= 0 and p["total"]:
                record["dominated"] += 1
            if not costs_ok(base, row) or ev.tradeoffs(base, row):
                continue
            # Test acceptance criterion: no loss on either axis, net of spending.
            value = ev.net(
                *gain,
                p["total"],
                dict(s, goal=goal, budget=units(amount * board["rates"]["divine"])),
            )
            if min(gain) >= 0 and value > score and p["total"] > 0:
                score = value
                slots = [
                    b["slot"] for b, k in zip(s["bundles"], p["ids"], strict=True) if k
                ]
                if original:
                    standalone[p["token"]] = (fitted(original[0], s, dict(p,joint_setup=None)), p["total"])
                record.update(
                    status="upgrade", token=p["token"],
                    selection={b["slot"]:k for b,k in zip(s["bundles"],p["ids"],strict=True)},
                    gain=gain,
                    spent=p["total"] / 10,
                    slots=slots,
                    after=metrics(row), transfers=p.get("transfers"),
                )
        if portfolio:
            valid = {c["token"] for c in record.get("candidates", [])}
            checked = [dict(p,pob=dict(before=base,after=rows[p["token"]])) for p in plans if p["token"] in valid]
            frontier = {p["token"] for p in baskets.frontier(checked)}
            record["frontier"] = len(frontier)
            selected = dict(record,candidates=[c for c in record.get("candidates",[]) if c["token"] in frontier])
        else:
            selected = record
        record["joint_verified"]=selected["joint_verified"]=combined
        record["ranked"] = production_choice(selected, eligible(base), board["rates"]["divine"])
        if combined and record["ranked"] and record["ranked"].get("token"):
            pick=record["ranked"]
            winner=next(v for v in plans if v["token"]==pick["token"])
            if min(pick["gain"])>=0 and pick["costs_ok"] and not pick["risks"] and not pick["mechanisms"]:
                saved=incumbent.record(dict(guided,budget=units(amount*board["rates"]["divine"])),winner)
                if saved:
                    report.setdefault("recipes",{})[f"{float(amount)}/{goal}"]=[saved]
        if record["status"] != "upgrade":
            record["reason"] = (search.deficits(base, base) if not eligible(base) else {}) or (
                "no feasible basket" if not plans else "no verified strict gain")
        report["cases"].append(record)
    if standalone:
        source, reference = original
        alone = batch(source, {key: v[0] for key, v in standalone.items()})
        report["gear_only"] = {
            key: {
                "after": metrics(row),
                "gain": ev.gain(reference, row),
                "eligible": eligible(row),
                "risks": ev.tradeoffs(reference, row),
                "cost": standalone[key][1] / 10,
            }
            for key, row in alone.items()
        }


def joint_market(xml, folder, board, live, level):
    """Discover upgrades for worn rares even where the reference uses a unique."""
    _, rares, profile = full.targets(xml)
    marginal = full.pe.priorities.measure(xml)
    if not marginal:
        raise RuntimeError("PoB marginal measurements missing")
    full.pe.priorities.calibrate(profile, marginal)
    full.pe.affix_pools.assign(profile, full.pe.affix_pools.collect(rares))
    groups, entries = {}, []
    for e in rares:
        slot = e["slot"]
        local = full.pe.affix_pools.for_item(profile, e, slot)
        own = full.panel.sl._parse_mods_res_and_attrs(e["mods"])
        stats_pool = local.get("item_stats", {})
        routes = full.pe.planner.continuity_routes(e, stats_pool, dict(e, own=own), local)
        if not routes:
            continue
        raw, _, _ = full.panel.sl._build_trade2_query(
            dict(e, mods=[], base_type=""), "starter", None, {}, {}, max_req_level=level
        )
        pool = {}
        for route in routes:
            request = full.pe.planner.query(raw, route, stats_pool, board["rates"]["divine"] * 5)
            for item in full.market_page(folder, board, live, xml, request, local, e, level):
                pool[item["listing_id"]] = item
        groups[slot] = list(pool.values())
        entries.append(e)
        print("joint", slot, len(pool), flush=True)
    return entries, groups, profile


@pc.warm_search
def evaluate(
    low,
    high,
    folder,
    live,
    bands=False,
    replacement=False,
    joint=False,
    supplemental=False,
    archive=None,
    preview=False,
    quest_preview=False,
    low_only=False,
    tiered=False,
    budgets=None,
    protected_slots=(),
    transition=False,
    optional_uniques=(),
    controls_by_case=None,
    prior_recipes=None,
    portfolio=False,
    combined=False,
):
    xml, target, a, report = load_pair(low, high, supplemental)
    _, worn, _ = full.targets(xml)
    scope = {
        e["slot"] for e in worn if e["slot"] in full.panel.SLOTS and e["slot"] not in ("主手武器", "副手")
    }
    if tiered:
        if not archive:
            raise ValueError("Missing tiered market snapshot")
        scope.add("主手武器")
    scope.difference_update(protected_slots)
    boardfile = folder / "board.json"
    if live and not boardfile.exists():
        state = full.panel.read()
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
    level = report["levels"][0]
    if archive:
        if live:
            raise ValueError("Archive replay cannot use live queries")
        market = json.loads(archive.read_bytes())
        report["archive"] = full.fingerprint(market)
        _, entries, profile = full.targets(xml)
        entries = [e for e in entries if e["slot"] in scope and market.get(full.category(e))]
        groups = {}
        for e in entries:
            if e["slot"] in optional_uniques:
                e["worn_rarity"] = "unique"
            pool = [dict(o) for o in market[full.category(e)].values()]
            for item in pool:
                scores = full.pe._score_worn_item(
                    dict(item, name=item.get("live_display_name")), e["slot"], offense_profile=profile
                )
                item.update({k: scores[k] for k in ("quality", "offense_score", "defense_score")})
            groups[e["slot"]] = pool
    else:
        _, entries, profile, groups = full.capture(
            target,
            folder,
            board,
            live,
            coverage=True,
            scope=scope,
            buyer_level=level,
            bands=bands,
            replacement=(
                {e["slot"]: dict(e, own=full.panel.sl._parse_mods_res_and_attrs(e["mods"])) for e in worn},
                stats(a),
            )
            if replacement
            else None,
        )
    if joint and not archive:
        extra_entries, extra_groups, _ = joint_market(xml, folder, board, live, level)
        report["continuity"] = {}
        for e in extra_entries:
            slot = e["slot"]
            if slot not in groups:
                entries.append(e)
            pool = groups.setdefault(slot, [])
            old = {o["listing_id"] for o in pool}
            added = [
                dict(o, continuity_probe=True) for o in extra_groups[slot] if o["listing_id"] not in old
            ]
            pool.extend(added)
            report["continuity"][slot] = len(added)
    if not entries:
        raise ValueError("No overlapping rare slots")
    if quest_preview:
        import p2f_quest_panel as quests

        # Hold market listings fixed and only change the buyer's three reward flags.
        trial = ET.fromstring(xml)
        quests.apply(trial, dict.fromkeys(quests.SPIRIT, True))
        xml = ET.tostring(trial, encoding="unicode")
        changed = batch(xml, {"quest": xml})["quest"]
        if changed.get("main_skill") != a.get("main_skill") or changed.get("unverified_skill"):
            raise ValueError("Quest preview changed the main skill")
        report["quest_preview"] = metrics(changed)
        a = changed
    control = {}
    optimize(xml, target, a, control, False)
    report["relaxed"] = control
    improved, base = optimize(xml, target, a, report)
    if transition:
        import p2f_entry_transition as entry
        choice = entry.suggest(improved, level, base=base)
        if choice:
            trial = entry.apply(improved, choice, level)
            changed = batch(improved, {"transition": trial})["transition"]
            gain = ev.gain(base, changed)
            if (not gain or min(gain) < 0 or ev.tradeoffs(base, changed) or changed.get("unverified_skill")
                    or search.deficits(base, changed) != choice["gaps"]):
                raise ValueError("Transition did not reproduce")
            report["transition"] = entry.describe(choice)
            report["before_transition"] = report["bd"]
            report["bd"] = metrics(changed)
            report["bd_gain"] = ev.gain(a, changed)
            improved, base = trial, changed
    if preview:
        options = search.spirit_review(improved, 16)
        choice = next((x for x in options if x["remaining"] >= 0), None)
        if not choice:
            raise ValueError("No complete reservation repair proposed")
        trial = ET.fromstring(improved)
        for group in choice.get("groups") or [choice["group"]]:
            expert.selected(trial, group).set("enabled", "false")
        improved = ET.tostring(trial, encoding="unicode")
        changed = batch(improved, {"preview": improved})["preview"]
        gain = ev.gain(base, changed)
        if not gain or min(gain) < 0 or ev.tradeoffs(base, changed) or changed.get("unverified_skill"):
            raise ValueError("Reservation preview did not reproduce")
        report["reservation_preview"] = {"disabled": choice, "baseline": metrics(changed)}
        base = changed
    if prior_recipes:
        report["prior_recipes"]=prior_recipes
    if controls_by_case:
        report["prior_controls"]=controls_by_case
    report["bd_eligible"] = eligible(base)
    procurement(improved, base, board, entries, groups, profile, level, report, (xml, a) if joint else None, low_only=low_only, budgets=budgets, portfolio=portfolio,combined=combined)
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("market", type=Path)
    parser.add_argument("pairs", nargs="+", type=Path)
    parser.add_argument("--live", action="store_true")
    parser.add_argument(
        "--bands",
        action="store_true",
        help="Add high-roll or defence queries in three divine price bands",
    )
    parser.add_argument("--replacement", action="store_true")
    parser.add_argument("--joint", action="store_true")
    parser.add_argument(
        "--supplemental",
        action="store_true",
        help="Unverified characters, excluded from cross-player totals",
    )
    parser.add_argument("--archive", type=Path, help="Replay sanitized listings grouped by trade category")
    parser.add_argument(
        "--preview-reservation",
        action="store_true",
        help="Separate what-if only. Never included in stage audit.",
    )
    parser.add_argument("--preview-quest-spirit", action="store_true",
                        help="Assume all three Spirit rewards on a copy. Offline, excluded from audit.")
    args = parser.parse_args()
    if args.preview_quest_spirit and (args.preview_reservation or args.live):
        parser.error("Run the Spirit quest preview separately on cached listings")
    if len(args.pairs) % 2:
        parser.error("expected alternating low and high XML files")
    args.market.mkdir(parents=True, exist_ok=True)
    for low, high in zip(args.pairs[::2], args.pairs[1::2], strict=True):
        result = evaluate(
            low,
            high,
            args.market,
            args.live,
            args.bands,
            args.replacement,
            args.joint,
            args.supplemental,
            args.archive,
            args.preview_reservation,
            args.preview_quest_spirit,
        )
        output = args.market / (
            low.stem
            + "-"
            + high.stem
            + (".archive" if args.archive else "")
            + (".supplemental" if args.supplemental else "")
            + (".joint" if args.joint else "")
            + (".replacement" if args.replacement else "")
            + (".bands" if args.bands else ".verified")
        )
        if args.preview_quest_spirit:
            output = output.with_name(output.name + ".quest-preview")
        if args.preview_reservation:
            output=output.with_name(output.name+".preview")
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2), "utf8")
        print(
            output,
            result["bd_gain"],
            [c["status"] for c in result["cases"]],
            flush=True,
        )


if __name__ == "__main__":
    main()
