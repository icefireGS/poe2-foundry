"""High-budget controls. Only native, same-baseline measurements decide the purchase."""
import itertools
import time

from p2f_purchase_solver import spent, units


def available(s):
    if not s.get("div") or not s.get("budget") or s.get("goal") not in ("offense","balanced","defense"):
        return 0
    cash=s["budget"]-spent(s)
    return cash if cash>=units(100*s["div"]) else 0


def probe_keys(s, offers):
    cash=available(s)
    if not cash:
        return []
    result=[]
    for lo,hi in ((.25,.5),(.5,1),(.05,.25)):
        rows=[(k,o) for k,o in offers if k and k not in s["excluded"] and k not in s["paid"]
              and not o.get("stale_reserved") and lo*cash<units(o.get("price_ex"))<=hi*cash]
        if rows:
            result.append(max(rows,key=lambda x:(x[1].get("quality",0),-x[1]["price_ex"]))[0])
    return result


def allocations(s,space):
    """Reserve a major purchase, or two complementary slots, and let the LP refit everything else."""
    cash=available(s)
    if not cash:
        return
    weight={"offense":.8,"defense":.2}.get(s["goal"],.5)
    leaders=[]
    for i,(b,keys) in enumerate(zip(s["bundles"],space)):
        if b["lock"] is not None:
            continue
        tiers={}
        for k in keys:
            if not k:
                continue
            o=b["options"][k]
            cost=units(o.get("price_ex"))
            trial=(o.get("fit") or {}).get("trial")
            if not trial or not .05*cash<=cost<=cash:
                continue
            d,e=trial["dps"],trial["ehp"]
            score=weight*d+(1-weight)*e-5*cost/cash
            if score<=0:
                continue
            band=0 if cost<=cash*.25 else 1 if cost<=cash*.5 else 2
            row=(score,-cost,i,k)
            tiers[band]=max(row,tiers.get(band,row))
        leaders.extend(tiers.values())
    leaders.sort(reverse=True)
    pairs=[]
    for (a,c,i,k),(b,d,j,h) in itertools.combinations(leaders,2):
        if i!=j and k!=h and -(c+d)<=cash:
            pairs.append((a+b,c+d,i,k,j,h))
    pairs.sort(reverse=True)
    distinct=set()
    for n in range(len(leaders)):
        _,_,i,k=leaders[n]
        if i not in distinct:
            yield {i:k}
            distinct.add(i)
        if n<len(pairs):
            _,_,i,k,j,h=pairs[n]
            yield {i:k,j:h}


def expand(s, plans, space, deadline, probes):
    import p2f_portfolio as portfolio
    cash=available(s)
    if not cash or time.monotonic()>=deadline:
        return
    # A cheaper complete basket is a control even when no premium single wins.
    sub=dict(s,budget=spent(s)+cash//2)
    portfolio.generate(sub,plans,[({},s["goal"],False)],1,deadline)
    requests=((pins,s["goal"],False) for pins in allocations(s,space))
    portfolio.generate(s,plans,requests,probes*2,deadline)


def marginal(ranked,goal,cash):
    """Compare actual relative benefit to the extra spend, within the same safety class."""
    winner=max(ranked,key=lambda row:row[:-1])
    if not cash or not winner[0] or not winner[1]:
        return winner[-1]
    weight={"offense":.8,"defense":.2}.get(goal,.5)
    pool=[r for r in ranked if r[:4]==winner[:4] and
          r[-1].get("preference_hits",0)==winner[-1].get("preference_hits",0) and
          r[-1].get("utility_score",0)==winner[-1].get("utility_score",0)]
    best=winner
    for row in sorted(pool,key=lambda r:r[:-1],reverse=True):
        if row[-1]["total"]>=best[-1]["total"]:
            continue
        diff=winner[-1]["total"]-row[-1]["total"]
        if diff<=0:
            continue
        a=winner[-1]["pob"]["after"]
        b=row[-1]["pob"]["after"]
        d=100*(a["dps_after"]/b["dps_after"]-1)
        e=100*(a["ehp_after"]/b["ehp_after"]-1)
        # Require at least 0.5% weighted improvement per additional 10% of cash.
        # Never accept an unbounded loss on either axis in a cheaper alternative.
        hurdle=5*diff/cash
        if weight*d+(1-weight)*e<hurdle and max(d,e)<=2*hurdle:
            best=row
    return best[-1]
