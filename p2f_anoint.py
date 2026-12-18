"""Compare complete purchases with and without a priced amulet instillation."""

import p2f_purchase_attributes as attributes
import p2f_purchase_evidence as evidence
import json
import math
import re
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path

from p2f_purchase_solver import solve, spent, units

ROOT = Path(__file__).resolve().parent


@lru_cache(maxsize=1)
def catalogue():
    import p2f_build_importer as bi

    nodes = bi._load_local_passive_graph()["nodes"]
    ids = {}
    for node_id, node in nodes.items():
        name = node.get("name", "").split("(")[0].strip().casefold()
        ids.setdefault(name, []).append(str(node_id))
    rows = []
    for line in (
        (ROOT / "output/liquid_emotions/poe2_anoints.jsonl").read_text(encoding="utf8").splitlines()
    ):
        entry = json.loads(line)
        matches = ids.get(entry["english_name"].casefold(), [])
        if len(matches) == 1:
            rows.append(dict(entry, node_id=matches[0]))
    return rows


def prices():
    import p2f_shopping_list as sl

    try:
        board = json.loads((Path(sl.P2V_ROOT) / "market_intelligence.json").read_bytes())
        mats = board["crafting_materials_ex"]
        return {
            "time": board.get("economy", {}).get("board_datetime", ""),
            "quotes": {
                k: float(v)
                for k, v in mats.items()
                if "液化" in k
                and "远古" not in k
                and isinstance(v, (int, float))
                and math.isfinite(v)
                and v > 0
            },
        }
    except (OSError, KeyError, ValueError):
        return {}


def existing(item):
    mods = list(item.get("enchant_mods") or []) + list(item.get("mods") or [])
    for mod in mods:
        if isinstance(mod, dict):
            mod = mod.get("description") or ""
        mod = re.sub(r"\[[^|\]]+\|([^\]]+)\]", r"\1", str(mod)).strip()
        text = re.sub(
            r"^(?:\[附魔\]|\{enchant\})?\s*(?:Allocates\s+|配置|分配|获得天赋|涂油|灌注)\s*[:：]?\s*",
            "",
            str(mod),
            flags=re.I,
        )
        if text == mod:
            continue
        text = text.strip(" []「」『』“”")
        for row in catalogue():
            if text.strip().casefold() in (row["name"], row["english_name"].casefold()):
                return dict(row, existing=True, cost=0)
    return None


def eligible(o):
    return bool(
        o
        and o.get("name")
        and o["name"] != "空位"
        and not o.get("corrupted")
        and not o.get("mirrored")
        and not o.get("enchant_mods")
        and not any(str(m).startswith(("[附魔]", "{enchant}")) for m in o.get("mods", []))
        and not existing(o)
    )


def line(oil):
    return "Allocates " + oil["english_name"] if oil else ""


def quote(row, market):
    names = row["emotions_full"]
    costs = [market.get("quotes", {}).get(k) for k in names]
    if len(costs) != 3 or not all(costs):
        return None
    return dict(row, prices=costs, cost=math.ceil(sum(costs) * 10 - 1e-8), board=market.get("time", ""))


def target_nodes(xml):
    """Only the active target spec, including allocations for every weapon set."""
    import p2f_weapon_sets as ws

    if not xml:
        return set()
    spec = ws.spec(ET.fromstring(xml))
    if spec is None:
        return set()
    ids = {v.strip() for v in spec.get("nodes", "").split(",") if v.strip()}
    for child in spec.iter():
        if child.tag.lower() in ("node", "passive"):
            node = child.get("nodeId") or child.get("id", "")
            if node.isdigit():
                ids.add(node)
    for group in ws.nodes(spec).values():
        ids.update(group)
    return ids


def conflicts(s, plan):
    oil = (plan or {}).get("anoint")
    if not oil or oil.get("existing"):
        return False
    try:
        return str(oil.get("node_id")) in target_nodes(s.get("xml"))
    except (ET.ParseError, ValueError):
        return False


def shortlist(s, seed, cash):
    from p2f_procurement_expert import _parse_offense_mods

    profile = s["profile"]
    used = set(map(str, seed["node_ids"])) | set(map(str, s["tree_context"].get("current", [])))
    used.update(target_nodes(s.get("xml")))
    for group in s["tree_context"].get("weapon_sets", {}).values():
        used.update(map(str, group))
    used.update(map(str, ((s.get("final_tree") or {}).get("plan") or {}).get("node_ids", [])))
    rows = []
    for r in catalogue():
        if str(r["node_id"]) in used:
            continue
        q = quote(r, s["oil_market"])
        if not q or q["cost"] > cash:
            continue
        stats = r["stats"]
        offense, _ = _parse_offense_mods(stats, profile)
        text = " ".join(stats)
        defence = sum(
            int(val) for val in re.findall(r"(?:护甲|闪避值|能量护盾|格挡几率|生命上限)提高\s*(\d+)%", text)
        )
        defence += sum(int(val) for val in re.findall(r"\+(\d+)\s*(?:生命上限|最大生命)", text))
        if not offense and not defence:
            continue
        rows.append((offense, defence, q))
    result = {}
    for axis in (0, 1):
        for economical in (False, True):
            ranking = sorted(
                (v for v in rows if v[axis] > 0),
                key=lambda v: v[axis] / (v[2]["cost"] ** 0.45 if economical else 1),
                reverse=True,
            )
            for _, _, q in ranking[:3]:
                result[q["slug"]] = q
    return sorted(result.values(), key=lambda v: v["cost"])


def compete(s, base, add_bonus):
    """Reserve a few different oil budgets, re-solve gear, compare full kits in one Lua batch."""
    import p2f_tree_optimizer as tree

    seed = s.get("tree_context", {}).get("seed") or {}
    index = next((i for i, b in enumerate(s["bundles"]) if b["slot"] == "项链"), None)
    if index is None:
        return base
    opts = s["bundles"][index]["options"]
    permitted = {k for k, o in opts.items() if eligible(o)}
    lock = s["bundles"][index]["lock"]
    if s.get("goal") in ("cost","value") or not s.get("allow_anoint", True):
        return base
    if base.get("changes") or base.get("extra") or base.get("res_gaps") or base.get("deferred"):
        return base
    if not permitted or (lock is not None and lock not in permitted):
        base["oil_note"] = "保留已有附魔，或项链状态不适合新增涂油。"
        return base
    if not seed.get("node_ids") or not s.get("xml"):
        base["oil_note"] = "缺少预算天赋树或 PoB 档案，未计入涂油。"
        return base
    if "oil_market" not in s:
        s["oil_market"] = prices()
    cash = s["budget"] - spent(s) if s["budget"] is not None else math.inf
    oils = shortlist(s, seed, cash)
    if not oils:
        base["oil_note"] = "缺少完整材料报价或预算内没有匹配的涂油。"
        return base

    def template(p):
        xml = tree.locked_xml(dict(s, current=p))
        return tree.variant(xml, set(map(str, seed["node_ids"])), set(), attributes.layout(seed, p))

    main = template(base)
    scenarios = [{"id": "base", "xml": main}]
    candidates = []
    # Keep a viable entry price in each band and enforce actual total after socketables.
    width = max(1, math.ceil(len(oils) / 3))
    for start in range(0, len(oils), width):
        group = oils[start : start + width]
        reserve = group[0]["cost"]
        reduced = dict(
            s, oil_amulets=permitted, budget=s["budget"] - reserve if s["budget"] is not None else None
        )
        plan = solve(reduced)
        if (
            not plan
            or plan["deferred"]
            or plan["res_gaps"]
            or plan["removed_rune_lines"]
            or not eligible(opts[plan["ids"][index]])
        ):
            continue
        if s["budget"] is not None:
            group = [oil for oil in group if oil["cost"] + plan["total"] <= s["budget"]]
            if not group:
                continue
            reduced["budget"] = s["budget"] - group[-1]["cost"]
        add_bonus(reduced, plan)
        xml = template(plan)
        control = "control" + str(start)
        scenarios.append({"id": control, "xml": xml})
        for oil in group:
            key = "oil" + str(len(candidates))
            scenarios.append({"id": key, "xml": xml, "custom_mods": line(oil)})
            candidates.append((key, control, oil, plan))
    if not candidates:
        base["oil_note"] = "在穿戴、已购和预算约束下未选用涂油。"
        return base
    result = evidence.batch(main, scenarios, timeout_sec=24)
    batch = result.get("batch") or {}
    ref = batch.get("base") or {}
    fields = ("dps_after", "ehp_after")
    if not result.get("ok") or not all((ref.get(k) or 0) > 0 for k in fields):
        base["oil_note"] = "PoB 未返回可比数据，保留无新增涂油方案。"
        return base
    attack = {"offense": 0.8, "defense": 0.2}.get(s.get("goal"), 0.5)
    best = (0, -base["total"])
    winner = base
    for key, control, oil, plan in candidates:
        row = batch.get(key) or {}
        before = batch.get(control) or {}
        if any(v.get("main_skill") != ref.get("main_skill") for v in (row, before)):
            continue
        if not all((v.get(k) or 0) > 0 for v in (row, before) for k in fields):
            continue
        d, e = [row[k] / ref[k] - 1 for k in fields]
        direct = [row[k] / before[k] - 1 for k in fields]
        if (
            attack * direct[0] + (1 - attack) * direct[1] <= 0
            or (attack > 0.5 and e < 0)
            or (attack < 0.5 and d < 0)
        ):
            continue
        total = plan["total"] + oil["cost"]
        if s["budget"] is not None and total > s["budget"]:
            continue
        rank = (round(attack * d + (1 - attack) * e, 6), -total)
        if rank > best and rank[0] > 0:
            best = rank
            winner = dict(
                plan,
                total=total,
                anoint=dict(
                    oil,
                    dps=round(d * 100, 2),
                    ehp=round(e * 100, 2),
                    direct_dps=round(direct[0] * 100, 2),
                    direct_ehp=round(direct[1] * 100, 2),
                ),
            )
    winner["oil_note"] = f"PoB 比较 {len(candidates)} 个涂油候选与不新增涂油方案。"
    return winner
