"""Export paired high-budget outcomes without account, character or listing identifiers."""
import argparse
import csv
from pathlib import Path

from procurement_portfolio_report import load, summarize
from procurement_portfolio_live import full


def paired(root,key,variant="result"):
    base=root/"base"/key
    expanded=root/("repair" if (root/"repair"/key/"log.json").exists() else "expanded")/key
    old=root/"control"/key
    new=root/variant/key
    captures=[]
    for folder,source in ((old,base),(new,expanded)):
        info=load(folder/"portfolio.json")
        market=load(source/"pool.json")
        if full.fingerprint(market)!=info["market_hash"] or info["market_hash"]!=load(source/"log.json")["archive"]:
            raise ValueError("Changed capture")
        captures.append((info,market))
    (a,left),(b,right)=captures
    if any(a[k]!=b[k] for k in ("bd","low","high","locked","levels")):
        raise ValueError("Buyer, reference, baseline or locks changed")
    if load(old/"board.json")!=load(new/"board.json"):
        raise ValueError("Different conversion or augment prices")
    if any(right[cat].get(i)!=v for cat,offers in left.items() for i,v in offers.items()):
        raise ValueError("Control listings changed")
    previous={}
    for original,current in zip(summarize(old),summarize(new),strict=True):
        if any(original[k]!=current[k] for k in ("goal","budget_d","rate")):
            raise ValueError("Different comparison case")
        extra={k for cat,offers in right.items() for k,v in offers.items()
               if k not in left.get(cat,{}) and v["price_ex"]<=current["budget_d"]*current["rate"]}
        row=dict(current)
        for k in ("status","quote_e","dps_pct","ehp_pct","valid"):
            row["control_"+k]=original[k]
        row["additional_available"]=len(extra)
        row["increment_e"]=row["relative_dps_pct"]=row["relative_ehp_pct"]=""
        if original["status"]==current["status"]=="upgrade":
            row["increment_e"]=round(current["quote_e"]-original["quote_e"],1)
            for k in ("dps_pct","ehp_pct"):
                row["relative_"+k]=round(100*(current[k]-original[k])/(100+original[k]),3)
        row["relative_to_100d_dps_pct"]=row["relative_to_100d_ehp_pct"]=row["extra_from_100d_e"]=""
        if current["status"]=="upgrade":
            goal=current["goal"]
            if current["budget_d"]==100:
                previous[goal]=current
            elif current["budget_d"]==200 and goal in previous:
                prior=previous[goal]
                row["extra_from_100d_e"]=round(current["quote_e"]-prior["quote_e"],1)
                for k in ("dps_pct","ehp_pct"):
                    row["relative_to_100d_"+k]=round(100*(current[k]-prior[k])/(100+prior[k]),3)
        yield row


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("root",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("keys",nargs="+")
    parser.add_argument("--variant",default="result",help="Subdirectory containing the verified runs")
    args=parser.parse_args()
    rows=[row for k in args.keys for row in paired(args.root,k,args.variant)]
    with args.output.open("w",encoding="utf-8-sig",newline="") as out:
        writer=csv.DictWriter(out,fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
