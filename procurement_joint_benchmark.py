"""Replay frozen CN Trade2 pools through joint low-level controls and native PoB."""
import argparse
import time
from pathlib import Path
import p2f_augments as aug
from procurement_portfolio_live import pair, full, read, dump, CAPS


def run(source, market, dest, key, caps=CAPS, prices=None, prior=None):
    start=time.monotonic()
    dest.mkdir(parents=True,exist_ok=True)
    pool=market/"pool.json"
    archive=full.fingerprint(read(pool))
    if archive!=read(market/"log.json")["archive"]:
        raise ValueError("Market snapshot changed")
    board=read(market/"board.json")
    board["augment_market"]=read(prices)["augment_market"] if prices else aug.market()
    dump(dest/"board.json",board)
    meta=source.parent/(key+"lo.json")
    locked=read(meta).get("locked",[]) if meta.exists() else []
    result=pair.evaluate(source/(key+"lo.xml"),source/(key+"hi.xml"),dest,False,
                         supplemental=True,joint=True,archive=pool,tiered=True,budgets=caps,
                         protected_slots=locked,portfolio=True,combined=True,
                         prior_recipes=read(prior).get("recipes") if prior else None)
    result.update(seconds=time.monotonic()-start,locked=locked,market_hash=archive)
    dump(dest/"portfolio.json",result)
    print(key,result["seconds"],result["joint_controls"],[r["status"] for r in result["cases"]])


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    for arg in ("source","market","dest"):
        parser.add_argument(arg,type=Path)
    parser.add_argument("key")
    parser.add_argument("--caps",type=float,nargs="+",default=CAPS)
    parser.add_argument("--prices", type=Path, help="Reuse a prior run board.json for augment prices")
    parser.add_argument("--prior",type=Path)
    a=parser.parse_args()
    run(a.source,a.market,a.dest,a.key,a.caps,a.prices,a.prior)
