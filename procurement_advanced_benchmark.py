"""Late-game CN buyers, independent same-skill references and PoB-verified trials."""
import hashlib
import time
from pathlib import Path
import p2f_wegame_ladder as ladder
import p2f_worn_pob as worn
import p2f_pob_calc as pc
from procurement_high_budget import read, dump, pair, full

SKILLS = {"Amazon":{"explosive_spear":"Explosive Spear","ice_shot":"Ice Shot"},
          "Witchhunter":{"explosive_grenade":"Explosive Grenade"},
          "Chronomancer":{"ice_nova":"Ice Nova"}, "Shaman":{"bear_maul":"Maul"}}


@pc.warm_search
def sample(d):
    dest = d/"buyers"
    dest.mkdir(exist_ok=True, parents=True)
    for level in (93,87,90):
        for asc,skills in SKILLS.items():
            page = d/(asc+("" if level==93 else str(level))+".json")
            entries = read(page) if page.exists() else ladder.find(
                ladder.LEAGUE,worn.classes()[asc][1],asc,85,level,limit=9)
            for skill,en in skills.items():
                stem = str(level)+skill
                if (dest/(stem+".json")).exists():
                    continue
                for e in entries:
                    if skill not in e["skills"][:2]:
                        continue
                    time.sleep(.8)
                    try:
                        data=ladder.wg.fetch_and_parse_wegame_character(e["url"],save_as_mine=False)
                        ov=data["overview"]
                        ac=ov["account"].strip().casefold()
                        if not ac or not 85<=ov["level"]<=95 or ov["league"]!=ladder.LEAGUE_NAME:
                            continue
                        xml,row,unknown=worn.calibrated(data,en)
                        info=dict(id=hashlib.sha256(ac.encode()).hexdigest(),
                                  overview={k:ov[k] for k in ("level","class","league")},
                                  stats={"精魂":data["stats"]["精魂"]}, equipped_items=data["equipped_items"],
                                  panel=pair.metrics(row), unknown=unknown)
                        print(stem,ov["level"],round(row["dps_after"]),round(row["ehp_after"]),
                              info["stats"]["精魂"],row["stats"].get("Spirit"),flush=True)
                        (dest/(stem+".xml")).write_text(xml,"utf8")
                        dump(dest/(stem+".json"),info)
                        break
                    except (ValueError,KeyError,RuntimeError,OSError,TypeError) as exc:
                        print(stem,type(exc).__name__,flush=True)


# File prefixes are ladder search caps. Use actual levels and account hashes for validation.
PAIRS = {"93ice_shot":"b", "87ice_nova":"n", "87ice_shot":"t",
         "90explosive_grenade":"g", "93ice_nova":"i", "87explosive_spear":"e"}
BUDGETS = (5, 25, 100, 150, 200)


@pc.warm_search
def replay(root):
    from procurement_cn_benchmark import check_pair
    from procurement_live_cohort import verify
    seen = set()
    for stem,key in PAIRS.items():
        source = root/"high"/key
        buyer = root/"advanced"/"buyers"/(stem+".xml")
        reference = root/"verified"/(key+"hi.xml")
        profiles = [read(buyer.with_suffix(".json")), read(root/(key+"hi.json"))]
        folder = root/"advanced"/key
        folder.mkdir(exist_ok=True)
        board = read(source/"board.json")
        dump(folder/"board.json",board)
        locked = sorted({x["slot"] for x in profiles[0]["equipped_items"] if x["rarity"]=="Unique"})
        if profiles[0]["overview"]["level"] >= profiles[1]["overview"]["level"]:
            raise ValueError("reference level")
        result = pair.evaluate(buyer, reference, folder, False, joint=True, replacement=True,
                               supplemental=True, archive=source/"merged.json", tiered=True,
                               budgets=BUDGETS, protected_slots=locked)
        check_pair(result,profiles,seen,buyer_levels=(85,95))
        result["protected"] = locked
        verify(result,board["rates"]["divine"],budgets=BUDGETS)
        dump(folder/"result.json",result)
        print(key,result["levels"],[c["spent"] for c in result["cases"][1::3]],flush=True)


@pc.warm_search
def audit_uniques(root):
    """Independent controls only. Keep conditional effects out of confirmed gains."""
    from procurement_high_budget import compatible, uniques
    from p2f_native_unique import native
    quotes = read(root/"high"/"unique.json")
    audit = []
    for stem,key in PAIRS.items():
        source = root/"advanced"/"buyers"/(stem+".xml")
        profile = read(source.with_suffix(".json"))
        level = profile["overview"]["level"]
        xml = source.read_text("utf8")
        locked = {o["slot"] for o in profile["equipped_items"] if o["rarity"]=="Unique"}
        div = read(root/"high"/key/"board.json")["rates"]["divine"]
        for target in uniques(root/"verified",key):
            slot,name = target["slot"],target["name"]
            offers = [o for o in quotes.get(name,[]) if o.get("live_item_name")==name
                      and o.get("live_base_type")==target["base_type"]]
            audit.append(dict(key=key,name=name,slot=slot,matched=len(offers),
                              lowest_d=min((o["price_ex"]/div for o in offers),default=None),trials=[]))
            if slot in locked or not any(native(o,slot) for o in offers):
                continue
            base = pair.batch(xml,{"base":xml,"remove":full.remove_slots(xml,[slot])})
            trials = {}
            for i,o in enumerate(offers):
                if not native(o,slot) or not compatible(o,base["remove"]["stats"],level):
                    continue
                item = dict(o,name=name)
                bundle = dict(slot=slot,options={"new":item})
                state = dict(level=level,scope=[slot],bundles=[bundle])
                trials[str(i)] = full.fitted(xml,state,dict(ids=["new"],runes=[]))
            for k,row in pair.batch(xml,trials).items():
                cost = offers[int(k)]["price_ex"]/div
                gains = pair.safe_gain(base["base"],row)
                audit[-1]["trials"].append(dict(cost=cost,gains=gains,
                    affordable=[b for b in BUDGETS if cost<=b],
                    gaps=pair.failed_requirements(pair.metrics(row))))
    dump(root/"advanced"/"unique_audit.json",audit)


def export(root, dest):
    """Keep free BD changes separate from incremental verified purchase gains."""
    import csv
    from procurement_live_cohort import verify
    records = []
    for key in PAIRS.values():
        folder = root/"advanced"/key
        result = read(folder/"result.json")
        verify(result,read(folder/"board.json")["rates"]["divine"],budgets=BUDGETS)
        low,bd = result["low"],result["bd"]
        for c in result["cases"]:
            spent = c["spent"]
            ok = c["status"] == "upgrade"
            risks = [risk for candidate in c.get("candidates", [])
                     if min(candidate["gain"])>=0 and max(candidate["gain"])>0
                     for risk in candidate["risks"]]
            records.append({
                "组":key,"主技能":low["skill"],"买家等级":result["levels"][0],"目标等级":result["levels"][1],
                "预算D":c["budget"],"方向":{"offense":"输出","balanced":"均衡","defense":"生存"}[c["goal"]],
                "原DPS":low["dps"],"原EHP":low["ehp"],"构筑调整后DPS":bd["dps"],"构筑调整后EHP":bd["ehp"],
                "采购结果":{"keep":"保留","unresolved":"未解决","upgrade":"通过"}[c["status"]],
                "候选套数":c["solved"],"模拟花费E":spent,
                "采购后DPS":c["after"]["dps"] if ok else "",
                "采购后EHP":c["after"]["ehp"] if ok else "",
                "采购增量DPS/E":round((c["after"]["dps"]-bd["dps"])/spent,4) if ok else "",
                "采购增量EHP/E":round((c["after"]["ehp"]-bd["ehp"])/spent,4) if ok else "",
                "双指标不降候选风险示例":next(iter(risks),""),
                "未解决缺口":str(c.get("reason","")) if c["status"]=="unresolved" else "",
                "档案说明":"冻结挂单回放，锁定现穿暗金，未实际成交",
            })
    with dest.open("w",encoding="utf-8-sig",newline="") as fp:
        writer=csv.DictWriter(fp,fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--sample", action="store_true", help="collect new WeGame samples")
    parser.add_argument("--unique-audit",action="store_true")
    parser.add_argument("--export",type=Path,help="export verified cached results to CSV")
    args=parser.parse_args()
    if args.export:
        export(args.root,args.export)
    elif args.sample:
        sample(args.root/"advanced")
    elif args.unique_audit:
        audit_uniques(args.root)
    else:
        replay(args.root)
        audit_uniques(args.root)
