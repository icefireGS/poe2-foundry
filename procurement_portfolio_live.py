"""Isolated Trade2 capture and native PoB replay. Never writes active orders."""
import argparse
import time
from pathlib import Path
from procurement_tier_benchmark import full, pair, request, read, dump

CAPS = (.5, 5, 25, 100, 200)


def capture(source, folder, key, *, locked=()):
    folder.mkdir(parents=True, exist_ok=True)
    if not (folder/"board.json").exists():
        state = full.panel.read()
        dump(folder/"board.json", dict(rates=state["currency"], league=state["league"], runes=state["rates"]))
    board = read(folder/"board.json")
    div = board["rates"]["divine"]
    xml, target, base, info = pair.load_pair(source/(key+"lo.xml"),source/(key+"hi.xml"),True)
    level = info["levels"][0]
    _, entries, profile = full.targets(xml)
    _, refs, target_profile = full.targets(target)
    targets = {e["slot"]:e for e in refs}
    pool, log = {}, []
    for e in entries:
        slot = e["slot"]
        if slot in locked or slot not in full.panel.SLOTS or slot == "副手":
            continue
        cat = full.category(e)
        if not cat or cat in pool:
            continue
        local = full.pe.affix_pools.for_item(profile,e,slot)
        ref = targets.get(slot)
        weights = full.pe.affix_pools.for_item(target_profile,ref,slot) if ref and full.category(ref)==cat else local
        orders = []
        if slot not in ("主手武器","项链"):
            raw = full.panel.sl._build_trade2_query(dict(e,mods=[],base_type=""),"starter",None,{}, {},max_req_level=level)[0]
            raw["query"]["filters"]["trade_filters"]["filters"]["price"]={"max":.5*div}
            cover = list(full.pe.planner.coverage_queries(raw,local["item_stats"]))
            orders.append((0,.5,cover[0] if cover else raw))
        bands = (0,*CAPS) if slot in ("主手武器","项链") else (.5,5)
        for lo,hi in zip(bands,bands[1:]):
            orders.append((lo,hi,request(e,weights,info["low"]["skill"],level,lo,hi,div)))
        offers = pool[cat] = {}
        for lo,hi,req in orders:
            start=time.monotonic()
            token=full.pe._trade_wait_limit.set(3600.0)
            try:
                page=full.market_page(folder,board,True,xml,req,local,e,level)
            except RuntimeError as exc:
                if not str(exc).startswith("Trade2 unavailable"):
                    raise
                log.append(dict(slot=slot,cap=hi,failed=True,query=full.fingerprint(req)))
                print(key,slot,hi,"unavailable",flush=True)
                if len(log)>=2 and log[-2].get("failed"):
                    raise
                continue
            finally:
                full.pe._trade_wait_limit.reset(token)
            legal=[v for v in page if lo*div < v["price_ex"] <= hi*div and v.get("wearable_lvl_ok",True)]
            for v in legal:
                offers[v["listing_id"]]=dict(v,price_band=hi) if slot in ("主手武器","项链") else v
            log.append(dict(slot=slot,cap=hi,hits=len(page),legal=len(legal),seconds=time.monotonic()-start,
                            query=full.fingerprint(req)))
            print(key,slot,hi,len(legal),flush=True)
    dump(folder/"pool.json",pool)
    dump(folder/"log.json",dict(queries=log,archive=full.fingerprint(pool),time=time.strftime("%Y-%m-%d %H:%M:%S")))


def supplement(source, folder, key):
    """Reproduce production repair routes against this buyer's measured baseline."""
    import p2f_joint_search as joint
    import p2f_staged_purchase as staged
    report=read(folder/"portfolio.json")
    board=read(folder/"board.json")
    xml=(source/(key+"lo.xml")).read_text("utf8")
    _,entries,profile=full.targets(xml)
    out=folder/"feedback"
    out.mkdir(exist_ok=True)
    dump(out/"board.json",board)
    offers=read(folder/"pool.json")
    log=read(folder/"log.json")
    if full.fingerprint(offers)!=log["archive"]:
        raise ValueError("Original capture changed")
    level=report["levels"][0]
    baseline=report["bd"]
    gaps=dict(zip(("fire","cold","light"),[baseline["gaps"].get(x+"Resist",0) for x in ("Fire","Cold","Lightning")]))
    gaps["spirit"]=max(0,-baseline["spirit"])
    if any("魔力" in risk for c in report["cases"] for x in c.get("candidates",[]) for risk in x["risks"]):
        gaps["mana_regen"]=1
    cap=board["rates"]["divine"]*.35
    added=[]
    for e in entries:
        slot=e["slot"]
        severe=sum(gaps[x] for x in ("fire","cold","light"))>=90
        if slot not in ("胸甲","项链","鞋子","手套","左戒") and not (severe and slot in ("头盔","腰带")):
            continue
        local=full.pe.affix_pools.for_item(profile,e,slot)
        stats=local["item_stats"]
        raw=full.panel.sl._build_trade2_query(dict(e,mods=[],base_type=""),"starter",None,{}, {},max_req_level=level)[0]
        routes=[route for _,_,route in joint.resource_routes(stats,e,e,gaps)]
        if not routes and (not severe or slot in ("胸甲","项链")):
            stat="boots_ms" if slot=="鞋子" else "life"
            sid=next((sid for sid,r in stats.items() if sid.startswith("explicit.") and r.get("key")==stat),None)
            if sid:
                mins={sid:25 if slot=="鞋子" else 70}
                for axis in ("cold","light","fire"):
                    if gaps[axis]:
                        res=next((k for k,r in stats.items() if k.startswith("explicit.") and r.get("text","").startswith(joint.LABELS[axis]+"抗性")),None)
                        if res:
                            mins[res]=min(35,max(20,gaps[axis]))
                            break
                routes.append(dict(ids=tuple(mins),minimums=mins,sort="",name="低价覆盖",loose=False))
        for route in filter(None,routes):
            req=full.pe.planner.query(raw,route,stats,cap)
            req["sort"]={"price":"asc"}
            start=time.monotonic()
            token=full.pe._trade_wait_limit.set(3600.0)
            try:
                page=full.market_page(out,board,True,xml,req,local,e,level)
            finally:
                full.pe._trade_wait_limit.reset(token)
            cat=full.category(e)
            legal=[o for o in page if 0<o["price_ex"]<=cap and o.get("wearable_lvl_ok",True)]
            for o in legal:
                offers.setdefault(cat,{}).setdefault(o["listing_id"],dict(o,continuity_probe=True))
            added.append(dict(slot=slot,cap=.35,hits=len(page),legal=len(legal),seconds=time.monotonic()-start,
                              query=full.fingerprint(req)))
            print(key,slot,len(legal),flush=True)
    dump(out/"pool.json",offers)
    dump(out/"log.json",dict(queries=log["queries"]+added,archive=full.fingerprint(offers),
                             time=time.strftime("%Y-%m-%d %H:%M:%S")))


def run(source, folder, key):
    archive=folder/"pool.json"
    if full.fingerprint(read(archive))!=read(folder/"log.json")["archive"]:
        raise ValueError("Market archive changed")
    start=time.monotonic()
    report=pair.evaluate(source/(key+"lo.xml"),source/(key+"hi.xml"),folder,False,
                         supplemental=True,joint=True,archive=archive,tiered=True,budgets=CAPS,portfolio=True)
    report["seconds"]=time.monotonic()-start
    dump(folder/"portfolio.json",report)
    print(key,report["seconds"],[c["status"] for c in report["cases"]],flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("source",type=Path)
    parser.add_argument("dest",type=Path)
    parser.add_argument("mode",choices=("capture","run","supplement","retry"))
    parser.add_argument("keys",nargs="+")
    args=parser.parse_args()
    for key in args.keys:
        path = args.dest/key
        if args.mode=="retry":
            path=path/"feedback"
        {"capture":capture, "supplement":supplement, "retry":run, "run":run}[args.mode](args.source,path,key)
