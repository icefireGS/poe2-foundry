"""Extend a verified Trade2 capture with isolated premium price bands."""
import argparse
import time
from pathlib import Path

import p2f_joint_search as joint
from procurement_portfolio_live import read, dump, full, pair, request


def extend(source, baseline, folder, key, *, repair=False, continuity=False):
    xml,target,_,info=pair.load_pair(source/(key+"lo.xml"),source/(key+"hi.xml"),True)
    level=info["levels"][0]
    board=read(baseline/"board.json")
    pool=read(baseline/"pool.json")
    log=read(baseline/"log.json")
    if full.fingerprint(pool)!=log["archive"]:
        raise ValueError("Original capture changed")
    div=board["rates"]["divine"]
    folder.mkdir(exist_ok=True,parents=True)
    dump(folder/"board.json",board)
    locked=read(source.parent/(key+"lo.json")).get("locked",[])
    _,entries,profile=full.targets(xml)
    seen=set()
    orders=[]
    for e in entries:
        slot=e["slot"]
        cat=full.category(e)
        if slot in locked or cat in seen or not cat or slot not in (*joint.SLOTS,"主手武器"):
            continue
        seen.add(cat)
        local=full.pe.affix_pools.for_item(profile,e,slot)
        if continuity:
            raw=full.panel.sl._build_trade2_query(dict(e,mods=[],base_type=""),"starter",None,{}, {},max_req_level=level)[0]
            stats=local["item_stats"]
            route=joint.premium_continuity(e,stats,e)
            if route:
                for index,(lo,hi) in enumerate(((0,5),(5,100),(100,200))):
                    req=full.pe.planner.query(raw,route,stats,hi*div)
                    req["sort"]={"price":"asc"}
                    if lo:
                        req=joint.premium_query(req,lo,hi)
                    orders.append(((index,False),e,local,lo,hi,req))
            continue
        if repair:
            gaps={name:info["low"]["gaps"].get(label,0) for name,label in zip(
                  ("str","dex","int","fire","cold","light"),("Str","Dex","Int","FireResist","ColdResist","LightningResist"))}
            raw=full.panel.sl._build_trade2_query(dict(e,mods=[],base_type=""),"starter",None,{}, {},max_req_level=level)[0]
            stats=local["item_stats"]
            for index,route in enumerate(joint.dense_routes(stats,e,gaps)):
                req=full.pe.planner.query(raw,route,stats,5*div)
                req["sort"]={"price":"asc"}
                orders.append(((index,False),e,local,0,5,req))
            continue
        template=request(e,local,info["low"]["skill"],level,25,100,div)
        for index,(lo,hi) in enumerate(((100,150),(50,100),(150,200),(20,50),(5,20))):
            if sum(lo*div < x["price_ex"] <= hi*div for x in pool.get(cat,{}).values())>=3:
                continue
            orders.append(((index,slot not in ("主手武器","项链","手套","左戒","右戒","胸甲")),e,local,lo,hi,
                           joint.premium_query(template,lo,hi)))
    for _,e,local,lo,hi,req in sorted(orders,key=lambda x:x[0])[:15]:
        start=time.monotonic()
        token=full.pe._trade_wait_limit.set(180.0)
        try:
            page=full.market_page(folder,board,True,xml,req,local,e,level)
        finally:
            full.pe._trade_wait_limit.reset(token)
        offers=pool.setdefault(full.category(e),{})
        count=len(offers)
        for x in page:
            if lo*div<x["price_ex"]<=hi*div and x.get("wearable_lvl_ok",True):
                offers.setdefault(x["listing_id"],dict(x,price_band=hi,premium=not repair and lo>0,continuity_probe=repair or continuity))
        log["queries"].append(dict(slot=e["slot"],low=lo,cap=hi,hits=len(page),added=len(offers)-count,
                                   seconds=time.monotonic()-start,query=full.fingerprint(req)))
        print(key,e["slot"],lo,hi,len(offers)-count,flush=True)
    dump(folder/"pool.json",pool)
    log.update(archive=full.fingerprint(pool),time=time.strftime("%Y-%m-%d %H:%M:%S"))
    dump(folder/"log.json",log)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("root",type=Path)
    parser.add_argument("keys",nargs="+")
    parser.add_argument("--repair",action="store_true")
    parser.add_argument("--continuity",action="store_true")
    args=parser.parse_args()
    for k in args.keys:
        src,dest=("expanded","repair") if args.repair or args.continuity else ("base","expanded")
        extend(args.root/"verified",args.root/src/k,args.root/dest/k,k,repair=args.repair,continuity=args.continuity)
