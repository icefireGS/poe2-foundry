"""Audit expansion against previously successful purchases. Export no listing or account IDs."""
import argparse
import csv
from pathlib import Path
from procurement_portfolio_report import load, summarize
from procurement_portfolio_live import full


def audit(previous, current):
    old,new=[load(folder/"portfolio.json") for folder in (previous,current)]
    if any(old[k]!=new[k] for k in ("bd","levels","locked")):
        raise ValueError("Incomparable buyer or locks")
    if load(previous/"board.json")!=load(current/"board.json"):
        raise ValueError("Exchange rates or augment quotes changed")
    counts=0
    for a,b,prior,row in zip(old["cases"],new["cases"],summarize(previous),summarize(current),strict=True):
        if (a["goal"],a["budget"])!=(b["goal"],b["budget"]):
            raise ValueError("Different goal or budget")
        if prior["status"]!="upgrade":
            continue
        win=a["ranked"]
        matches=[x for x in b.get("candidates",[]) if x["token"]==win["token"]]
        if not any(all(x[k]==win[k] for k in ("cost","gain","slots","setup","costs_ok","risks","mechanisms"))
                   for x in matches):
            raise ValueError(f"Previous purchase no longer verified for {row['skill']} {a['budget']} {a['goal']}")
        if row["status"]!="upgrade":
            raise ValueError("Upgrade lost after expansion")
        counts+=1
    return counts


def check_pool(old,new):
    a,b=[load(p/"pool.json") for p in (old,new)]
    for p,pool in ((old,a),(new,b)):
        if full.fingerprint(pool)!=load(p/"log.json")["archive"]:
            raise ValueError("Corrupt archive")
    if any(b.get(cat,{}).get(key)!=o for cat,items in a.items() for key,o in items.items()):
        raise ValueError("Pool is not a strict superset")


def export(output,folders):
    rows=[row for folder in folders for row in summarize(folder)]
    with output.open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("root",type=Path)
    parser.add_argument("keys",nargs="+")
    args=parser.parse_args()
    d=args.root
    for k in args.keys:
        check_pool(d/"live"/k,d/"extra_live"/k)
        print(k,audit(d/"baseline"/k,d/"result"/k))
    export(d/"stage.csv",[d/"result"/k for k in args.keys])
