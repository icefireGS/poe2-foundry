"""CN budget extension. Share identical market pages, then filter per buyer."""
from pathlib import Path
import argparse
from procurement_tier_benchmark import read, dump, full, request, CAPS, pair, export

HIGH = (50, 100, 150, 200)
ALL_CAPS = CAPS + HIGH


def uniques(source, key):
    # The normalized PoB uses synthetic rare items, so read identities from the raw export.
    for item in read(source.parent/(key+"hi.json"))["equipped_items"]:
        if item["slot"] in full.panel.SLOTS and str(item["rarity"]).lower()=="unique":
            yield dict(item, rarity="unique", name=item["name"].split(" (")[0])


def page(root, board, req, local, item, level):
    token = full.pe._trade_wait_limit.set(3600.)
    try:
        return full.market_page(root, board, True, "shared-cn-v1", req,
                                dict(local,stat_weights={}), item, level)
    finally:
        full.pe._trade_wait_limit.reset(token)


def capture(source, prior, root, keys):
    root.mkdir(parents=True, exist_ok=True)
    board = read(prior/keys[0]/"board.json")
    if any(read(prior/k/"board.json")!=board for k in keys):
        raise ValueError("Currency or league mismatch")
    dump(root/"board.json",board)
    buyers = {k:read(prior/k/"result.json") for k in keys}
    level = max(r["levels"][0] for r in buyers.values())
    targets = {}
    for key in keys:
        for item in uniques(source,key):
            targets.setdefault(item["name"],item)
    unique_file = root/"unique.json"
    quotes = read(unique_file) if unique_file.exists() else {}
    for name,e in targets.items():
        if name in quotes:
            continue
        req = dict(query=dict(status=dict(option="any"),name=name,
                    filters=dict(trade_filters=dict(filters=dict(collapse=dict(option="true"))))),
                   sort=dict(price="asc"))
        rows = page(root,board,req,{},e,0)
        quotes[name] = [v for v in rows if v.get("live_item_name")==name]
        dump(unique_file, quotes)
        print(name,len(quotes[name]),min((v["price_ex"] for v in quotes[name]),default=None),flush=True)
    for key in keys:
        folder = root/key
        if (folder/"pool.json").exists():
            continue
        folder.mkdir(exist_ok=True)
        dump(folder/"board.json",board)
        r = buyers[key]
        market = read(prior/key/"merged.json")
        if full.fingerprint(market)!=r["archive"]:
            raise ValueError("prior archive changed")
        _,entries,profile=full.targets((source/(key+"lo.xml")).read_text("utf8"))
        log=[]
        for e in entries:
            if e["slot"] not in ("主手武器","项链"):
                continue
            cat=full.category(e)
            local=full.pe.affix_pools.for_item(profile,e,e["slot"])
            for lo,hi in zip((CAPS[-1],*HIGH),HIGH):
                req=request(e,local,r["low"]["skill"],level,lo,hi,board["rates"]["divine"])
                rows=page(root,board,req,local,e,level)
                valid=[v for v in rows if lo*board["rates"]["divine"] < v["price_ex"] <= hi*board["rates"]["divine"]
                       and v["live_reqs"]["req_level"]<=r["levels"][0]]
                for v in valid:
                    market[cat][v["listing_id"]]=dict(v,price_band=hi)
                log.append(dict(slot=e["slot"],cap=hi,req=req,hits=len(rows),eligible=len(valid)))
                print(key,cat,hi,len(valid),flush=True)
        dump(folder/"log.json",dict(queries=log,archive=full.fingerprint(market)))
        dump(folder/"pool.json",market)


def validate(folder, prior):
    board = read(folder/"board.json")
    div = board["rates"]["divine"]
    market = read(folder/"pool.json")
    log = read(folder/"log.json")
    if full.fingerprint(market)!=log["archive"] or board!=read(prior/"board.json"):
        raise ValueError("snapshot mismatch")
    for cat,items in read(prior/"merged.json").items():
        if any(market[cat].get(k)!=v for k,v in items.items()):
            raise ValueError("lost or repriced control")
    expected = {(slot,cap) for slot in ("主手武器","项链") for cap in HIGH}
    for q in log["queries"]:
        expected.remove((q["slot"],q["cap"]))
        price = q["req"]["query"]["filters"]["trade_filters"]["filters"]["price"]
        lo = ALL_CAPS[ALL_CAPS.index(q["cap"])-1]
        if price != dict(option="divine",min=lo+.01,max=q["cap"]):
            raise ValueError("incorrect high price interval")
    if expected:
        raise ValueError("missing band")
    return div, log


def solve(source, prior, root, key):
    from p2f_pob_calc import _load_base_cn_to_en
    from procurement_live_cohort import verify
    folder=root/key
    div,log=validate(folder,prior/key)
    pool=read(folder/"pool.json")
    bases=_load_base_cn_to_en()
    for category,items in pool.items():
        if category.startswith("weapon."):
            pool[category]={k:o for k,o in items.items() if bases.get(o["live_base_type"])}
    dump(folder/"merged.json",pool)
    result=pair.evaluate(source/(key+"lo.xml"),source/(key+"hi.xml"),folder,False,
                         joint=True,replacement=True,supplemental=True,archive=folder/"merged.json",
                         tiered=True,budgets=HIGH)
    dump(folder/"result.json",result)
    verify(result,div,budgets=HIGH)
    print(key,len(result["band_trials"]),[c["spent"] for c in result["cases"][1::3]],flush=True)


def unique_checks(source, root, keys):
    """One replacement at a time. Never grant a unique's own stats to qualify it."""
    import xml.etree.ElementTree as ET
    import p2f_pob_calc as pc

    @pc.warm_search
    def check():
        records = []
        quotes = read(root/"unique.json")
        div = read(root/"board.json")["rates"]["divine"]
        for key in keys:
            xml = (source/(key+"lo.xml")).read_text("utf8")
            level = int(ET.fromstring(xml).find("Build").get("level"))
            targets = list(uniques(source,key))
            trials = {}
            for i,e in enumerate(targets):
                try:
                    trials[str(i)] = full.remove_slots(xml,[e["slot"]])
                except AttributeError:
                    continue
            rows = pair.batch(xml,trials)
            for i,e in enumerate(targets):
                row = rows.get(str(i),{})
                st = row.get("stats",{})
                items = sorted((o for o in quotes[e["name"]] if o.get("live_item_name")==e["name"]
                                and o.get("live_base_type")==e["base_type"]),key=lambda o:o["price_ex"])
                fits = [o for o in items if compatible(o,st,level)]
                cheapest = items[0]["price_ex"]/div if items else None
                price = fits[0]["price_ex"]/div if fits else None
                records.append(dict(组=key,等级=level,部位=e["slot"],暗金=e["name"],
                                    首屏挂单数=len(items),最低报价D=cheapest,等级三维通过数=len(fits),
                                    通过最低报价D=price,
                                    单件可负担档位="、".join(str(d) for d in HIGH if price is not None and price<=d),
                                    机制复核="待验证",计入整套=False))
        return records
    return check()


def compatible(o, stats, level):
    req=o.get("live_reqs") or {}
    return bool(req.get("from_live_listing") and 0 < req.get("req_level",0) <= level
                and all(stats.get(a,-1)>=req.get("req_"+a.lower(),float("inf")) for a in ("Str","Dex","Int")))


def compare_controls(raw, controls, div):
    """A budget increase must leave the verified cheaper alternatives available."""
    goal, cap = raw["goal"], raw["budget"]
    options = [c for c in [raw,*controls] if c["goal"]==goal and c["status"]=="upgrade"
               and 0 < c["spent"] <= cap*div and c["budget"]<=cap]
    if not options:
        return raw
    def rank(c):
        return pair.ev.net(*c["gain"],c["spent"],dict(goal=goal,budget=cap*div)), -c["spent"]
    best = max(options,key=rank)
    if best is raw:
        return raw
    return dict(best,budget=cap,candidates=[*raw.get("candidates",[]),best["ranked"]],from_control=True)


def mana_review(case, div):
    """Report diagnostic cases separately without changing acceptance."""
    from procurement_tier_benchmark import band
    options = [v for v in case.get("candidates",[])
               if v["cost"]>0 and band(v["cost"],div,ALL_CAPS)==case["budget"]
               and not v["mechanisms"] and v["gain"][0]>0 and v["gain"][1]>=0
               and v["risks"] and all(s.startswith("单次魔力消耗") for s in v["risks"])
               and pair.ev.net(*v["gain"],v["cost"],dict(goal=case["goal"],budget=case["budget"]*div))>0]
    if not options:
        return {}
    best = max(options,key=lambda v:v["gain"][0])
    return {"仅耗蓝未过数量":len(options), "待核最高DPS增幅":best["gain"][0],
            "待核方案报价D":best["cost"]/div, "待核耗蓝变化":best["risks"][0]}


def report(source, previous, prior, root, keys):
    from procurement_live_cohort import verify
    from procurement_tier_benchmark import summarize, backup_cases, case_rows, aggregate, band
    rows = summarize(source,previous,prior,keys)
    for key in keys:
        folder = root/key
        div,log=validate(folder,prior/key)
        base = read(prior/key/"result.json")
        result = read(folder/"result.json")
        if (any(base[k]!=result[k] for k in ("class","levels","low","high","bd"))
                or result["archive"]!=full.fingerprint(read(folder/"merged.json"))):
            raise ValueError("different panel or listings")
        verify(base,div)
        verify(result,div,budgets=HIGH)
        backups = backup_cases(base,prior/key,previous,key,read(prior/key/"merged.json"),div)
        controls = base["cases"] + list(backups.values())
        for q in log["queries"]:
            q["legal"]=q["eligible"]
        for v in result["band_trials"]:
            if band(v["price"],div,ALL_CAPS)!=v["cap"]:
                raise ValueError("price band mismatch")
        original = result["cases"]
        result["cases"] = [compare_controls(c,controls,div) for c in original]
        added = case_rows(result,log,key,div,{},ALL_CAPS)
        for r,old,c in zip(added,original,result["cases"],strict=True):
            r["扩池首轮通过"] = old["status"]=="upgrade"
            r["低价池复核补回"] = bool(c.get("from_control") and old["status"]!="upgrade")
            r["淘汰原因"] = str(old["blocked_by"])
            r["沿用中低档方案"] = bool(c.get("from_control"))
            r.update(mana_review(old,div))
        rows.extend(added)
    for row in rows:
        row.setdefault("沿用中低档方案",False)
        for k in ("仅耗蓝未过数量","待核最高DPS增幅","待核方案报价D","待核耗蓝变化"):
            row.setdefault(k,None)
    export(rows,root/"cases.csv")
    summary=aggregate(rows,ALL_CAPS)
    export(summary,root/"summary.csv")
    checks = [r for r in read(root/"checks.json") if r["组"] in keys]
    if checks:
        export(checks,root/"uniques.csv")
    return rows,summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base",type=Path)
    parser.add_argument("keys",nargs="+")
    parser.add_argument("--mode",choices=("capture","solve","report"),required=True)
    args=parser.parse_args()
    keys=args.keys
    if len(set(keys))!=len(keys) or any(not k.isalnum() for k in keys):
        parser.error("Invalid cohort keys")
    source,previous,prior,root=[args.base/f for f in ("verified","live3","tiers","high")]
    if args.mode=="capture":
        capture(source,prior,root,keys)
        dump(root/"checks.json",unique_checks(source,root,keys))
    elif args.mode=="solve":
        for key in keys:
            solve(source,prior,root,key)
    else:
        report(source,previous,prior,root,keys)


if __name__=="__main__":
    main()
