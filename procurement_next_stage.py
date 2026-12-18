"""Capture fresh Trade2 listings and audit fixed, independent WeGame pairs."""

import argparse
import time
from pathlib import Path

import p2f_affix_rules as rules
import p2f_pob_calc as pc
import p2f_search_planner as planner
from procurement_advanced_benchmark import PAIRS
from procurement_cn_benchmark import check_pair
from procurement_high_budget import dump, full, pair, read, request, uniques
from procurement_live_cohort import verify

CAPS = (0.5, 1, 5, 25, 100, 150, 200)


def market_page(*args):
    # A dedicated benchmark may wait through the advertised cooldown.
    # Never issue a new request early, or change the interactive UI timeout.
    limit = full.pe._trade_wait_limit
    token = limit.set(3600.0)
    try:
        return full.market_page(*args)
    finally:
        limit.reset(token)


def inputs(root, key):
    name = next((n for n, v in PAIRS.items() if v == key), None)
    lo = root / "advanced" / "buyers" / name if name else root / "verified" / (key + "lo")
    hi = root / "verified" / (key + "hi")
    profiles = [
        read(lo.with_suffix(".json") if name else root / (key + "lo.json")),
        read(root / (key + "hi.json")),
    ]
    return lo.with_suffix(".xml"), hi.with_suffix(".xml"), profiles


def board_for(out):
    file = out / "board.json"
    if not file.exists():
        out.mkdir(parents=True, exist_ok=True)
        sl = full.panel.sl
        eco = sl._load_intel_economy(auto_refresh=True, max_age_sec=1800)
        if not eco.get("divine_to_exalted"):
            raise RuntimeError("Missing exchange quote")
        board = {
            "league": sl._load_vault_config()["poe_cn"]["league"],
            "rates": sl._build_currency_rates(eco),
            "runes": sl._load_live_rune_and_socket_prices(),
        }
        dump(file, board)
    return read(file)


@pc.warm_search
def capture(root, out, key):
    if (out / key / "done.json").exists():
        raise FileExistsError("Use a fresh output directory for new listings")
    board = board_for(out)
    div = board["rates"]["divine"]
    lo, _hi, profiles = inputs(root, key)
    level = profiles[0]["overview"]["level"]
    xml = lo.read_text("utf8")
    _, entries, profile = full.targets(xml)
    before = pair.batch(xml, {"baseline": xml})["baseline"]
    skill = before["main_skill"]
    gap = pair.metrics(before)["gaps"]
    locked = {o["slot"] for o in profiles[0]["equipped_items"] if o["rarity"] == "Unique"}
    folder = out / key
    folder.mkdir(exist_ok=True)
    dump(folder / "board.json", board)
    pool, log = {}, []
    print(key, level, skill, div, flush=True)

    def query(e, local, req, label, band=None):
        cat = full.category(e)
        start = time.time()
        rows = market_page(out, board, True, "live-stage", req, dict(local, stat_weights={}), e, level)
        accepted = [
            v
            for v in rows
            if v.get("listing_id")
            and 0 < v["price_ex"] <= div * max(CAPS)
            and v["live_reqs"]["req_level"] <= level
            and v.get("live_base_type")
        ]
        for v in accepted:
            if band and v["price_ex"] <= div * band:
                v = dict(v, price_band=band)
            pool.setdefault(cat, {}).setdefault(v["listing_id"], v)
        log.append(
            {
                "slot": e["slot"],
                "label": label,
                "time": start,
                "elapsed": time.time() - start,
                "query": req,
                "count": len(rows),
                "eligible": len(accepted),
            }
        )
        dump(folder / "log.json", log)
        dump(folder / "pool.json", pool)
        print(key, cat, label, len(rows), len(accepted), flush=True)

    byslot = {e["slot"]: e for e in entries if e["slot"] in full.panel.SLOTS and e["slot"] not in locked}
    for slot in ("鞋子", "腰带", "手套", "左戒", "胸甲", "头盔", "项链", "主手武器"):
        if slot not in byslot:
            continue
        e = byslot[slot]
        local = full.pe.affix_pools.for_item(profile, e, slot)
        stats = local["item_stats"]
        if slot == "主手武器":
            continue
        raw, _, _ = full.panel.sl._build_trade2_query(
            dict(e, mods=[], base_type=""), "starter", None, {}, {}, max_req_level=level
        )
        raw["query"]["filters"]["trade_filters"]["filters"]["price"] = {"max": div * 5}
        cover = list(planner.coverage_queries(raw, stats))
        query(e, local, cover[0] if cover else raw, "coverage")
        repair = {
            k: v
            for k, v in zip(
                ("火焰", "冰霜", "闪电"), (gap.get(a + "Resist", 0) for a in ("Fire", "Cold", "Lightning"))
            )
            if v
        }
        want = {"boots_ms": 35, "spirit": 45, "life": 100}
        selected = {}
        for axis in ["boots_ms", "spirit", *sorted(repair, key=repair.get, reverse=True), "life"]:
            for sid, r in stats.items():
                if not sid.startswith("explicit.") or not r.get("roll"):
                    continue
                if not (r["key"] == axis or axis in repair and r["text"].startswith(axis + "抗性")):
                    continue
                if not rules.fits([*selected, sid], stats, rules.limits(e)):
                    continue
                selected[sid] = min(int(r["roll"]), want.get(axis, 30))
                break
            if len(selected) >= 3:
                break
        if selected:
            req = planner.query(
                raw,
                {"ids": list(selected), "minimums": selected, "name": "repair", "sort": ""},
                stats,
                div * 25,
            )
            query(e, local, req, "repair")
    for slot in ("主手武器", "项链"):
        if slot not in byslot:
            continue
        e = byslot[slot]
        local = full.pe.affix_pools.for_item(profile, e, slot)
        for low, cap in zip((0, *CAPS), CAPS):
            query(e, local, request(e, local, skill, level, low, cap, div), str(cap), cap)
    dump(folder / "done.json", {"archive": full.fingerprint(pool), "queries": len(log)})


@pc.warm_search
def solve_live(root, out, key, label, *, transition=False, fallback=False):
    folder = out / key
    board = read(folder / "board.json")
    lo, hi, profiles = inputs(root, key)
    import p2f_snapshot_integrity as integrity

    for profile in profiles:
        integrity.require(integrity.status(profile))
    pool = read(folder / ("refined.json" if label == "final" else "pool.json"))
    meta = read(folder / ("refined_meta.json" if label == "final" else "done.json"))
    if full.fingerprint(pool) != meta["archive"]:
        raise ValueError("incomplete market capture")
    bases = pc._load_base_cn_to_en()
    for cat, market in pool.items():
        if cat.startswith("weapon."):
            pool[cat] = {k: o for k, o in market.items() if bases.get(o["live_base_type"])}
    archive = folder / (label + "_eligible.json")
    dump(archive, pool)
    locked = {o["slot"] for o in profiles[0]["equipped_items"] if o["rarity"] == "Unique"}
    # A translated PoB can retain the skill group after removing its source.
    # Never certify such a swap unless the replacement grant can be verified.
    locked.update(o["slot"] for o in profiles[0]["equipped_items"] if o.get("granted_skills"))
    optional = set()
    if fallback:
        level = profiles[0]["overview"]["level"]
        for old in profiles[0]["equipped_items"]:
            slot = old["slot"]
            if slot in locked and full.panel.optional_unique(
                {"level": level}, {"slot": slot, "lock": None, "options": {"": old}}
            ):
                optional.add(slot)
        locked -= optional
    prior = {}
    if label == "final" and (folder / "baseline.json").exists():
        control = read(folder / "baseline.json")
        for c in control["cases"]:
            if c.get("selection"):
                prior[f"{c['budget']}/{c['goal']}"] = c["selection"]
    start = time.monotonic()
    result = pair.evaluate(
        lo,
        hi,
        folder,
        False,
        joint=True,
        replacement=True,
        supplemental=True,
        archive=archive,
        tiered=True,
        budgets=CAPS,
        protected_slots=locked,
        transition=transition,
        optional_uniques=optional,
        controls_by_case=prior,
    )
    result["review_only_uniques"] = sorted(optional)
    result["seconds"] = time.monotonic() - start
    result["source_archive"] = meta["archive"]
    result["listings"] = len({k for m in pool.values() for k in m})
    result["locked"] = sorted(locked)
    check_pair(result, profiles, set(), buyer_levels=(85, 95) if key in PAIRS.values() else (65, 75))
    dump(folder / (label + ".json"), result)
    verify(result, board["rates"]["divine"], budgets=CAPS)
    print(
        key,
        label,
        round(result["seconds"], 1),
        result["listings"],
        [(c["status"], c["spent"]) for c in result["cases"][::3]],
        flush=True,
    )


@pc.warm_search
def refine(root, out, key):
    from p2f_joint_search import repair_route
    from p2f_native_unique import native

    folder = out / key
    board = read(folder / "board.json")
    div = board["rates"]["divine"]
    lo, _hi, profiles = inputs(root, key)
    xml = lo.read_text("utf8")
    _, entries, profile = full.targets(xml)
    level = profiles[0]["overview"]["level"]
    before = pair.batch(xml, {"worn": xml})["worn"]
    baseline = read(folder / "pool.json")
    pool = {cat: dict(items) for cat, items in baseline.items()}
    log = []
    for entry in entries:
        slot = entry["slot"]
        if slot not in ("鞋子", "腰带", "手套", "左戒", "胸甲", "项链"):
            continue
        worn = next((x for x in profiles[0]["equipped_items"] if x["slot"] == slot), None)
        if not worn or worn["rarity"] == "Unique":
            continue
        worn = dict(worn, own=full.panel.sl._parse_mods_res_and_attrs(worn.get("mods", [])))
        local = full.pe.affix_pools.for_item(profile, entry, slot)
        stats = local["item_stats"]
        raw, _, _ = full.panel.sl._build_trade2_query(
            dict(entry, mods=[], base_type=""), "starter", None, {}, {}, max_req_level=level
        )
        for relax in (False, True):
            route = repair_route(entry, stats, worn, before, relax=relax)
            if not route:
                break
            req = planner.query(raw, route, stats, div * 200)
            start = time.time()
            rows = market_page(
                out, board, True, "live-stage", req, dict(local, stat_weights={}), entry, level
            )
            seen = pool.setdefault(full.category(entry), {})
            count = len(seen)
            for o in rows:
                if (
                    o["listing_id"]
                    and 0 < o["price_ex"] <= div * 200
                    and o["live_reqs"]["req_level"] <= level
                ):
                    seen.setdefault(o["listing_id"], dict(o, continuity_probe=True))
            log.append(
                {
                    "slot": slot,
                    "label": "feedback",
                    "time": start,
                    "elapsed": time.time() - start,
                    "query": req,
                    "count": len(rows),
                    "added": len(seen) - count,
                }
            )
            print(key, slot, relax, len(rows), len(seen) - count, flush=True)
            if len(seen) > count:
                break
    for e in uniques(root / "verified", key):
        if e["slot"] not in ("腰带", "主手武器", "头盔", "左戒", "右戒", "项链"):
            continue
        req = {
            "query": {
                "status": {"option": "any"},
                "name": e["name"],
                "type": e["base_type"],
                "filters": {"trade_filters": {"filters": {"collapse": {"option": "true"}}}},
            },
            "sort": {"price": "asc"},
        }
        start = time.time()
        rows = market_page(out, board, True, "live-stage", req, {}, e, level)
        valid = [
            o for o in rows if o["live_item_name"] == e["name"] and o["live_base_type"] == e["base_type"]
        ]
        eligible = [
            o
            for o in valid
            if native(o, e["slot"])
            and 0 < o["price_ex"] <= div * max(CAPS)
            and 0 < o["live_reqs"]["req_level"] <= level
        ]
        if eligible:
            cat = full.category(e)
            if cat in pool:
                for o in eligible:
                    pool[cat][o["listing_id"]] = dict(o, price_band=max(CAPS))
        log.append(
            {
                "slot": e["slot"],
                "label": "unique",
                "time": start,
                "elapsed": time.time() - start,
                "query": req,
                "count": len(rows),
                "matched": len(valid),
                "eligible": len(eligible),
                "floor": min((o["price_ex"] / div for o in valid), default=None),
            }
        )
        print(key, e["name"], len(valid), log[-1]["floor"], flush=True)
    dump(folder / "feedback.json", log)
    dump(folder / "refined.json", pool)
    dump(folder / "refined_meta.json", {"archive": full.fingerprint(pool), "queries": len(log)})


@pc.warm_search
def economy(root, out, key):
    """Add an inexpensive repair page without a bonus life floor."""
    from p2f_joint_search import repair_route

    folder = out / key
    board = read(folder / "board.json")
    cap = board["rates"]["divine"] * min(CAPS)
    lo, _, profiles = inputs(root, key)
    xml = lo.read_text("utf8")
    _, entries, profile = full.targets(xml)
    level = profiles[0]["overview"]["level"]
    before = pair.batch(xml, {"worn": xml})["worn"]
    pool = read(folder / "refined.json")
    log = read(folder / "feedback.json")
    if any(q["label"] == "economy" for q in log):
        raise ValueError("Economy already captured")
    for e in entries:
        slot = e["slot"]
        if slot not in ("鞋子", "腰带", "胸甲", "左戒", "手套", "项链"):
            continue
        worn = next((x for x in profiles[0]["equipped_items"] if x["slot"] == slot), None)
        if not worn or worn["rarity"] == "Unique":
            continue
        worn = dict(worn, own=full.panel.sl._parse_mods_res_and_attrs(worn.get("mods", [])))
        local = full.pe.affix_pools.for_item(profile, e, slot)
        stats = local["item_stats"]
        route = repair_route(e, stats, worn, before, economy=True)
        if not route or len(route["ids"]) < 3:
            continue
        raw, _, _ = full.panel.sl._build_trade2_query(
            dict(e, mods=[], base_type=""), "starter", None, {}, {}, max_req_level=level
        )
        req = planner.query(raw, route, stats, cap)
        start = time.time()
        rows = market_page(out, board, True, "live-stage", req, dict(local, stat_weights={}), e, level)
        bucket = pool.setdefault(full.category(e), {})
        n = len(bucket)
        for o in rows:
            if o["listing_id"] and 0 < o["price_ex"] <= cap and o["live_reqs"]["req_level"] <= level:
                bucket.setdefault(o["listing_id"], dict(o, continuity_probe=True, price_band=min(CAPS)))
        log.append(
            {
                "slot": slot,
                "label": "economy",
                "time": start,
                "elapsed": time.time() - start,
                "query": req,
                "count": len(rows),
                "added": len(bucket) - n,
            }
        )
        print(key, slot, len(rows), len(bucket) - n, flush=True)
    dump(folder / "feedback.json", log)
    dump(folder / "refined.json", pool)
    dump(folder / "refined_meta.json", {"archive": full.fingerprint(pool), "queries": len(log)})


def export(root, out, keys, dest):
    """Separate native upgrades from user-reviewable alternatives and unfilled gaps."""
    import collections
    import csv

    records = []
    seen = set()
    for key in keys:
        folder = out / key
        board = read(folder / "board.json")
        report = read(folder / "final.json")
        first = read(folder / "baseline.json")
        for data, meta_file in ((first, "done.json"), (report, "refined_meta.json")):
            if "source_archive" in data and data["source_archive"] != read(folder / meta_file)["archive"]:
                raise ValueError("Market changed since solve")
        check_pair(
            report, inputs(root, key)[2], seen, buyer_levels=(85, 95) if key in PAIRS.values() else (65, 75)
        )
        if (report.get("before_transition", report["bd"]), report["low"]) != (first["bd"], first["low"]):
            raise ValueError("different starting build")
        verify(first, board["rates"]["divine"], budgets=CAPS)
        verify(report, board["rates"]["divine"], budgets=CAPS)
        bd = report["bd"]
        log = read(folder / "log.json") + read(folder / "feedback.json")
        print(
            key,
            report["levels"],
            len(log),
            report["listings"],
            round(report["seconds"], 1),
            report["reused_probes"],
            sum(q["count"] for q in log),
            round(sum(q["elapsed"] for q in log), 1),
        )
        for old, c in zip(first["cases"], report["cases"], strict=True):
            if (old["goal"], old["budget"]) != (c["goal"], c["budget"]):
                raise ValueError("matrix mismatch")
            ok = c["status"] == "upgrade"
            spent = c["spent"]
            best = c.get("ranked") or {}
            risks = list(best.get("risks") or [])
            gain = best.get("gain") or []
            if gain and min(gain) < 0:
                risks.append("DPS {:+.2f}% EHP {:+.2f}%".format(*tuple(gain)))
            status = {"upgrade": "有效升级", "keep": "保留现穿", "unresolved": "未解决"}[c["status"]]
            if (
                status == "未解决"
                and best.get("cost")
                and not best.get("mechanisms")
                and risks
                and gain
                and max(gain) > 0
            ):
                status = "需确认取舍"
            if ok and (
                risks
                or not best.get("costs_ok")
                or best.get("token") != c.get("token")
                or spent > board["rates"]["divine"] * c["budget"] + 0.01
            ):
                raise ValueError("unexpected loss or overspend")
            records.append(
                {
                    "组": key,
                    "技能": bd["skill"],
                    "买家等级": report["levels"][0],
                    "参考等级": report["levels"][1],
                    "预算D": c["budget"],
                    "方向": {"offense": "输出", "defense": "生存", "balanced": "均衡"}[c["goal"]],
                    "过渡模拟（需确认）": report.get("transition", ""),
                    "过路点调整": str(c.get("transfers") or ""),
                    "首轮通过": int(old["status"] == "upgrade"),
                    "首轮报价E": old["spent"] if old["status"] == "upgrade" else "",
                    "首轮DPS提升%": round(old["gain"][0], 3) if old["status"] == "upgrade" else "",
                    "首轮EHP提升%": round(old["gain"][1], 3) if old["status"] == "upgrade" else "",
                    "通过后换装部位": " / ".join(c["slots"]) if ok else "",
                    "PoB可穿但机制待核对": len(c.get("review_only", [])),
                    "复查结果": status,
                    "原DPS": report["low"]["dps"],
                    "原EHP": report["low"]["ehp"],
                    "BD调整后DPS": bd["dps"],
                    "BD调整后EHP": bd["ehp"],
                    "试穿组合": c["solved"],
                    "穿戴通过": c["valid"],
                    "报价支出E": spent if ok else "",
                    "报价支出D": round(spent / board["rates"]["divine"], 4) if ok else "",
                    "换装DPS": c["after"]["dps"] if ok else "",
                    "换装EHP": c["after"]["ehp"] if ok else "",
                    "DPS提升%": round(c["gain"][0], 3) if ok else "",
                    "EHP提升%": round(c["gain"][1], 3) if ok else "",
                    "增量DPS/E": round((c["after"]["dps"] - bd["dps"]) / spent, 5) if ok else "",
                    "增量EHP/E": round((c["after"]["ehp"] - bd["ehp"]) / spent, 5) if ok else "",
                    "待确认报价E": best.get("cost") if status == "需确认取舍" else "",
                    "待确认DPS变化%": round(gain[0], 3) if status == "需确认取舍" else "",
                    "待确认EHP变化%": round(gain[1], 3) if status == "需确认取舍" else "",
                    "取舍提示": " | ".join(risks) if not ok else "",
                    "未解决时原缺口": str(c.get("reason", "")) if status == "未解决" else "",
                    "未解决原因": (
                        ""
                        if status != "未解决"
                        else "无穿戴通过组合"
                        if not c["valid"]
                        else "未通过无损净收益门槛"
                    ),
                }
            )
    print(
        len(records), sum(r["首轮通过"] for r in records), collections.Counter(r["复查结果"] for r in records)
    )
    with dest.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(records[0]))
        w.writeheader()
        w.writerows(records)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("keys")
    parser.add_argument("--capture", action="store_true")
    parser.add_argument("--refine", action="store_true")
    parser.add_argument("--label", choices=("baseline", "final"), default="baseline")
    parser.add_argument("--economy", action="store_true")
    parser.add_argument("--export", type=Path)
    args = parser.parse_args()
    if args.export:
        export(args.root, args.out, args.keys, args.export)
        raise SystemExit
    for k in args.keys:
        if args.capture:
            capture(args.root, args.out, k)
            solve_live(args.root, args.out, k, "baseline")
        if args.refine:
            refine(args.root, args.out, k)
        if args.economy:
            economy(args.root, args.out, k)
        if args.refine or args.economy:
            solve_live(args.root, args.out, k, "final")
        elif not args.capture:
            solve_live(args.root, args.out, k, args.label)
