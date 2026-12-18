"""Isolated, per-character CN trade captures for matched procurement replays."""
import argparse
import json
import time
from pathlib import Path

import procurement_pair_benchmark as pair

full = pair.full
planner = full.pe.planner


def dump(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False), "utf8")
    temp.replace(path)


def capture(source, dest, key):
    out = dest / key
    out.mkdir(parents=True, exist_ok=True)
    low, high = [source / (key + side + ".xml") for side in ("lo", "hi")]
    xml, target, base, report = pair.load_pair(low, high, True)
    level = report["levels"][0]
    board = json.loads((dest / "board.json").read_bytes())
    dump(out / "board.json", board)
    _, worn, profile = full.targets(xml)
    _, refs, ref_profile = full.targets(target)
    targets = {e["slot"]: e for e in refs}
    rates = board["rates"]
    gap = pair.search.deficits(base, base)
    pool, timings = {}, []
    for entry in worn:
        slot = entry["slot"]
        if slot not in full.panel.SLOTS or slot in ("主手武器", "副手"):
            continue
        cat = full.category(entry)
        if cat in pool:
            continue
        local = full.pe.affix_pools.for_item(profile, entry, slot)
        stats = local["item_stats"]
        raw, _, _ = full.panel.sl._build_trade2_query(
            dict(entry, mods=[], base_type=""), "starter", None, {}, {}, max_req_level=level)
        raw["query"]["filters"]["trade_filters"]["filters"]["price"] = {"max": rates["divine"]}
        cover = list(planner.coverage_queries(raw, stats))
        cheap = cover[0] if cover else raw
        sid = next((i for i, r in stats.items() if r["key"] == "boots_ms"), None)
        if slot == "鞋子" and sid:
            cheap["query"].setdefault("stats", []).append(
                dict(type="and", filters=[dict(id=sid, value=dict(min=25))]))
        requests = [cheap]
        focus = None
        if slot in ("胸甲", "项链"):
            sid = next((i for i, r in stats.items() if r["key"] == "spirit"), None)
            if sid:
                need = max(25, min(45, gap.get("spirit", 0) + pair.staged.spirit(entry)))
                focus = planner.query(raw, dict(ids=[sid], minimums={sid: need}, name="精魂", sort=""), stats, rates["divine"])
        if focus is None:
            ref = targets.get(slot, entry)
            weights = full.pe.affix_pools.for_item(ref_profile, ref, slot) if slot in targets else local
            focus = full.pe.priorities.direct(raw, slot, weights, {}, (), {})
            if focus == cheap or not focus["query"].get("stats"):
                focus = cover[-1] if cover else raw
        requests.append(focus)
        listings = pool[cat] = {}
        seen = set()
        for req in requests:
            token = full.fingerprint(req)
            if token in seen:
                continue
            seen.add(token)
            start = time.monotonic()
            page = full.market_page(out, board, True, xml, req, local, entry, level)
            timings.append(dict(slot=slot, seconds=round(time.monotonic()-start, 3), hits=len(page), query=token))
            listings.update({v["listing_id"]: v for v in page})
            if not listings and req is focus and raw != focus:
                requests.append(raw)
    dump(out/"capture.json", dict(level=level, skill=report["low"]["skill"], queries=timings,
                                  prices=rates["divine"], archive=full.fingerprint(pool),
                                  time=time.strftime("%Y-%m-%d %H:%M:%S")))
    dump(out/"pool.json", pool)
    print(key, len(timings), sum(map(len, pool.values())), round(sum(r["seconds"] for r in timings), 2), flush=True)


def supplement(source, dest, key):
    """A second live pass for low-budget misses. Preserve the initial capture."""
    folder = dest / key
    result = json.loads((folder / "fast.json").read_bytes())
    if all(c["status"] == "upgrade" for c in result["cases"] if c["budget"] <= 1):
        return
    start = time.monotonic()
    xml = (source / (key+"lo.xml")).read_text("utf8")
    evidence = full.pe.priorities.measure(xml)
    if not evidence or evidence["skill"] != result["low"]["skill"]:
        raise ValueError("marginal calibration failed")
    _, worn, profile = full.targets(xml)
    full.pe.priorities.calibrate(profile, evidence)
    board = json.loads((folder / "board.json").read_bytes())
    level = result["levels"][0]
    out = folder / "feedback"
    out.mkdir(exist_ok=True)
    dump(out/"board.json", board)
    pool = json.loads((folder / "pool.json").read_bytes())
    info = json.loads((folder / "capture.json").read_bytes())
    original = len(info["queries"])
    for entry in worn:
        slot = entry["slot"]
        if slot not in ("胸甲", "左戒", "手套"):
            continue
        raw, _, _ = full.panel.sl._build_trade2_query(
            dict(entry, mods=[], base_type=""), "starter", None, {}, {}, max_req_level=level)
        local = full.pe.affix_pools.for_item(profile, entry, slot)
        req = planner.budget_route(raw, slot, local["item_stats"], entry, result["low"]["spirit"],
                                   board["rates"]["divine"] * .35, evidence["gains"])
        if not req:
            continue
        begin = time.monotonic()
        page = full.market_page(out, board, True, xml, req, local, entry, level)
        info["queries"].append(dict(slot=slot, seconds=round(time.monotonic()-begin, 3),
                                    hits=len(page), query=full.fingerprint(req)))
        for v in page:
            pool[full.category(entry)].setdefault(v["listing_id"], dict(v, replacement_probe=True))
    info.update(archive=full.fingerprint(pool), extra_seconds=round(time.monotonic()-start, 2),
                extra_queries=len(info["queries"])-original)
    dump(out/"capture.json", info)
    dump(out/"pool.json", pool)
    print("feedback", key, info["extra_queries"], info["extra_seconds"], flush=True)


def ratio(reference, case):
    """Exclude partial/failed/zero-spend cases. Input is in exalted equivalents."""
    if case["status"] != "upgrade":
        return None
    def row(panel):
        return dict(main_skill=panel["skill"], dps_after=panel["dps"], ehp_after=panel["ehp"],
                    attributes={"P2FWeaponSet": panel["set"]})
    return pair.ev.efficiency(row(reference), row(case["after"]), case["spent"])


def replay(source, folder, key, name, *, low_only=False):
    pool = folder / "pool.json"
    start = time.monotonic()
    result = pair.evaluate(source / (key+"lo.xml"), source / (key+"hi.xml"), folder, False,
                           joint=True, replacement=True, supplemental=True, archive=pool, low_only=low_only)
    result["seconds"] = round(time.monotonic()-start, 2)
    dump(folder / (name+".json"), result)


def verify(report, div, *, low_only=False, budgets=None):
    """Repeat production ranking on saved whole-set PoB results after ranking changes."""
    from procurement_stage_audit import inspect
    can_keep = not pair.failed_requirements(report["bd"])
    for c in report["cases"]:
        c["ranked"] = pair.production_choice(c, can_keep, div)
    check = inspect(report, div, low_only=low_only, budgets=budgets)
    if check["pending"] or check["ranking_misses"]:
        raise ValueError(f"unresolved ranking or mechanism: {check}")


def compare(source, dest, keys, feedback=False):
    from procurement_cn_benchmark import check_pair
    seen, rows = set(), []
    for key in keys:
        folder = dest / key
        def read(name):
            return json.loads((folder / (name + ".json")).read_bytes())
        old, new, capture_info = map(read, ("before", "fast", "capture"))
        board = read("board")
        div = board["rates"]["divine"]
        pool = read("pool")
        if (full.fingerprint(pool) != capture_info["archive"] or div != capture_info["prices"]
                or any(old[k] != new[k] for k in ("class", "levels", "low", "high", "bd"))
                or new["levels"][0] != capture_info["level"] or new["low"]["skill"] != capture_info["skill"]):
            raise ValueError("unmatched cohort or changed inputs")
        profiles = [json.loads((source.parent / (key+side+".json")).read_bytes()) for side in ("lo", "hi")]
        check_pair(new, profiles, seen)
        for report in (old, new):
            if report["archive"] != capture_info["archive"]:
                raise ValueError("different archives")
            verify(report, div)
        extra, info, elapsed = {}, {}, 0
        if feedback and any(c["budget"] <= 1 and c["status"] != "upgrade" for c in new["cases"]):
            add, info, expanded = map(read, ("feedback/low", "feedback/capture", "feedback/pool"))
            if (any(new[k] != add[k] for k in ("class", "levels", "low", "high", "bd"))
                    or full.fingerprint(expanded) != info["archive"] or add["archive"] != info["archive"]
                    or board != read("feedback/board")
                    or any(expanded[slot].get(k) != v for slot, vals in pool.items() for k,v in vals.items())):
                raise ValueError("feedback archive mismatch")
            verify(add, div, low_only=True)
            extra = {(c["budget"], c["goal"]): c for c in add["cases"]}
            elapsed = add["seconds"]
        controls = {(c["budget"], c["goal"]): c for c in old["cases"]}
        for case in new["cases"]:
            amount, goal = case["budget"], case["goal"]
            previous = controls[amount, goal]
            initial = case
            first = case["status"]
            retry = extra.get((amount, goal)) if amount <= 1 and first != "upgrade" else None
            if retry and retry["status"] == "upgrade":
                case = retry
            record = dict(组=key, 等级=new["levels"][0], 升华=new["class"], 技能=new["low"]["skill"],
                          预算D=amount, 方向=goal, 查价完成=capture_info["time"],
                          查询数=len(capture_info["queries"]), 去重挂单数=len(set().union(*pool.values())),
                          查价秒=round(sum(q["seconds"] for q in capture_info["queries"]), 2),
                          原求解秒=old["seconds"], 新求解秒=new["seconds"], 汇率E每D=div,
                          采购前DPS=new["bd"]["dps"], 采购前EHP=new["bd"]["ehp"])
            record.update(首轮结果=first, 补查次数=info.get("extra_queries", 0),
                          补查秒=info.get("extra_seconds", 0), 补查求解秒=elapsed,
                          命中补查=bool(retry and case is retry), 方案编号=case.get("token"))
            for prefix, c in (("原", previous), ("新", case)):
                values = ratio(new["bd"], c)
                if c["status"] == "upgrade" and not values:
                    raise ValueError("missing valid spend or mismatched skill")
                record[prefix+"结果"] = ("partial" if c["status"] == "unresolved" and c.get("progress")
                                      else c["status"])
                record[prefix+"报价E"] = c["spent"] if values else None
                for i, k in enumerate(("dps", "ehp")):
                    label = prefix + k.upper()
                    record[label+"提升%"] = c["gain"][i] if values else None
                    record[label+"增量每E"] = values[k+"_per_e"] if values else None
                    record[label+"提升百分点每E"] = values[k+"_pct_per_e"] if values else None
            selected = case.get("after") or {}
            record.update(首轮报价E=initial.get("spent") if first == "upgrade" else None,
                          采购后DPS=selected.get("dps"), 采购后EHP=selected.get("ehp"),
                          剩余精魂=selected.get("spirit"), 采购前精魂余额=new["bd"].get("spirit"),
                          未解原因=json.dumps(case.get("reason"), ensure_ascii=False) if case.get("reason") else None,
                          补查结果=retry["status"] if retry else None,
                          补查淘汰统计=json.dumps(retry["blocked_by"], ensure_ascii=False) if retry else None)
            record.update(部位="、".join(case["slots"]), 分阶段报价E=(case.get("progress") or {}).get("spent")
                          if record["新结果"] == "partial" else None,
                          淘汰统计=json.dumps(case["blocked_by"], ensure_ascii=False))
            rows.append(record)
    return rows


def export(rows, output):
    import csv
    if not rows:
        raise ValueError("empty report")
    with output.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("keys", nargs="+")
    parser.add_argument("--mode", choices=("capture","replay","compare","feedback"), default="capture")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--with-feedback", action="store_true")
    args = parser.parse_args()
    if args.mode == "capture" and not (args.dest/"board.json").exists():
        state = full.panel.read()
        args.dest.mkdir(parents=True, exist_ok=True)
        dump(args.dest/"board.json", dict(rates=state["currency"], league=state["league"], runes=state["rates"]))
    if any(not key.isalnum() for key in args.keys):
        parser.error("invalid cohort key")
    if args.mode == "compare":
        export(compare(args.source, args.dest, args.keys, args.with_feedback), args.output or args.dest / "comparison.csv")
        return
    for key in args.keys:
        if args.mode == "feedback":
            if not (args.dest/key/"feedback/pool.json").exists():
                supplement(args.source, args.dest, key)
            if (args.dest/key/"feedback/pool.json").exists():
                replay(args.source, args.dest/key/"feedback", key, "low", low_only=True)
            continue
        if args.mode == "replay":
            replay(args.source, args.dest / key, key, "fast")
            continue
        if (args.dest/key/"pool.json").exists():
            continue
        capture(args.source, args.dest, key)


if __name__ == "__main__":
    main()
