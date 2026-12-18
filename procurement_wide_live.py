"""Append real upper-tier pages without replacing previously captured listings."""
import argparse
import time
from pathlib import Path
import p2f_premium as premium
from p2f_joint_search import premium_query, dense_routes
from procurement_portfolio_live import full, read, dump


def capture(root,key):
    source=root/"live"/key
    out=root/"wide"/key
    out.mkdir(exist_ok=True,parents=True)
    board=read(source/"board.json")
    dump(out/"board.json",board)
    pool=read(source/"pool.json")
    log=read(source/"log.json")
    if log["archive"]!=full.fingerprint(pool):
        raise ValueError("Changed source pool")
    xml=(root/"verified"/(key+"lo.xml")).read_text("utf8")
    meta=read(root/(key+"lo.json"))
    level=meta["overview"]["level"]
    _,entries,profile=full.targets(xml)
    before=root/"matched"/key/"portfolio.json"
    gaps={}
    if before.exists():
        panel=read(before)["bd"]
        gaps={k:panel["gaps"].get(label,0) for k,label in zip(("str","dex","int","fire","cold","light"),
              ("Str","Dex","Int","FireResist","ColdResist","LightningResist"))}
        gaps["spirit"]=max(0,-(panel.get("spirit") or 0))
    # Resume only the same role, source pool, exchange rates and deficit inputs.
    checkpoint=out/"partial.json"
    identity=full.fingerprint([log["archive"],board,xml,meta["locked"],gaps])
    if checkpoint.exists():
        previous=read(checkpoint)
        if previous["identity"]==identity:
            pool,log=previous["pool"],previous["log"]
    done={q["requested"] for q in log["queries"] if q.get("requested") and not q.get("failed")}
    seen=set()
    for entry in entries:
        slot=entry["slot"]
        cat=full.category(entry)
        if not cat or cat in seen or cat not in pool or slot in meta["locked"] or slot in ("主手武器","副手"):
            continue
        local=full.pe.affix_pools.for_item(profile,entry,slot)
        e=dict(entry,rarity="rare",base_type="",mods=[])
        raw=full.panel.sl._build_trade2_query(e,"starter",None,{}, {},max_req_level=level)[0]
        query=premium.upgrade_query(raw,entry,local,premium.caster_setup(entries))
        if not query:
            continue
        seen.add(cat)
        orders=[(lo,hi,premium_query(query,lo,hi)) for lo,hi in ((25,100),(100,200))]
        # Retain affordable complementary items. A costly main upgrade can leave
        # little money or suffix space for fixing the old character's deficits.
        if slot in ("腰带","手套","头盔","左戒","右戒","鞋子"):
            stats=local["item_stats"]
            route=next(dense_routes(stats,e,gaps),None)
            if route:
                req=full.pe.planner.query(raw,route,stats,.5*board["rates"]["divine"])
                req["sort"]={"price":"asc"}
                orders.append((0,.5,req))
        for lo,hi,req in orders:
            requested=full.fingerprint([slot,lo,hi,req])
            if requested in done:
                continue
            start=time.monotonic()
            token=full.pe._trade_wait_limit.set(3600.)
            try:
                for attempt in range(2):
                    try:
                        page=full.market_page(out,board,True,xml,req,local,entry,level)
                        break
                    except RuntimeError as exc:
                        if not str(exc).startswith("Trade2 unavailable"):
                            raise
                        log["queries"].append(dict(slot=slot,cap=hi,failed=True,query=full.fingerprint(req)))
                        if full.pe.market_cooldown(full.panel.sl._load_vault_config()["poe_cn"]["base_url"]):
                            raise RuntimeError("Trade2 cooldown; resume using the same capture directory") from exc
                        if attempt:
                            page=None
                            break
                        req["sort"]={"price":"asc"}
                        req["query"]["stats"][-1]["filters"]=req["query"]["stats"][-1]["filters"][:1]
                        time.sleep(2)
            finally:
                full.pe._trade_wait_limit.reset(token)
            if page is None:
                continue
            n=len(pool[cat])
            for o in page:
                if lo*board["rates"]["divine"]<o["price_ex"]<=hi*board["rates"]["divine"] and o.get("wearable_lvl_ok",True):
                    pool[cat].setdefault(o["listing_id"],dict(o,premium=hi>=100,price_band=hi))
            delta=len(pool[cat])-n
            log["queries"].append(dict(slot=slot,cap=hi,added=delta,hits=len(page),
                                       seconds=time.monotonic()-start,query=full.fingerprint(req),requested=requested))
            dump(checkpoint,dict(identity=identity,pool=pool,log=log))
            print(key,slot,hi,len(page),delta,flush=True)
    log.update(archive=full.fingerprint(pool),time=time.strftime("%Y-%m-%d %H:%M:%S"))
    dump(out/"pool.json",pool)
    dump(out/"log.json",log)
    checkpoint.unlink(missing_ok=True)


def share(root,target,source,donors):
    """Reuse compatible captures in an offline benchmark only, never in a live order."""
    info=read(root/(target+"lo.json"))
    original=root/"live"/source
    board=read(original/"board.json")
    items=read(original/"pool.json")
    log=read(original/"log.json")
    if log["archive"]!=full.fingerprint(items):
        raise ValueError("Invalid source")
    _,entries,_=full.targets((root/"verified"/(target+"lo.xml")).read_text("utf8"))
    allowed={full.category(e) for e in entries if e["slot"] in full.panel.SLOTS
             and e["slot"] not in info["locked"] and e["slot"] not in ("副手","主手武器")}
    if not set(items)<=allowed:
        raise ValueError("Different slot eligibility")
    for name in [source,*donors]:
        meta=read(root/(name+"lo.json"))
        if any(meta["overview"][k]!=info["overview"][k] for k in ("league","level")):
            raise ValueError("Different level or league")
    def save(folder,shared):
        out=root/folder/target
        out.mkdir(exist_ok=True,parents=True)
        dump(out/"board.json",board)
        dump(out/"pool.json",items)
        dump(out/"log.json",dict(log,archive=full.fingerprint(items),shared=shared))
    if source!=target:
        save("live",[source])
    for name in donors:
        path=root/"wide"/name
        other=read(path/"pool.json")
        if board!=read(path/"board.json") or full.fingerprint(other)!=read(path/"log.json")["archive"]:
            raise ValueError("Invalid donor pool or different exchange rates")
        for cat,offers in other.items():
            if cat not in allowed:
                continue
            for listing,o in offers.items():
                if (o.get("premium") or o.get("price_band")==.5) and o.get("wearable_lvl_ok",True):
                    items.setdefault(cat,{}).setdefault(listing,o)
    save("wide",[source,*donors])


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("root",type=Path)
    parser.add_argument("keys",nargs="+")
    args=parser.parse_args()
    for k in args.keys:
        capture(args.root,k)
