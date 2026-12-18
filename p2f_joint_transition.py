"""Bounded, opt-in changes to reservations and small passives evaluated on actual baskets."""
import re
import time
import xml.etree.ElementTree as ET

import p2f_augments as aug
import p2f_expert_pob as expert
import p2f_joint_search as joint
import p2f_portfolio as portfolio
import p2f_purchase_evidence as ev
import p2f_staged_purchase as staged
from p2f_purchase_solver import spent, solve


def apply(xml, setup):
    if not setup:
        return xml
    if setup.get("reservation"):
        xml = joint.apply_reservation(xml, setup["reservation"])
    swap = setup.get("swap")
    if swap:
        root = ET.fromstring(xml)
        spec = expert.tree.spec_of(root)
        ids = set(spec.get("nodes","").split(","))
        if swap["remove"] not in ids or swap["add"] in ids:
            raise ValueError("天赋树已变化，请重新生成组合")
        spec.set("nodes", ",".join(sorted((ids-{swap["remove"]})|{swap["add"]})))
        for url in spec.findall("URL"):
            spec.remove(url)
        xml = ET.tostring(root,encoding="unicode")
    return xml


def describe(setup):
    parts = []
    if setup.get("reservation"):
        parts.append("停用 "+setup["reservation"]["skill"])
    if setup.get("swap"):
        parts.append("等点换天赋 "+setup["swap"]["label"])
    return "；".join(parts)


def configurations(xml, state, base, *, swap_shortfall=False):
    stats = base.get("stats") or base.get("metrics") or {}
    balance = stats.get("SpiritUnreserved")
    if balance is None:
        return []
    profile = state.get("profile") or {}
    core = profile.get("core_skills") or []
    protected = {str(x).casefold() for x in ([core] if isinstance(core,str) else core)}
    options = [{}]
    if (balance < 0 or swap_shortfall) and not state.get("confirmed_reservation"):
        for row in joint.spirit_review(xml,16,allow_surplus=swap_shortfall):
            if any(k.casefold() in protected for k in row["skill"].split("、")):
                continue
            options.append(dict(reservation=row))
            if len(options)>=3:
                break
    root = ET.fromstring(xml)
    spec = expert.tree.spec_of(root)
    original = set(spec.get("nodes","").split(","))
    locked = {str(x) for seq in (profile.get("core_nodes"),state.get("locked_nodes"),
                                  (state.get("tree_context") or {}).get("locked_nodes"))
              for x in (seq or [])}
    changes = []
    try:
        for label, trial, _, _ in expert.tree_trials(root,None):
            ids = set(expert.tree.spec_of(trial).get("nodes","").split(","))
            drop = next(iter(original-ids))
            if drop not in locked:
                changes.append(dict(remove=drop,add=next(iter(ids-original)),label=label))
    except ValueError:
        pass
    scenes = [{"id":"base","xml":xml}]
    for index, swap in enumerate(changes):
        scenes.append({"id":str(index),"xml":apply(xml,{"swap":swap})})
    if not changes:
        return options
    rows = ev.batch(xml,scenes,timeout_sec=18).get("batch") or {}
    neutral = rows.get("base") or {}
    ranked = []
    for i,swap in enumerate(changes):
        row = rows.get(str(i)) or {}
        gain = ev.gain(neutral,row)
        if not gain or row.get("unverified_skill"):
            continue
        delta = ev.mana_delta(neutral,row) or 0
        ranked.append((sum(gain),delta,swap))
    best = []
    for axis in (0,1):
        if ranked:
            winner = max(ranked,key=lambda x:x[axis])
            if winner[axis]>0 and winner[2] not in best:
                best.append(winner[2])
    return [dict(option,swap=swap) if swap else option for option in options for swap in [None,*best]]


def resources(s):
    """Use priced, compatible socket effects only. Preserve full original search in parallel."""
    source = s.get("augment_market") or aug.market()
    rows,types = {},{}
    for b in s["bundles"]:
        slot = b["slot"]
        if slot not in aug.ARMOUR:
            continue
        cat = aug.ARMOUR[slot]
        types[slot]=cat
        pool={}
        for g in aug.candidate_rows(cat,s["level"],source["prices"]):
            text=g["pob_line"]
            if g["cost"]<=0:
                continue
            # Keep the most efficient standard option and the highest roll per stat.
            if g["stats"]:
                group=tuple(sorted(k for k,v in g["stats"].items() if v))
                if not group:
                    continue
                value=sum(g["stats"].values())
                score=0
            else:
                match=re.fullmatch(r"(\d+)% increased Mana Regeneration Rate|\+(\d+) to maximum (Mana|Life)",text)
                if not match:
                    continue
                group=match[3] or "regen"
                value=int(match[1] or match[2])
                score=1
            pool.setdefault(group,[]).append((value,dict(g,score=score,regen_control=group=="regen")))
        choices=[]
        for group,items in pool.items():
            cheap=max(items,key=lambda x:x[0]/x[1]["cost"])
            choices.append(cheap[1])
            strong=max(items,key=lambda x:x[0])
            if strong[0]>cheap[0] and not isinstance(group,str):
                choices.append(strong[1])
        if choices:
            rows[slot]=choices
    return dict(rows=rows,types=types) if rows else {}


def ordinary_pool(s):
    base=[]
    for b in s["bundles"]:
        opts={k:o for k,o in b["options"].items() if not o.get("premium") or k==b["lock"] or not k}
        base.append(dict(b,options=opts))
    # Unaffordable premium offers are already filtered by the LP.
    cash=None if s.get("budget") is None else s["budget"]-spent(s)
    if any(k not in a["options"] and (cash is None or round(o.get("price_ex",0)*10)<=cash)
           for a,b in zip(base,s["bundles"]) for k,o in b["options"].items()):
        return dict(s,bundles=base,_ordinary_only=True)


def controls(s, setups, balance, sockets, deadline):
    """Re-solve sockets, gear and attributes for each distinct reservation requirement."""
    seen=set()
    cache={}
    # Rebuild the ordinary reservation branch independently of new expensive listings.
    subset=ordinary_pool(s) if any(x.get("reservation") for x in setups) else None
    if subset:
        original=[x for x in setups if x.get("reservation")]
        for p in controls(subset,original,balance,sockets,min(deadline,time.monotonic()+5)):
            seen.add(portfolio.signature(p))
            yield p
    for setup in setups:
        remaining = setup.get("reservation",{}).get("remaining",balance)
        if remaining not in cache:
            if time.monotonic()>=deadline:
                break
            variants=[]
            guide=dict(s,_optional_stage=True,_spirit_balance=remaining)
            if sockets:
                guide["_augments"]=sockets
            modes = ["sustain","steady","flexible","cost"]
            if (sockets and any(g.get("regen_control") for rows in sockets["rows"].values() for g in rows)
                    and any((o.get("fit") or {}).get("swap_risk") for b in s["bundles"] for o in b["options"].values())):
                modes.extend(["regen","regen_pair"])
            if setup.get("reservation"):
                from p2f_premium import available
                if available(s) and not s.get("_ordinary_only"):
                    modes.extend(["premium_damage","premium_defence"])
            for mode in modes:
                if time.monotonic()>=deadline:
                    break
                try:
                    if mode=="cost":
                        plan=solve(dict(guide,goal="cost"))
                    elif mode.startswith("premium_"):
                        # A cheap swap may balance a high-end piece. Keep the spirit
                        # change and both measured axes while reopening all slots.
                        direction="offense" if mode=="premium_damage" else "defense"
                        plan=staged.economical(dict(guide,goal=direction,_joint_boots=True),
                                               remaining,measured=True)
                    else:
                        trial=guide
                        if mode=="steady":
                            fixed=[]
                            for b in guide["bundles"]:
                                if b["required"] or b["lock"] is not None:
                                    fixed.append(b)
                                    continue
                                opts={"":b["options"][""]}
                                for k,o in b["options"].items():
                                    t=(o.get("fit") or {}).get("trial") or {}
                                    if k and t.get("dps",0)>=-0.05 and b["slot"]!="主手武器":
                                        opts[k]=o
                                fixed.append(dict(b,options=opts))
                            trial=dict(guide,bundles=fixed)
                        recovery={"regen":1,"regen_pair":2}.get(mode,0)
                        boots=mode=="flexible" or bool(recovery)
                        plan=staged.economical(dict(trial,_sustain_control=not boots,
                                                    _regen_sockets=recovery,_joint_boots=boots),remaining)
                except ValueError as exc:
                    if "求解超时" not in str(exc):
                        raise
                    continue
                if portfolio.feasible(s,plan) and plan["total"]>spent(s):
                    variants.append(plan)
            cache[remaining]=variants
        for p in cache[remaining]:
            plan=dict(p,joint_setup=setup)
            key=portfolio.signature(plan)
            if key not in seen:
                seen.add(key)
                yield plan

def eligible(s):
    return (1 <= (s.get("level") or 0) <= 80 and s.get("xml")
            and (s.get("tree_context") or {}).get("seed")
            and not s.get("jewels_only") and s.get("goal") in ("balanced","offense","defense"))


def panel_controls(s, before, seconds, cache=None):
    """Snapshot the actual worn configuration, not the reference character's tree."""
    import p2f_tree_optimizer as tree
    import p2f_purchase_attributes as attributes
    deadline = time.monotonic()+seconds
    balance=(before.get("metrics") or {}).get("SpiritUnreserved")
    if balance is None:
        return []
    context=s["tree_context"]
    seed=context["seed"]
    keep={"ids":[""]*len(s["bundles"]),"runes":[]}
    xml=tree.variant(tree.locked_xml(dict(s,current=keep)),set(map(str,seed["node_ids"])),
                     set(),attributes.layout(seed,keep))
    if cache is None:
        cache={}
    if "variants" not in cache:
        cache["variants"]=configurations(xml,s,before,swap_shortfall=cache.get("swap_shortfall",False))
    variants=cache["variants"]
    # A previously accepted small-node edit is already in the seed.
    if s.get("accepted_swap"):
        variants=[x for x in variants if not x.get("swap")]
    if "sockets" not in cache:
        cache["sockets"]=resources(s) if s.get("augment_market") else None
    import p2f_transition_path as path
    plans=list(controls(s,variants,balance,cache["sockets"],deadline))
    plans.extend(path.paths(s,variants,balance,cache["sockets"],min(deadline+6,time.monotonic()+12)))
    return plans


def safe(s, p):
    pair=p["pob"]
    gain=portfolio.measured(p)
    if not portfolio.feasible(s,p) or not gain or min(gain)<0 or max(gain)<=0 or ev.net(*gain,p["total"]-spent(s),s)<=0:
        return False
    before,after=pair["before"],pair["after"]
    metrics=after.get("metrics") or {}
    if (metrics.get("SpiritUnreserved") is None or metrics["SpiritUnreserved"]<0
            or ev.tradeoffs(before,after) or joint.mechanism_review(s,p)
            or aug.invalid_placements(s,p)):
        return False
    res=after.get("res") or []
    if len(res)<3 or any(v is None or v<75 for v in res[:3]):
        return False
    attrs=after.get("attributes") or {}
    return all(attrs.get(k) is not None and attrs.get("Req"+k) is not None
               and attrs[k]>=attrs["Req"+k] for k in ("Str","Int","Dex"))


def confirm(s, p):
    setup=p.get("joint_setup") or {}
    choice=setup.get("reservation")
    swap=setup.get("swap")
    if choice:
        if s.get("confirmed_reservation"):
            raise ValueError("技能保留配置已变化，请重新查价")
        joint.apply_reservation(s["xml"],choice)
    if swap:
        seed=s["tree_context"]["seed"]
        ids=list(map(str,seed["node_ids"]))
        if swap["remove"] not in ids or swap["add"] in ids or s.get("accepted_swap"):
            raise ValueError("天赋配置已变化，请重新查价")
        ids[ids.index(swap["remove"])]=swap["add"]
        seed["node_ids"]=ids
        s["accepted_swap"]=swap
    if choice:
        s["confirmed_reservation"]=choice
        s.pop("reservation_candidate",None)
    if setup:
        s.pop("attr_pool",None)


def reset(s):
    swap=s.get("accepted_swap")
    if swap:
        seed=s["tree_context"]["seed"]
        ids=list(map(str,seed["node_ids"]))
        if swap["add"] not in ids or swap["remove"] in ids:
            raise ValueError("天赋配置已变化，请刷新角色后重建方案")
        ids[ids.index(swap["add"])]=swap["remove"]
        seed["node_ids"]=ids
        s.pop("accepted_swap")
    s.pop("confirmed_reservation",None)


def corrections(s,plans,sockets,deadline,limit=4):
    """Keep each measured setup while repairing PoB-only requirements on its gear."""
    import p2f_purchase_attributes as attributes
    ranked=[]
    for p in plans:
        if "joint_setup" not in p or not p.get("pob") or not portfolio.feasible(s,p):
            continue
        gain=portfolio.measured(p)
        if not gain or joint.mechanism_review(s,p):
            continue
        before,after=(p["pob"][k] for k in ("before","after"))
        stats=after.get("stats") or after.get("metrics") or {}
        attrs=after.get("attributes") or stats
        retry=attributes.retry_state(s,p,attrs)
        if retry is None or stats.get("SpiritUnreserved") is None or stats["SpiritUnreserved"]<0:
            continue
        score=ev.net(*gain,p["total"]-spent(s),s)
        ranked.append(((not ev.tradeoffs(before,after),min(gain)>=0,score),p,retry))
    seen=set()
    generated=set()
    # A premium trial must not take the last correction slot from a cheaper
    # reservation repair. Keep its eligibility, locks and actual remaining cash.
    if ranked and not s.get("_ordinary_only"):
        subset=ordinary_pool(s)
        if subset:
            base_plans=[p for _,p,_ in ranked if (p.get("joint_setup") or {}).get("reservation") and
                        portfolio.feasible(subset,p)]
            for alt in corrections(subset,base_plans,sockets,min(deadline,time.monotonic()+4),limit):
                generated.add(portfolio.signature(alt))
                yield alt
    for _,p,retry in sorted(ranked,key=lambda x:x[0],reverse=True):
        setup=p["joint_setup"] or {}
        ids=tuple(p["ids"])
        if ids in seen:
            continue
        if len(seen)>=limit or time.monotonic()>=deadline:
            break
        seen.add(ids)
        before=p["pob"]["before"]
        balance=(before.get("metrics") or before.get("stats") or {}).get("SpiritUnreserved")
        balance=setup.get("reservation",{}).get("remaining",balance)
        trial=dict(retry,_optional_stage=True,_spirit_balance=balance)
        if sockets:
            trial["_augments"]=sockets
        for exact in (True,False):
            if time.monotonic()>=deadline:
                break
            try:
                if exact:
                    alt=solve(dict(trial,_forced=dict(enumerate(ids))))
                else:
                    alt=staged.economical(dict(trial,_joint_boots=True),balance)
            except ValueError as exc:
                if "求解超时" not in str(exc):
                    raise
                continue
            if portfolio.feasible(s,alt):
                alt["joint_setup"]=setup
                mark=portfolio.signature(alt)
                if mark not in generated:
                    generated.add(mark)
                    yield alt


def complement(s, plans, variants):
    """Try a small passive on affordable survival-only winners, without changing their gear."""
    swaps=[x for x in variants if x.get("swap") and not x.get("reservation")]
    if not swaps:
        return
    candidates=[]
    for p in plans:
        if p.get("joint_setup") or not portfolio.feasible(s,p) or p["total"]<=spent(s):
            continue
        gain=portfolio.measured(p)
        if gain and gain[0]==0 and gain[1]>0 and not ev.tradeoffs(p["pob"]["before"],p["pob"]["after"]):
            candidates.append(p)
    if not candidates:
        return
    best=min(candidates,key=lambda p:p["total"])
    strong=max(candidates,key=lambda p:portfolio.measured(p)[1])
    seen={portfolio.signature(p) for p in plans}
    for parent in (best,strong):
        for setup in swaps:
            trial=dict(parent,joint_setup=setup)
            trial.pop("pob",None)
            trial.pop("token",None)
            key=portfolio.signature(trial)
            if key not in seen:
                seen.add(key)
                yield trial
