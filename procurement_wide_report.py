"""Audit paired timings, market coverage and PoB winners without exporting listing IDs."""
import argparse
import csv
from collections import Counter
from pathlib import Path

from procurement_transition_report import audit, check_pool, load, summarize
from procurement_portfolio_live import full


def timing(root,key,a,b):
    paths=[root/tag/key for tag in (a,b)]
    one,two=[load(p/"portfolio.json") for p in paths]
    if (one["market_hash"]!=two["market_hash"] or one["bd"]!=two["bd"] or
            load(paths[0]/"board.json")!=load(paths[1]/"board.json")):
        raise ValueError("Different market, exchange rates, augment prices or buyer")
    fields=("budget","goal","ranked","progress")
    for x,y in zip(one["cases"],two["cases"],strict=True):
        if any(x.get(k)!=y.get(k) for k in fields):
            raise ValueError(f"Changed selection for {key} {x['goal']} {x['budget']}")
    return one["seconds"],two["seconds"],len(one["cases"])


def coverage(root,market):
    old=root/"live"/market
    new=root/"wide"/market
    check_pool(old,new)
    summary=[]
    for folder in (old,new):
        pool=load(folder/"pool.json")
        data=load(folder/"log.json")
        div=load(folder/"board.json")["rates"]["divine"]
        if full.fingerprint(pool)!=data["archive"]:
            raise ValueError("Archive mismatch")
        prices={k:o["price_ex"]/div for items in pool.values() for k,o in items.items()}
        summary.append((len(data["queries"]),sum(bool(q.get("failed")) for q in data["queries"]),
                        len(prices),sum(25<v<=100 for v in prices.values()),sum(100<v<=200 for v in prices.values())))
    return summary


def export(root,keys):
    output=[]
    accounts=set()
    for key in keys:
        market="l" if key=="x" else key
        for side in ("lo","hi"):
            account=load(root/(key+side+".json"))["id"]
            if account in accounts:
                raise ValueError("Repeated player")
            accounts.add(account)
        old=root/"matched"/key
        new=root/"final"/key
        keep=audit(old,new)
        for path,tag in ((old,"live"),(new,"wide")):
            if load(path/"portfolio.json")["market_hash"]!=load(root/tag/market/"log.json")["archive"]:
                raise ValueError("Incorrect market")
        print(key,coverage(root,market),"retained",keep)
        report=load(new/"portfolio.json")
        for row,first,c in zip(summarize(new),summarize(old),report["cases"],strict=True):
            parts=(c.get("ranked") or {}).get("parts",{}) if row["status"]=="upgrade" else {}
            output.append(dict(row,original_status=first["status"],original_quote_e=first["quote_e"],
                              original_dps_pct=first["dps_pct"],original_ehp_pct=first["ehp_pct"],
                              highest_item_d=round(max(parts.values(),default=0)/row["rate"],3) if parts else ""))
    print(Counter((r["budget_d"],r["status"]) for r in output))
    with (root/"wide.csv").open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=output[0])
        w.writeheader()
        w.writerows(output)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("root",type=Path)
    parser.add_argument("keys",nargs="+")
    args=parser.parse_args()
    export(args.root,args.keys)
