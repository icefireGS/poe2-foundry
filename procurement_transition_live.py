"""Add affordable repairs to a fixed buyer's capture, retaining the original offers."""
import argparse
import time
from pathlib import Path

from procurement_portfolio_live import full, read, dump, pair
import p2f_transition_path as path


def capture(source,market,out,key,*,cross=False,boots=False):
    pool=read(market/"pool.json")
    log=read(market/"log.json")
    if log["archive"]!=full.fingerprint(pool):
        raise ValueError("market changed")
    board=read(market/"board.json")
    xml,_,row,info=pair.load_pair(source/(key+"lo.xml"),source/(key+"hi.xml"),True)
    level=info["levels"][0]
    _,entries,profile=full.targets(xml)
    locked=read(source.parent/(key+"lo.json")).get("locked",[])
    before=dict(row,resTotal=[row["stats"][k+"ResistTotal"] for k in ("Fire","Cold","Lightning")])
    out.mkdir(exist_ok=True,parents=True)
    dump(out/"board.json",board)
    cap=board["rates"]["divine"]*.5
    seen=set()
    for e in entries:
        slot=e["slot"]
        if slot not in ("腰带","鞋子","左戒","右戒","头盔","手套","胸甲") or slot in locked:
            continue
        cat=full.category(e)
        if cat not in pool:
            continue
        local=full.pe.affix_pools.for_item(profile,e,slot)
        stats=local["item_stats"]
        worn=dict(e,own=full.panel.sl._parse_mods_res_and_attrs(e["mods"]))
        entry=dict(e,rarity="rare",base_type="",mods=[])
        raw=full.panel.sl._build_trade2_query(entry,"starter",None,{}, {},max_req_level=level)[0]
        rings=[full.panel.sl._parse_mods_res_and_attrs(x["mods"]) for x in entries
               if x["slot"] in ("左戒","右戒") and x["slot"] not in locked]
        cross_route=path.complement(entry,stats,worn,before,rings)
        queries=path.boot_routes(entry,stats,worn,before) if boots else (
            [cross_route] if cross else path.routes(entry,stats,worn,before))
        for route in queries:
            if not route:
                continue
            req=full.pe.planner.query(raw,route,stats,cap)
            if not route["sort"]:
                req["sort"]={"price":"asc"}
            token=full.fingerprint(req)
            if token in seen:
                continue
            seen.add(token)
            t=time.monotonic()
            wait=full.pe._trade_wait_limit.set(3600.)
            try:
                page=full.market_page(out,board,True,xml,req,local,e,level)
            finally:
                full.pe._trade_wait_limit.reset(wait)
            n=len(pool[cat])
            for o in page:
                if 0<o["price_ex"]<=cap and o.get("wearable_lvl_ok",True):
                    pool[cat].setdefault(o["listing_id"],dict(o,price_band=.5,entry_repair=True))
            added=len(pool[cat])-n
            log["queries"].append(dict(slot=slot,cap=.5,hits=len(page),added=added,
                                       query=token,seconds=time.monotonic()-t))
            print(key,slot,added,flush=True)
    log.update(archive=full.fingerprint(pool),time=time.strftime("%Y-%m-%d %H:%M:%S"))
    dump(out/"pool.json",pool)
    dump(out/"log.json",log)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    for k in ("source","market","out"):
        p.add_argument(k,type=Path)
    p.add_argument("key")
    p.add_argument("--cross",action="store_true")
    p.add_argument("--boots",action="store_true")
    a=p.parse_args()
    capture(a.source,a.market,a.out,a.key,cross=a.cross,boots=a.boots)
