"""Read only the user's explicitly reserved P2V shop tab, never appraisal suggestions."""

import hashlib
import json
import time
from functools import lru_cache
from pathlib import Path
import p2f_shopping_list as sl
import p2f_weapon_sets as ws


@lru_cache(maxsize=1)
def categories():
    db = {}
    path = Path(__file__).parent / "output/bases/poe2_bases.jsonl"
    for line in path.read_text(encoding="utf8").splitlines():
        row = json.loads(line)
        for k in ("name", "name_en"):
            if row.get(k):
                db[row[k]] = row["category_slug"]
    return db


def snapshot(league):
    root = Path(sl.P2V_ROOT)
    try:
        data = json.loads((root / "reports/p2f_owned.json").read_bytes())
        cfg = json.loads((root / "config.json").read_bytes())["poe_cn"]
        account = cfg["account_name"].strip().casefold()
        if (
            not account
            or not data["tab"]
            or data["tab"] != cfg.get("self_stash_name", "自用").strip()
            or data["owner"] != hashlib.sha256(account.encode()).hexdigest()
        ):
            return [], "自用页配置已变更或未启用，请在 P2V 重新扫仓。"
        if not league or league != data["league"] or league != cfg["league"]:
            return [], "P2V 自用页赛季不匹配，已跳过。"
        if not 0 <= time.time() - data["timestamp"] < 86400:
            return [], "P2V 自用页快照超过 24 小时，请重新扫仓。"
        rows = [dict(x, tab=data["tab"]) for x in data["rows"]]
        return rows, "P2V 自用页「" + data["tab"] + "」" + str(len(rows)) + " 件" + (
            "（扫描不完整）" if data.get("partial") else ""
        )
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return [], "尚无有效自用页快照，可在 P2V 扫仓。"


def compatible(b, item):
    import p2f_procurement_expert as pe

    slot = b["slot"]
    cat = categories().get(pe._strip_cn_markup(item.get("baseType") or item.get("typeLine") or ""))
    entry = b["entry"]
    if not cat or str(item.get("rarity", "")).lower() not in ("unique", "rare", "magic", "normal"):
        return False
    query = (b.get("query") or {}).get("query", {})
    if str(entry.get("rarity", "")).lower() == "unique":
        if (
            str(item["rarity"]).lower() != "unique"
            or not item.get("name")
            or pe._strip_cn_markup(item["name"])
            not in (entry.get("name", "").split(" (")[0], query.get("name"), query.get("term"))
        ):
            return False
    elif str(item["rarity"]).lower() == "unique":
        return False
    from p2f_purchase_solver import jewel_slot

    if jewel_slot(slot):
        if cat != "Jewels":
            return False
        if str(item["rarity"]).lower() == "unique":
            return True
        raw = pe._strip_cn_markup(item.get("baseType") or item.get("typeLine") or "")
        wanted = entry.get("base_type")
        if (
            wanted
            and raw != wanted
            and raw != dict(Ruby="红玉", Sapphire="蓝玉", Emerald="翡翠", Diamond="宝钻").get(wanted)
        ):
            return False
        # A generic jewel of the right colour cannot satisfy an explicit mod request.
        groups = query.get("stats") or []
        if not groups:
            return bool(wanted and not entry.get("mods"))
        actual = {}
        smap = sl._load_cn_stats_map()
        for text in pe._extract_mod_texts_and_rolls(item)[0]:
            sid, value = sl._match_stat_id_and_val(text, smap, 1.0)
            if sid:
                actual[sid] = value
        for group in groups:
            if group.get("type") != "and" or not group.get("filters"):
                return False
            for cond in group["filters"]:
                sid = cond.get("id")
                bounds = cond.get("value") or {}
                if sid not in actual or set(bounds) - {"min"}:
                    return False
                if "min" in bounds and (actual[sid] is None or actual[sid] < bounds["min"]):
                    return False
        return True
    if ws.hand_set(slot):
        # Retain the requested weapon class, including hand count and offhand type.
        return cat == categories().get(entry.get("base_type")) and cat not in ("Jewels", "Rings")
    return slot in {
        "Helmets": ["头盔"],
        "Gloves": ["手套"],
        "Body_Armours": ["胸甲"],
        "Boots": ["鞋子"],
        "Belts": ["腰带"],
        "Amulets": ["项链"],
        "Rings": ["左戒", "右戒"],
    }.get(cat, [])


def include(s, idx):
    import p2f_procurement_expert as pe
    import p2f_purchase_panel as panel

    if not s.get("allow_owned", True):
        return
    rows, note = snapshot(s["league"])
    s.pop("owned_note", None)
    # Keep old rows addressable for the blocked-plan UI, but never solve against them.
    for b in s["bundles"]:
        for key, opt in b["options"].items():
            if opt.get("owned_location") and key not in s["paid"]:
                opt["stale_reserved"] = True
    used = set()
    for b in s["bundles"]:
        allowed = b["slot"] in s["scope"] or ("珠宝" in s["scope"] and panel.jewel_slot(b["slot"]))
        if b["lock"] is not None or (s["scope"] and not allowed):
            continue
        for row in rows:
            try:
                raw = row["item"]
                if not row["id"] or not compatible(b, raw):
                    continue
                key = "owned:" + row["id"]
                if key in s["paid"] or key in s["excluded"]:
                    continue
                opt = pe._score_live_listing(
                    dict(id=key, item=raw),
                    b["entry"],
                    s["div"],
                    {},
                    s["profile"],
                    s["modifiers"],
                    s["level"],
                    owned=True,
                )
                if not opt or not opt["wearable_lvl_ok"]:
                    continue
                opt.update(
                    owned_location=f"{row['tab']} · 第 {int(row['y']) + 1} 行第 {int(row['x']) + 1} 列"
                )
                if b["options"].get(key, {}).get("stale_reserved"):
                    del b["options"][key]
                panel.add_option(s, b, opt, idx)
                if key in b["options"]:
                    used.add(key)
            except (TypeError, ValueError, KeyError, AttributeError, IndexError):
                continue
    if rows:
        s["owned_note"] = note + "，匹配采购范围与目标底材 " + str(len(used)) + " 件。"
    elif "尚无" not in note:
        s["owned_note"] = note
