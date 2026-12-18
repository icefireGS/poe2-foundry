"""Matched CN price bands for entry-level buyers. Reuse the original cheap controls."""
import argparse
import json
import time
from pathlib import Path

from procurement_live_cohort import dump, full, pair, verify, export, ratio

CAPS = (.5, 1, 5, 10, 25)


def read(path):
    return json.loads(path.read_bytes())


def request(entry, local, skill, level, lo, hi, div):
    cat = full.category(entry)
    if not cat:
        raise ValueError("Unknown market category")
    price = dict(min=round(lo*div+.01, 2), max=round(hi*div, 2))
    if lo >= 1:
        price = dict(option="divine", min=lo+.01, max=hi)
    filters = dict(type_filters=dict(filters=dict(category=dict(option=cat), rarity=dict(option="rare"))),
                   req_filters=dict(filters=dict(lvl=dict(max=level))),
                   trade_filters=dict(filters=dict(collapse=dict(option="true"), price=price)))
    query = dict(status=dict(option="any"), filters=filters)
    sort = {"price": "asc"}
    if cat.startswith("weapon.") and cat not in ("weapon.staff", "weapon.wand"):
        sort = {"pdps" if skill == "Maul" else "dps": "desc"}
    else:
        # Frozen cohort stratification. Other skills use the existing profile planner.
        axis = {
            "Ice Nova": "plus_spell_lv",
            "Maul": "plus_melee_lv",
            "Ice Shot": "plus_proj_lv",
            "Explosive Spear": "plus_proj_lv",
            "Explosive Grenade": "plus_proj_lv",
        }.get(skill)
        stats = local["item_stats"]
        sid = next((k for k,v in stats.items() if axis and v.get("key")==axis and k.startswith("explicit.")), None)
        if sid:
            query["stats"] = [dict(type="and", filters=[dict(id=sid, value=dict(min=1 if hi<=1 else 2))])]
            sort = {"stat."+sid:"desc"}
        else:
            return full.pe.priorities.direct(dict(query=query, sort=sort), entry["slot"], local, {}, (), {})
    return dict(query=query, sort=sort)


def capture(source, previous, root, key):
    out = root/key
    out.mkdir(parents=True, exist_ok=True)
    board = read(previous/key/"board.json")
    div = board["rates"]["divine"]
    base = read(previous/key/"fast.json")
    xml = (source/(key+"lo.xml")).read_text("utf8")
    _, entries, profile = full.targets(xml)
    if not {"主手武器", "项链"}.issubset(
        e["slot"] for e in entries
    ):
        raise ValueError("Requires a rare main hand and amulet")
    level = base["levels"][0]
    pool = read(previous/key/"pool.json")
    if full.fingerprint(pool) != base["archive"]:
        raise ValueError("modified control")
    dump(out/"board.json", board)
    log = []
    for e in entries:
        slot = e["slot"]
        if slot not in ("主手武器","项链"):
            continue
        cat = full.category(e)
        local = full.pe.affix_pools.for_item(profile, e, slot)
        for lo,hi in zip((0,*CAPS),CAPS):
            req = request(e,local,base["low"]["skill"],level,lo,hi,div)
            start = time.monotonic()
            token = full.pe._trade_wait_limit.set(3600.0)
            try:
                page = full.market_page(out,board,True,xml,req,local,e,level)
            finally:
                full.pe._trade_wait_limit.reset(token)
            legal = [v for v in page if lo*div < v["price_ex"] <= hi*div and v.get("wearable_lvl_ok",True)]
            for v in legal:
                pool.setdefault(cat,{})[v["listing_id"]] = dict(v, price_band=hi)
            log.append(dict(slot=slot, cap=hi, hits=len(page), legal=len(legal), request=req,
                            seconds=round(time.monotonic()-start,2)))
            print(key,slot,hi,len(page),len(legal),flush=True)
    dump(out/"log.json",dict(queries=log, archive=full.fingerprint(pool),control=base["archive"]))
    dump(out/"pool.json",pool)


def run(source, previous, root, key):
    from p2f_pob_calc import _load_base_cn_to_en
    out = root/key
    market = read(out/"pool.json")
    log = read(out/"log.json")
    if full.fingerprint(market) != log["archive"]:
        raise ValueError("changed archive")
    # Keep already verified cheap routes in scope at all caps.
    supplement = previous/key/"feedback"/"pool.json"
    if supplement.exists():
        extras = read(supplement)
        if full.fingerprint(extras) != read(supplement.with_name("capture.json"))["archive"]:
            raise ValueError("changed supplement")
        for cat, offers in extras.items():
            for ident, item in offers.items():
                market[cat].setdefault(ident, item)
    bases = _load_base_cn_to_en()
    for cat, offers in market.items():
        if cat.startswith("weapon."):
            market[cat] = {k:v for k,v in offers.items() if bases.get(v.get("live_base_type"))}
    dump(out/"merged.json",market)
    start = time.monotonic()
    result = pair.evaluate(source/(key+"lo.xml"),source/(key+"hi.xml"),out,False,joint=True,
                           replacement=True,supplemental=True,archive=out/"merged.json",tiered=True)
    result["seconds"] = round(time.monotonic()-start,2)
    dump(out/"result.json",result)
    print(key,result["seconds"],len(result["band_trials"]),sum(c["status"]=="upgrade" for c in result["cases"]),flush=True)
    verify(result,read(out/"board.json")["rates"]["divine"])


def control_path(previous, key):
    folder = previous/key
    return folder/"feedback" if (folder/"feedback"/"low.json").exists() else folder


def missed_control(result, folder):
    original = read(folder/("low.json" if folder.name=="feedback" else "fast.json"))
    missed = {(c["budget"], c["goal"]) for c in result["cases"] if c["status"]!="upgrade"}
    return any((c["budget"],c["goal"]) in missed and c["status"]=="upgrade" for c in original["cases"])


def repeat_control(source, previous, root, key):
    """A larger pool can displace an affordable plan from the limited shortlist."""
    out = root/key
    folder = control_path(previous,key)
    if missed_control(read(out/"result.json"), folder):
        r = pair.evaluate(source/(key+"lo.xml"),source/(key+"hi.xml"),out,False,joint=True,
                          replacement=True,supplemental=True,archive=folder/"pool.json")
        verify(r,read(out/"board.json")["rates"]["divine"])
        dump(out/"control.json",r)


def backup_cases(result, folder, previous, key, merged, div):
    original = control_path(previous,key)
    if not missed_control(result,original):
        return {}
    reference = read(folder/"control.json")
    pool = read(original/"pool.json")
    if (reference["archive"]!=full.fingerprint(pool)
            or read(original/"board.json")!=read(folder/"board.json")
            or any(reference[k]!=result[k] for k in ("class","levels","low","high","bd"))
            or any(any(merged[cat][ident].get(f)!=o.get(f) for f in ("price_ex","mods","live_base_type","live_reqs"))
                   for cat,items in pool.items() for ident,o in items.items())):
        raise ValueError("changed control pool")
    verify(reference,div)
    return {(c["budget"],c["goal"]):c for c in reference["cases"] if c["status"]=="upgrade"}


def band(cost, div):
    if not 0 < cost <= CAPS[-1]*div:
        raise ValueError("price outside test grid")
    return next(cap for cap in CAPS if cost <= cap*div)


def audit_pool(pool, log, div):
    expected = {(slot,cap) for slot in ("主手武器","项链") for cap in CAPS}
    if len(log["queries"]) != len(expected) or full.fingerprint(pool) != log["archive"]:
        raise ValueError("missing or changed capture")
    for q in log["queries"]:
        pair_id = (q["slot"],q["cap"])
        if pair_id not in expected:
            raise ValueError("duplicate query")
        expected.remove(pair_id)
        price = q["request"]["query"]["filters"]["trade_filters"]["filters"]["price"]
        lo = (0,*CAPS)[CAPS.index(q["cap"])]
        scale = 1 if lo >= 1 else div
        if (price.get("option") != ("divine" if lo >= 1 else None)
                or price["max"] != round(q["cap"]*scale,2) or price["min"] != round(lo*scale+.01,2)):
            raise ValueError("unbounded price query")
    for offers in pool.values():
        for v in offers.values():
            if v.get("price_band") and band(v["price_ex"],div) != v["price_band"]:
                raise ValueError("out-of-band listing")


def summarize(source, previous, root, keys):
    from procurement_cn_benchmark import check_pair
    seen, rows = set(), []
    for key in keys:
        folder = root/key
        result, log, board, market, merged = [read(folder/(f+".json"))
                                            for f in ("result","log","board","pool","merged")]
        control = read(previous/key/"fast.json")
        if (log["control"] != control["archive"] or result["archive"] != full.fingerprint(merged)
                or board != read(previous/key/"board.json")
                or any(result[k]!=control[k] for k in ("class","levels","low","high","bd"))):
            raise ValueError("inconsistent control or baseline")
        check_pair(result, [read(source.parent/(key+s+".json")) for s in ("lo","hi")],seen)
        div = board["rates"]["divine"]
        audit_pool(market, log, div)
        verify(result, div)
        backups = backup_cases(result, folder, previous, key, merged, div)
        trials = result["band_trials"]
        for c in result["cases"]:
            cap = c["budget"]
            raw = c
            if raw["status"]!="upgrade":
                c = backups.get((cap,c["goal"]),raw)
            probes = [v for v in trials if v["cap"]==cap and v["trial"]]
            q = [v for v in log["queries"] if v["cap"]==cap]
            selected = c.get("ranked") if c["status"]=="upgrade" else None
            values = ratio(result["bd"], c)
            if selected and not values:
                raise ValueError("unverified spend")
            spend = c["spent"] if selected else None
            parts = selected["parts"] if selected else {}
            if selected and (not parts or sum(parts.values())>spend+.11*len(parts)):
                raise ValueError("cost mismatch")
            gains = c.get("gain") or (None,None)
            valid = [v for v in c.get("candidates",[]) if v["cost"]>0 and v["costs_ok"]
                     and not (v["risks"] or v["mechanisms"]) and min(v["gain"])>=0
                     and pair.ev.net(*v["gain"],v["cost"],dict(goal=c["goal"],budget=cap*div))>0]
            if selected and not any(v["token"]==selected["token"] for v in valid):
                raise ValueError("chosen outside verified set")
            same_band = [v for v in valid if band(v["cost"], div)==cap]
            def utility(v):
                return pair.ev.net(*v["gain"], v["cost"], dict(goal=c["goal"],budget=cap*div)), -v["cost"]
            alternative = max(same_band, key=utility, default=None)
            def unit(i):
                if not alternative:
                    return None
                return result["bd"][("dps","ehp")[i]] * alternative["gain"][i] / (100 * alternative["cost"])
            rows.append(dict(组=key, 等级=result["levels"][0], 技能=result["bd"]["skill"], 预算D=cap, 方向=c["goal"],
                本档新增可用挂单=sum(v["legal"] for v in q), 本档主手实测=sum(v["slot"]=="主手武器" for v in probes),
                本档项链实测=sum(v["slot"]=="项链" for v in probes), 本档单件正输出=sum(v["trial"]["dps"]>0 for v in probes),
                本档实测有覆盖=len(probes)>0, 本档有合格整套=bool(same_band),
                档内方案=(alternative or {}).get("token"), 档内报价E=(alternative or {}).get("cost"),
                档内DPS增幅=alternative["gain"][0] if alternative else None,
                档内EHP增幅=alternative["gain"][1] if alternative else None,
                档内DPS每E=unit(0), 档内EHP每E=unit(1),
                档内DPS百分点每D=alternative["gain"][0]*div/alternative["cost"] if alternative else None,
                档内EHP百分点每D=alternative["gain"][1]*div/alternative["cost"] if alternative else None,
                本档有合格输出提升=any(band(v["cost"],div)==cap and v["gain"][0]>0 for v in valid),
                本档最高合格DPS增幅=max((v["gain"][0] for v in valid if band(v["cost"],div)==cap),default=None),
                扩池首轮通过=raw["status"]=="upgrade", 低价池复核补回=raw is not c, 通过=c["status"]=="upgrade", 结果=c["status"], 方案编号=c.get("token"),
                选中部位="、".join(parts), 主手报价E=parts.get("主手武器"), 项链报价E=parts.get("项链"),
                选中报价E=spend, 折合D=spend/div if spend else None, 成本档D=band(spend,div) if spend else None,
                预算使用率=100*spend/(cap*div) if spend else None, DPS增幅=gains[0], EHP增幅=gains[1],
                DPS每E=(values or {}).get("dps_per_e"), EHP每E=(values or {}).get("ehp_per_e"),
                DPS百分点每D=(values or {}).get("dps_pct_per_e",0)*div if values else None,
                EHP百分点每D=(values or {}).get("ehp_pct_per_e",0)*div if values else None,
                采购前DPS=result["bd"]["dps"],采购前EHP=result["bd"]["ehp"],
                采购后DPS=c.get("after",{}).get("dps"),采购后EHP=c.get("after",{}).get("ehp"),
                淘汰原因=json.dumps(raw["blocked_by"],ensure_ascii=False)))
    return rows


def aggregate(rows):
    """Keep budget caps and actual spend disjoint. Weight each buyer once per goal and band."""
    from statistics import median
    def mid(data, field):
        return median(v[field] for v in data) if data else None
    totals = []
    for cap in CAPS:
        for goal in ("balanced", "offense", "defense"):
            cases = [r for r in rows if r["预算D"]==cap and r["方向"]==goal]
            if not cases or len({r["组"] for r in cases}) != len(cases):
                raise ValueError("missing or duplicate buyer")
            wins = [r for r in cases if r["通过"]]
            inside = [r for r in cases if r["本档有合格整套"]]
            totals.append(dict(预算D=cap, 方向=goal, 买家数=len(cases),
                主手实测数=sum(r["本档主手实测"] for r in cases), 项链实测数=sum(r["本档项链实测"] for r in cases),
                有合格升级=len(wins), 有输出提升=sum(r["DPS增幅"]>0 for r in wins),
                有生存提升=sum(r["EHP增幅"]>0 for r in wins), 当档有合格方案=len(inside),
                当档有输出提升=sum(r["本档有合格输出提升"] for r in cases),
                实际选中本档=sum(r["成本档D"]==cap for r in wins),
                选中报价中位E=mid(wins,"选中报价E"), 预算使用率中位=mid(wins,"预算使用率"),
                选中DPS增幅中位=mid(wins,"DPS增幅"), 选中EHP增幅中位=mid(wins,"EHP增幅"),
                选中DPS每E中位=mid(wins,"DPS每E"), 选中EHP每E中位=mid(wins,"EHP每E"),
                档内报价中位E=mid(inside,"档内报价E"),
                档内DPS增幅中位=mid(inside,"档内DPS增幅"), 档内EHP增幅中位=mid(inside,"档内EHP增幅"),
                档内DPS每E中位=mid(inside,"档内DPS每E"), 档内EHP每E中位=mid(inside,"档内EHP每E"),
                档内DPS百分点每D中位=mid(inside,"档内DPS百分点每D"),
                档内EHP百分点每D中位=mid(inside,"档内EHP百分点每D")))
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source",type=Path)
    parser.add_argument("previous",type=Path)
    parser.add_argument("root",type=Path)
    parser.add_argument("keys",nargs="+")
    parser.add_argument("--mode", choices=["capture","solve","report"],required=True)
    a = parser.parse_args()
    if len(set(a.keys))!=len(a.keys) or any(not k.isalnum() for k in a.keys):
        parser.error("invalid or repeated buyer")
    if a.mode=="report":
        rows=summarize(a.source,a.previous,a.root,a.keys)
        export(rows,a.root/"cases.csv")
        export(aggregate(rows),a.root/"summary.csv")
        return
    for k in a.keys:
        if a.mode=="solve":
            run(a.source,a.previous,a.root,k)
            repeat_control(a.source,a.previous,a.root,k)
        elif not (a.root/k/"pool.json").exists():
            capture(a.source,a.previous,a.root,k)


if __name__=="__main__":
    main()
