"""Export aggregate results from isolated runs; never include trade or character identifiers."""
import argparse
import csv
import json
from pathlib import Path

from p2f_purchase_evidence import net
from p2f_purchase_solver import units


def load(path):
    return json.loads(path.read_bytes())


def summarize(folder):
    data = load(folder/"portfolio.json")
    base = data["bd"]
    rate = load(folder/"board.json")["rates"]["divine"]
    for case in data["cases"]:
        pick = case.get("ranked") or {}
        cost = pick.get("cost",0)
        d,e = pick.get("gain",(0,0))
        cap = units(case["budget"]*rate)
        if units(cost)>cap:
            raise ValueError("Budget overflow")
        if not pick:
            status = "unresolved"
        elif not cost:
            status = "keep"
        elif pick.get("risks") or pick.get("mechanisms") or not pick.get("costs_ok") or min(d,e)<0:
            status = "review"
        elif net(d,e,units(cost),dict(goal=case["goal"],budget=cap))<=0:
            status = "no_net_gain"
        else:
            status = "upgrade"
        step=case.get("progress") if (case.get("progress") or {}).get("slots") and status not in ("upgrade","keep") else None
        if step:
            pick=step
            d,e=pick["gain"]
            cost=pick["spent"]
            if (not 0<units(cost)<=cap or min(d,e)<0 or step["reduced"]<=0
                    or any(x>y for x,y in zip(step["after"],step["before"],strict=True))):
                raise ValueError("Invalid transition")
            status="transition"
        ok = status in ("upgrade","transition")
        setup = pick.get("setup") or {}
        yield dict(skill=base["skill"],level=data["levels"][0],target=data["levels"][1],
                   budget_d=case["budget"],goal=case["goal"],rate=rate,solved=case["solved"],
                   valid=case["valid"],frontier=case["frontier"],status=status,
                   remaining_res="/".join(map(str,step["after"])) if step else "",
                   quote_e=cost if ok else "",dps_pct=round(d,3) if ok else "",ehp_pct=round(e,3) if ok else "",
                   dps_per_e=round(base["dps"]*d/100/cost,5) if ok else "",
                   ehp_per_e=round(base["ehp"]*e/100/cost,5) if ok else "",
                   slots="/".join(pick.get("slots",[])) if ok else "",
                   disabled=setup.get("reservation",{}).get("skill","") if ok else "",
                   swap=setup.get("swap",{}).get("label","") if ok else "",
                   augments="/".join(f"{a or '通用'} {b}×{n}" for a,b,n,_ in ([None,*x] if len(x)==3 else x for x in pick.get("augments",[]))) if ok else "",
                   seconds_per_run=round(data.get("seconds",0),1),
                   risks="/".join([*pick.get("risks",[]),
                                   *(m["message"] for m in pick.get("mechanisms",[])),
                                   *([f"DPS {d:+.2f}% EHP {e:+.2f}%"] if min(d,e)<0 else [])]))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("output",type=Path)
    parser.add_argument("folders",type=Path,nargs="+")
    args=parser.parse_args()
    rows=[row for folder in args.folders for row in summarize(folder)]
    with args.output.open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
