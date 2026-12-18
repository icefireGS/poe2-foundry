"""Replay low-level buyers on one live, category-shared archive with per-buyer filters."""

import argparse
import time
from pathlib import Path

import p2f_joint_search as joint
import p2f_pob_calc as pc
import p2f_search_planner as planner
from procurement_high_budget import pair
from procurement_next_stage import (
    CAPS,
    dump,
    export,
    full,
    inputs,
    market_page,
    read,
    request,
    solve_live,
)


@pc.warm_search
def supplement(root, live, key):
    """Only request missing weapon bands and buyer-specific repair pages."""
    folder = live / key
    folder.mkdir(exist_ok=True)
    if (folder / "done.json").exists():
        raise FileExistsError("Capture already complete")
    board = read(live / "board.json")
    div = board["rates"]["divine"]
    lo, _, profiles = inputs(root, key)
    level = profiles[0]["overview"]["level"]
    xml = lo.read_text("utf8")
    before = pair.batch(xml, {"worn": xml})["worn"]
    _, entries, profile = full.targets(xml)
    worn = {o["slot"]: o for o in profiles[0]["equipped_items"]}
    pool, log = {}, []
    if (folder / "log.json").exists():
        if read(folder / "board.json") != board:
            raise ValueError("different market")
        log = read(folder / "log.json")
        pool = read(folder / "pool.json")
    dump(folder / "board.json", board)
    for e in entries:
        slot = e["slot"]
        if (
            slot not in ("主手武器", "腰带", "胸甲", "鞋子", "左戒", "手套")
            or slot not in worn
            or worn[slot]["rarity"] == "Unique"
        ):
            continue
        item = worn[slot]
        cat = full.category(e)
        local = full.pe.affix_pools.for_item(profile, e, slot)
        if slot == "主手武器":
            pages = [
                (cap, request(e, local, before["main_skill"], level, low, cap, div))
                for low, cap in zip((0, *CAPS), CAPS)
            ]
        else:
            own = full.panel.sl._parse_mods_res_and_attrs(item.get("mods", []))
            route = joint.repair_route(e, local["item_stats"], dict(item, own=own), before, relax=True)
            if not route:
                continue
            raw, _, _ = full.panel.sl._build_trade2_query(
                dict(e, mods=[], base_type=""), "starter", None, {}, {}, max_req_level=level
            )
            pages = [(0, planner.query(raw, route, local["item_stats"], div))]
        for cap, req in pages:
            if any(r["query"] == req for r in log):
                continue
            start = time.time()
            rows = market_page(live, board, True, "live-stage", req, dict(local, stat_weights={}), e, level)
            items = pool.setdefault(cat, {})
            for row in rows:
                if (
                    row.get("listing_id")
                    and row.get("live_base_type")
                    and row["live_reqs"]["req_level"] <= level
                    and 0 < row["price_ex"] <= (cap or 1) * div
                ):
                    mark = {"price_band": cap} if cap else {"continuity_probe": True}
                    items[row["listing_id"]] = dict(row, **mark)
            log.append(
                {
                    "slot": slot,
                    "label": str(cap or "repair"),
                    "time": start,
                    "elapsed": time.time() - start,
                    "query": req,
                    "count": len(rows),
                }
            )
            dump(folder / "pool.json", pool)
            dump(folder / "log.json", log)
            print(key, slot, cap, len(rows), flush=True)
    if not any(pool.values()):
        raise ValueError("No market listings")
    dump(folder / "refined.json", pool)
    dump(folder / "feedback.json", [])
    for name in ("refined_meta", "done"):
        dump(folder / (name + ".json"), {"archive": full.fingerprint(pool), "queries": len(log)})


def shared(root, live, out, keys, sources, *, fallback=False, extend=False):
    board = read(live / "board.json")
    merged = {}
    for key in sources:
        folder = live / key
        if read(folder / "board.json") != board:
            raise ValueError("mixed quotes")
        for filename in ("pool", "refined"):
            pool = read(folder / (filename + ".json"))
            meta = read(folder / ("done.json" if filename == "pool" else "refined_meta.json"))
            if full.fingerprint(pool) != meta["archive"]:
                raise ValueError("incomplete capture")
            for cat, items in pool.items():
                for lid, item in items.items():
                    if lid and item.get("listing_id") == lid:
                        merged.setdefault(cat, {})[lid] = item
    for key in keys:
        lo, _, profiles = inputs(root, key)
        level = profiles[0]["overview"]["level"]
        locked = {x["slot"] for x in profiles[0]["equipped_items"] if x["rarity"] == "Unique"}
        scope = {
            full.category(e)
            for e in full.targets(lo.read_text("utf8"))[1]
            if (fallback or e["slot"] not in locked) and e["slot"] in full.panel.SLOTS
        }
        pool = {
            c: {
                lid: v
                for lid, v in items.items()
                if v["live_reqs"]["req_level"] <= level and v.get("live_base_type") and v["price_ex"] > 0
            }
            for c, items in merged.items()
            if c in scope
        }
        dest = out / key
        dest.mkdir(parents=True, exist_ok=True)
        if extend:
            if read(dest / "board.json") != board or not (dest / "baseline.json").exists():
                raise ValueError("Baseline and quote required")
            control = read(dest / "pool.json")
            if any(not set(items) <= set(pool.get(cat, {})) for cat, items in control.items()):
                raise ValueError("Missing baseline listings")
        dump(dest / "board.json", board)
        for name in ("refined",) if extend else ("pool", "refined"):
            dump(dest / (name + ".json"), pool)
            dump(
                dest / ("done.json" if name == "pool" else "refined_meta.json"),
                {"archive": full.fingerprint(pool), "sources": sources},
            )
        for name in ("log", "feedback"):
            dump(dest / (name + ".json"), read(live / key / (name + ".json")) if key in sources else [])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("keys")
    p.add_argument("--sources")
    p.add_argument("--extend", action="store_true")
    p.add_argument("--supplement", action="store_true")
    p.add_argument("--fallback", action="store_true")
    p.add_argument("--stage", choices=["baseline", "final", "both"], default="both")
    p.add_argument("--out", default="shared")
    p.add_argument("--export", type=Path)
    args = p.parse_args()
    folder = args.root / args.out
    if args.supplement:
        for k in args.keys:
            supplement(args.root, args.root / "live", k)
    elif args.export:
        export(args.root, folder, args.keys, args.export)
    else:
        if args.sources:
            shared(
                args.root,
                args.root / "live",
                folder,
                args.keys,
                args.sources,
                fallback=args.fallback,
                extend=args.extend,
            )
        for key in args.keys:
            for label in ("baseline", "final"):
                if args.stage in ("both", label):
                    solve_live(
                        args.root,
                        folder,
                        key,
                        label,
                        transition=label == "final",
                        fallback=args.fallback and label == "final",
                    )
