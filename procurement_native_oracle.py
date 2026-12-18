"""Small real-order item Cartesian product; no live queries or order mutation."""
import itertools
import json
import time

import p2f_purchase_panel as panel
import p2f_portfolio as search
from p2f_purchase_solver import units, solve


def run(s, jewels=False):
    if s.get("paid") or s.get("prior") or s.get("retired") or not s.get("xml"):
        raise ValueError("Requires an unpaid character order with native PoB XML")
    # Freeze all optional processing. This oracle measures gear choice alone.
    s.update(flex=0, allow_anoint=False, allow_finishing=False)
    s.pop("attr_pool", None)
    variable = 0
    for b in s["bundles"]:
        old = b["options"][""]
        if b["lock"] is None and variable < 3 and (not jewels or panel.jewel_slot(b["slot"])):
            keys = [k for k in b["options"] if k and k not in s["excluded"]]
            def order(k):
                o = b["options"][k]
                return (sum(min(0,o["delta"][a]) for a in panel.RES),
                        ((o.get("fit") or {}).get("trial") or {}).get("dps",0), o.get("quality",0), -o["price_ex"])
            keys = sorted(keys,key=order,reverse=True)[:2]
            if keys:
                variable += 1
            b["options"] = {"":old,**{k:b["options"][k] for k in keys}}
        else:
            b.update(lock="",options={"":old})
        for o in b["options"].values():
            o.update(holes=0,free=0,replaceable=None,rune_choices=[])
    if variable<2:
        raise ValueError("Not enough slots")
    rows = []
    for ids in itertools.product(*(b["options"] for b in s["bundles"])):
        if len(set(ids)-{""})!=sum(bool(k) for k in ids):
            continue
        total = sum(units(b["options"][k]["price_ex"]) for b,k in zip(s["bundles"],ids) if k)
        if total>s["budget"] or any(b["required"] and not k for b,k in zip(s["bundles"],ids)):
            continue
        rows.append(dict(ids=list(ids),total=total,runes=[],points=dict.fromkeys(panel.ATTR,0),
                         transfers={},achieved={},stats={},finishes=[]))
    batch = panel.simulate(s,rows[0],rows[1:])
    valid = {}
    for i,p in enumerate(rows):
        after = batch["after" if i==0 else f"alt{i-1}"]
        p["pob"] = dict(before=batch["before"],after=after)
        if not search.measured(p) or panel.attributes.check(s,p) or panel.needs.verify(s,p):
            continue
        if min(after["res"][:3])<75 or after["metrics"]["SpiritUnreserved"]<0 or panel.joint.mechanisms(s,p):
            continue
        valid[tuple(p["ids"])] = p
    if not valid:
        raise ValueError("No native controls")
    report = {}
    for tier in ("low","high"):
        s["profile"]["search_depth"]=tier
        for goal in ("balanced","offense","defense"):
            s["goal"]=goal
            primary = solve(s)
            plans = [primary] if primary else []
            deadline = time.monotonic()+35
            search.seeds(s,plans,deadline)
            def tested():
                return [valid[tuple(p["ids"])] for p in plans if tuple(p["ids"]) in valid]
            for _ in range(1 if tier=="low" else 2):
                search.refine(s,plans,search.frontier(tested()),deadline)
            best = panel.weapons.pob_choice(list(valid.values()),goal,s["budget"])
            winner = panel.weapons.pob_choice(search.frontier(tested()),goal,s["budget"])
            def value(p):
                return 100+panel.evidence.net(*search.measured(p),p["total"],s)
            gap = 100*(value(best)-value(winner))/value(best)
            report[tier+"-"+goal]=dict(exhaustive=len(rows), feasible=len(valid), measured=len(tested()),
                optimal=value(best),actual=value(winner),gap=gap,spent=winner["total"]/10,
                gain=search.measured(winner))
            if gap>=(8 if tier=="low" else 3):
                raise AssertionError(report)
    return report


if __name__=="__main__":
    import argparse
    from copy import deepcopy
    parser = argparse.ArgumentParser()
    parser.add_argument("--order", default="active")
    parser.add_argument("--jewel-pool")
    args = parser.parse_args()
    order = panel.read(args.order)
    jewel_order = deepcopy(order)
    if args.jewel_pool:
        archive = panel.read(args.jewel_pool)
        # Use only item data, never scores measured against a different snapshot.
        pools = {b["slot"]:b["options"] for b in archive["bundles"] if panel.jewel_slot(b["slot"])}
        for b in jewel_order["bundles"]:
            if b["lock"] is not None:
                continue
            for k,o in pools.get(b["slot"],{}).items():
                if not k or k in archive["excluded"] or o.get("stale_reserved"):
                    continue
                o.pop("fit",None)
                for field in list(o):
                    if field.startswith("pob_"):
                        o.pop(field)
                o["delta"] = {a:v-b["options"][""]["own"].get(a,0) for a,v in o["own"].items()}
                b["options"].setdefault(k,o)
    print(json.dumps(run(order),ensure_ascii=False))
    print(json.dumps(run(jewel_order,jewels=True),ensure_ascii=False))
