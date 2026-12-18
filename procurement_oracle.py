"""Independent small-market oracle: enumerate every gear ID and free-hole rune assignment."""
import itertools
import json
import random
import time

import p2f_portfolio as search
import p2f_weapon_market as market
from p2f_purchase_solver import ATTR, RES, RUNE, solve, units


def fixture(seed, tier):
    rng = random.Random(seed)
    s = dict(bundles=[], base=dict.fromkeys(ATTR + RES, 75), goal=("balanced","offense","defense")[seed%3],
             excluded=[], paid={}, prior=0, retired=[], budget=(90,160,240,320)[seed%4], chaos=35,
             flex=0, adaptive=False, extra={}, level=75, profile={"search_depth":tier},
             rates={code:(2 if amount <= 14 else 4) for _,code,_,amount,_ in RUNE})
    for i,slot in enumerate(("头盔","左戒","右戒")):
        options = {}
        for n in range(3):
            k = "" if not n else ("shared" if n == 1 and i else f"{i}-{n}")
            d,e = (rng.randrange(0,12),rng.randrange(0,10)) if k else (0,0)
            delta = dict.fromkeys(ATTR + RES, 0)
            if k:
                delta.update(cold=rng.choice([-12,0,12]), light=rng.choice([-10,0,10]))
            options[k] = dict(name=k or "keep", holes=int(i==0), free=int(i==0), req={},
                              price_ex=rng.randint(1,12) if k else 0, quality=d+e,
                              own=dict.fromkeys(ATTR + RES,0), delta=delta,
                              fit=dict(baseline=0,trial=dict(dps=d,ehp=e)), mods=[])
        s["bundles"].append(dict(slot=slot,entry={},lock=None,required=False,options=options))
    if seed%5==0:
        s["bundles"][1]["lock"]="shared"
        s["paid"]["shared"]=20
    if seed%4==1:
        s["excluded"].append("2-2")
    if seed%3==1:
        s["bundles"][0]["required"]=True
    return s


def enumerate_all(s):
    for ids in itertools.product(*(b["options"] for b in s["bundles"])):
        rows = list(zip(s["bundles"], ids))
        if any((b["lock"] is not None and k != b["lock"]) or (b["required"] and not k)
               or k in s["excluded"] or (k in s["paid"] and k != b["lock"]) for b,k in rows):
            continue
        if len(set(ids)-{""}) != sum(bool(k) for k in ids):
            continue
        cost = sum(s["paid"].values()) + sum(units(b["options"][k]["price_ex"]) for b,k in rows if k not in s["paid"])
        for rune in [None,*RUNE]:
            total = cost + (units(s["rates"][rune[1]]) if rune else 0)
            if total > s["budget"]:
                continue
            if all(s["base"][a] + sum(b["options"][k]["delta"][a] for b,k in rows)
                   + (rune[3] if rune and rune[0]==a else 0) >= 75 for a in RES[:3]):
                yield dict(ids=list(ids), total=total)


def measure(s,p):
    trials = [b["options"][k]["fit"]["trial"] for b,k in zip(s["bundles"],p["ids"])]
    # Non-additive interaction is invisible to the pre-ranker.
    synergy = 6 if p["ids"][0]=="0-2" and p["ids"][2]=="2-2" else 0
    before = dict(main_skill="fixture",dps_after=100,ehp_after=100)
    after = dict(before,dps_after=100+sum(t["dps"] for t in trials)+synergy,
                 ehp_after=100+sum(t["ehp"] for t in trials))
    p["pob"] = dict(before=before,after=after)
    return 100 + search.evidence.net(*search.measured(p),p["total"],s)


def run(n=120, *, premium=False):
    results = {}
    for tier in ("low","high"):
        misses = invalid = feasible = combos = 0
        losses = []
        for seed in range(n):
            s = fixture(seed,tier)
            if premium:
                s["div"]=369
                s["budget"]=units(s["div"]*(100 if seed%2 else 200))+sum(s["paid"].values())
                for b in s["bundles"]:
                    for o in b["options"].values():
                        o["price_ex"]*=s["div"]*8
            oracle = list(enumerate_all(s))
            combos += len(oracle)
            legal = {(tuple(p["ids"]),p["total"]) for p in oracle}
            primary = solve(s)
            plans = [primary] if primary else []
            deadline = time.monotonic()+30
            search.seeds(s,plans,deadline)
            for p in plans:
                measure(s,p)
            for _ in range(1 if tier=="low" else 2):
                for p in search.refine(s,plans,search.frontier(plans),deadline):
                    measure(s,p)
            invalid += sum((tuple(p["ids"]),p["total"]) not in legal for p in plans)
            if not oracle:
                continue
            feasible += 1
            if not plans:
                misses += 1
                continue
            best = max(measure(s,p) for p in oracle)
            cash=s["budget"]-sum(s["paid"].values()) if premium else 0
            winner = market.pob_choice(search.frontier(plans),s["goal"],s["budget"],premium_cash=cash)
            losses.append(100*(best-measure(s,winner))/best)
        results[tier] = dict(cases=n,feasible=feasible,legal_combinations=combos,invalid=invalid,misses=misses,
                             mean_gap=sum(losses)/len(losses),max_gap=max(losses))
        print(json.dumps(results[tier]),flush=True)
    return results


if __name__ == "__main__":
    for tier,r in run().items():
        if r["invalid"] or r["misses"] >= .01*r["feasible"] or r["max_gap"] >= (8 if tier=="low" else 3):
            raise SystemExit("oracle threshold failed: "+tier)
