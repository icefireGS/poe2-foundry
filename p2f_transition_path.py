"""Budget-limited, wearable steps. Verification never relaxes user floors or gear locks."""
import time
import p2f_joint_search as joint
import p2f_portfolio as portfolio
import p2f_staged_purchase as staged
from p2f_purchase_solver import solve,spent,units


def entry_budget(s):
    return (s.get("div") and s.get("budget") and 0<s["budget"]-spent(s)<=units(s["div"])
            and not s.get("jewels_only") and s.get("goal") in ("balanced","offense","defense"))


def paths(s,setups,balance,sockets,deadline):
    if not entry_budget(s) or balance is None:
        return
    space=portfolio.choices(s)
    bundles=[]
    for b,keys in zip(s["bundles"],space):
        opts={"":b["options"][""]}
        for k in keys:
            if not k:
                continue
            o=b["options"][k]
            if b["lock"] is None and joint.mechanisms({"bundles":[b]},{"ids":[k]}):
                continue
            opts[k]=o
        if b["lock"] is None and b["slot"]=="鞋子" and not b["required"]:
            import re
            def speed(o):
                values=[int(a or b) for a,b in re.findall(r"移动速度提高\s*(\d+)%|(\d+)% increased Movement Speed",
                                                          " ".join(map(str,o.get("mods",()))))]
                return max([o.get("ms_val") or 0,*values])
            floor=speed(opts[""])
            opts={k:o for k,o in opts.items() if not k or speed(o)>=floor}
        bundles.append(dict(b,options=opts))
    seen=set()
    cache={}
    for setup in setups:
        remaining=setup.get("reservation",{}).get("remaining",balance)
        if remaining not in cache:
            pool=cache[remaining]=[]
            guide=dict(s,bundles=bundles,_economy=True,_optional_stage=True,
                       _spirit_balance=remaining,_progressive=True)
            def attempts():
                for gear in ({},{"_augments":sockets} if sockets else {}):
                    for mode in ("balanced","offense","defense","cost"):
                        yield dict(guide,**gear,goal=mode)
                    yield dict(guide,**gear,_measured_only=True)
                for limit in (1,2):
                    yield dict(guide,_stage_limit=limit)
                    if sockets:
                        yield dict(guide,_stage_limit=limit,_augments=sockets)
                # Compare one affordable upgrade in each slot, including less
                # expensive repairs hidden by a multi-piece objective.
                for i,b in enumerate(bundles):
                    if b["lock"] is not None or len(b["options"])<2:
                        continue
                    fixed={j:"" for j,x in enumerate(bundles) if i!=j and not x["required"] and x["lock"] is None}
                    single=list(bundles)
                    single[i]=dict(b,required=True)
                    yield dict(guide,bundles=single,_forced=fixed)
                    # The cheapest ceiling repair may lose life. Test affordable
                    # life rolls separately before the global proxy breaks ties.
                    if b["slot"]=="鞋子":
                        import re
                        def life(o):
                            return max([0]+[int(a or z) for a,z in re.findall(
                                r"\+(\d+) 生命上限|\+(\d+) to maximum Life"," ".join(map(str,o.get("mods",()))))])
                        ranked=sorted((k for k in b["options"] if k),
                                      key=lambda k:(-life(b["options"][k]),b["options"][k]["price_ex"]))
                        cheap=[k for k in ranked if units(b["options"][k]["price_ex"])<=(s["budget"]-spent(s))//3]
                        defensive=[]
                        for axis in ("armour","evasion","es"):
                            def value(k):
                                return (b["options"][k].get("def_props") or {}).get(axis) or 0
                            if cheap:
                                best=max(cheap,key=value)
                                if value(best)>0:
                                    defensive.append(best)
                        for k in dict.fromkeys(cheap[:2]+ranked[:1]+defensive):
                            yield dict(guide,_forced={**fixed,i:k})
                for i,b in enumerate(bundles):
                    if b["lock"] is not None or b["required"] or len(b["options"])<2:
                        continue
                    yield dict(guide,_forced={i:""})
            for trial in attempts():
                if time.monotonic()>=deadline:
                    break
                try:
                    plan=solve(trial,allow_shortfall=not s.get("floors"))
                except ValueError as exc:
                    if "求解超时" not in str(exc):
                        raise
                    continue
                if not plan or plan["total"]<=spent(s) or not portfolio.feasible(s,dict(plan,res_gaps={})):
                    continue
                pool.append(plan)
        for plan in cache[remaining]:
            p=dict(plan,joint_setup=setup)
            mark=portfolio.signature(p)
            if mark not in seen:
                seen.add(mark)
                yield p

def complement(entry,stats,worn,before,others):
    """Cover the resistance lost when a ring suffix buys a missing attribute."""
    import p2f_affix_rules as rules
    gaps=joint.deficits(before,before)
    if entry["slot"]!="腰带" or not any(k in gaps for k in joint.ATTR):
        return
    own=worn.get("own") or {}
    axes=[("life",95)]
    if own.get("chaos",0)>0:
        axes.append(("chaos",own["chaos"]))
    losses={k:max([0]+[o.get(k,0) for o in others])+own.get(k,0) for k in joint.RES[:3] if k in gaps}
    if not losses or not max(losses.values()):
        return
    axes.extend(sorted(losses.items(),key=lambda x:-x[1])[:1])
    chosen={}
    for key,n in axes:
        for sid,r in stats.items():
            if not sid.startswith("explicit.") or not r.get("roll"):
                continue
            if key in joint.RES:
                if not r["text"].startswith(joint.LABELS[key]+"抗性"):
                    continue
            elif r.get("key")!=key:
                continue
            if rules.fits([*chosen,sid],stats,rules.limits(entry)):
                chosen[sid]=min(n,int(r["roll"]))
                break
    if len(chosen)==len(axes):
        return dict(ids=tuple(chosen),minimums=chosen,name="腰带分担戒指抗性",sort="",loose=False)


def boot_routes(entry,stats,worn,before):
    """A cheap boot that caps resists can still lose the character's main defence."""
    if entry["slot"]!="鞋子":
        return
    route=joint.repair_route(entry,stats,worn,before,economy=True)
    if route and any(stats[sid].get("key")=="boots_ms" for sid in route["ids"]):
        for axis in ("ar","ev"):
            yield dict(route,sort=axis)


def routes(entry,stats,worn,before):
    """Keep the contribution of the removed piece, then price smaller repairs."""
    if entry["slot"] not in joint.SLOTS:
        return
    seen=set()
    for economy in (False,True):
        route=joint.repair_route(entry,stats,worn,before,economy=economy)
        if route:
            key=tuple(sorted(route["minimums"].items()))
            if key not in seen:
                seen.add(key)
                yield route
