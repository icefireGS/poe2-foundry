"""Character-independent Trade2 weapon comparisons, also used by budget orders."""

import json
import math
import re
import threading
from functools import lru_cache
from pathlib import Path

CATEGORIES = dict(
    匕首="dagger",
    单手剑="onesword",
    双手剑="twosword",
    单手斧="oneaxe",
    双手斧="twoaxe",
    单手锤="onemace",
    双手锤="twomace",
    战矛="spear",
    连枷="flail",
    节杖="warstaff",
    弓类="bow",
    战弩="crossbow",
    爪类="claw",
    魔符="talisman",
    陷阱="trap",
)
METRICS = {"pdps": "物理", "edps": "元素", "dps": "总"}
PARAM = dict(
    type="object",
    additionalProperties=False,
    required=["category", "metric", "minimum", "level"],
    properties=dict(
        category=dict(type="string", enum=list(CATEGORIES)),
        base=dict(type="string", description="指定底材时填中文全名，否则留空"),
        metric=dict(type="string", enum=list(METRICS), description="pdps 物理，edps 元素，dps 总伤害"),
        minimum=dict(
            type="number", minimum=0, description="武器当前 DPS 下限，含等号。要超过 280.88 请填 280.89"
        ),
        level=dict(type="integer", minimum=1, maximum=100, description="角色需求等级上限"),
        budget_d=dict(type="number", minimum=0, description="单件神圣石上限，0 不限。与 budget_e 二选一"),
        budget_e=dict(
            type="number", minimum=0, description="单件崇高石等价预算，0 不限。按预算自动分档，保留所有币种"
        ),
    ),
)
TOOL = "compare_market_weapons"
SCHEMA = {
    "type": "function",
    "function": dict(
        name=TOOL,
        description="只读查国服武器挂单，按当前面板 DPS 与报价评选性价比。单件测试、比价和找更高 DPS 武器用此工具，不读取角色或修改采购单。",
        parameters=PARAM,
    ),
}
LOCK = threading.Lock()


@lru_cache(maxsize=1)
def bases():
    result = {}
    path = Path(__file__).resolve().parent / "output/bases/poe2_bases.jsonl"
    for line in path.read_text(encoding="utf8").splitlines():
        row = json.loads(line)
        if row.get("category") in CATEGORIES:
            for key in ("name", "name_en"):
                if row.get(key):
                    result[row[key]] = (row["category"], row["name"])
    return result


def validate(spec):
    if not isinstance(spec, dict) or spec.keys() - PARAM["properties"].keys():
        raise ValueError("请检查武器比价参数。")
    cat = spec.get("category")
    level = spec.get("level")
    if (
        not isinstance(cat, str)
        or not isinstance(spec.get("metric"), str)
        or cat not in CATEGORIES
        or spec.get("metric") not in METRICS
        or type(level) != int
        or not 1 <= level <= 100
    ):
        raise ValueError("请选择武器类别、DPS 类型和 1–100 级的需求上限。")
    if spec.get("budget_e") and spec.get("budget_d"):
        raise ValueError("预算请选择 E 或 D 一种单位。")
    for v in (spec.get("minimum"), spec.get("budget_d", 0), spec.get("budget_e", 0)):
        if type(v) not in (int, float) or not 0 <= v <= 100000:
            raise ValueError("请检查 DPS 下限和预算。")
    base = str(spec.get("base") or "").strip()
    if base and bases().get(base, ("",))[0] != cat:
        raise ValueError("底材与武器类型不匹配，或底材未收录。")
    return dict(spec, base=bases()[base][1] if base else "")


def panel(properties):
    # Trade2 extended.pdps can include unpurchased quality. Read every displayed roll.
    dmg = {"pdps": 0, "edps": 0, "chaos": 0}
    aps = crit = 0
    for p in properties or []:
        if isinstance(p, str):
            pair = re.split("[:：]", p, maxsplit=1)
            if len(pair) != 2:
                continue
            p = {"name": pair[0], "values": [[pair[1]]]}
        if not isinstance(p, dict):
            continue
        name = re.sub(r"\[(?:[^|\]]+\|)?([^\]]+)\]", r"\1", p.get("name") or "").lower()
        code = p.get("type")
        for pair in p.get("values") or []:
            if not isinstance(pair, (tuple, list)) or not pair:
                continue
            text = str(pair[0])
            if code in (12, 13) or re.search(
                "每秒攻击次数|attacks per second|暴击率|critical hit chance", name
            ):
                match = re.search(r"\d+(?:\.\d+)?", text)
                if match:
                    if code == 13 or "每秒" in name or "attacks per second" in name:
                        aps = float(match[0])
                    else:
                        crit = float(match[0])
                continue
            if code == 9 or re.search("物理伤害|physical damage", name):
                k = "pdps"
            elif code == 11 or re.search("混沌伤害|chaos damage", name):
                k = "chaos"
            elif code == 10 or re.search(
                "(元素|火焰|冰霜|闪电)伤害|(elemental|fire|cold|lightning) damage", name
            ):
                k = "edps"
            else:
                continue
            for lo, hi in re.findall(r"(\d+(?:\.\d+)?)\s*[-–—~至]\s*(\d+(?:\.\d+)?)", text):
                dmg[k] += (float(lo) + float(hi)) / 2
    if not aps or not sum(dmg.values()):
        return {}
    dmg["dps"] = sum(dmg.values())
    return dict(
        {k: math.floor(v * aps * 100 + 0.50000001) / 100 for k, v in dmg.items()}, aps=aps, crit=crit
    )


def eligible(o, spec):
    weapon = o.get("weapon") or panel(o.get("props"))
    category, base = bases().get(
        o.get("live_base_type") or (o.get("live_reqs") or {}).get("base_type"), ("", "")
    )
    level = (o.get("live_reqs") or {}).get("req_level")
    return (
        category == spec["category"]
        and (not spec["base"] or base == spec["base"])
        and level is not None
        and 0 <= level <= spec["level"]
        and weapon.get(spec["metric"], 0) > 0
        and weapon[spec["metric"]] >= spec["minimum"]
    )


def pob_choice(plans, goal, budget=None, *, premium_cash=0, comparison=None):
    before = plans[0]["pob"].get("before") or {}
    skill = before.get("main_skill")
    if not skill or not before.get("dps_after") or not before.get("ehp_after"):
        return plans[0]
    from p2f_purchase_evidence import tradeoffs
    ranked = []
    for p in plans:
        after = p["pob"].get("after") or {}
        if after.get("main_skill") != skill or not after.get("dps_after") or not after.get("ehp_after"):
            continue
        d = after["dps_after"] / before["dps_after"]
        e = after["ehp_after"] / before["ehp_after"]
        if goal == "offense" and e < 1 or goal == "defense" and d < 1:
            continue
        if budget:
            from p2f_purchase_evidence import net
            # Paid locks are sunk costs. Only compare the extra spend to remaining funds.
            cost=max(0,p["total"]-(budget-premium_cash)) if premium_cash else p["total"]
            value = 1 + net(100*(d-1), 100*(e-1), cost, {"goal": goal, "budget": premium_cash or budget}) / 100
        else:
            value = {"offense": d, "defense": e, "balanced": d * e}[goal]
        # When a net upgrade preserves both axes, prevent any direction from
        # preferring a larger one-sided trade-off. A zero-gain keep is not a win.
        strict = min(d,e) >= 1 and value > 1
        # A requested item counts as a small preference, never bypassing the protection checks.
        value *= 1 + 0.02 * p.get("preference_hits", 0)
        risks = tradeoffs(before, after)
        # When only proposed repairs remain, prefer fewer losses and smaller
        # regressions before competing on upside. A keep is always a safe option.
        loss = max(0, 1-d) + max(0, 1-e)
        ranked.append((not risks, strict, -len(risks), -loss if risks else 0,
                       value, p.get("utility_score", 0), -p["total"], p))
    if ranked and premium_cash:
        from p2f_premium import marginal
        pick=marginal(ranked,goal,premium_cash)
        leader=max(ranked,key=lambda row:row[:-1])[-1]
        if comparison is not None and pick is not leader:
            from p2f_purchase_evidence import gain
            change=gain(pick["pob"]["after"],leader["pob"]["after"])
            if change:
                comparison.update(extra_ex=(leader["total"]-pick["total"])/10,
                                  dps=round(change[0],3),ehp=round(change[1],3))
        return pick
    return max(ranked, key=lambda v: v[:-1])[-1] if ranked else plans[0]


def score(o, spec, goal):
    from p2f_purchase_goals import utility

    ordinary = utility(o, goal)
    if not spec:
        return ordinary
    if not eligible(o, spec):
        return 0
    normalized = 100 * o["weapon"][spec["metric"]] / (spec["minimum"] or 300)
    if goal == "value":
        return normalized
    share = {"offense": 0.8, "defense": 0.2}.get(goal, 0.5)
    return share * normalized + (1 - share) * ordinary


def payload(spec, sort, minimum):
    filters = dict(
        type_filters=dict(filters=dict(category=dict(option="weapon." + CATEGORIES[spec["category"]]))),
        req_filters=dict(filters=dict(lvl={"max": spec["level"]})),
        equipment_filters=dict(filters={spec["metric"]: {"min": minimum}}),
    )
    q = dict(status={"option": "any"}, filters=filters)
    if spec["base"]:
        q["type"] = spec["base"]
    return dict(query=q, sort={sort: "asc" if sort == "price" else "desc"})


def rank(options, metric):
    # A cheaper but weaker weapon may still win. Do not prune the original solver pool.
    ordered = sorted(options, key=lambda o: (o["price_ex"], -o["weapon"][metric], o["listing_id"]))
    frontier = []
    for o in ordered:
        if not frontier or o["weapon"][metric] > frontier[-1]["weapon"][metric]:
            frontier.append(o)
    return sorted(frontier, key=lambda o: (-o["weapon"][metric] / o["price_ex"], o["price_ex"]))


def budget_bands(cap):
    # Trade2's price without a currency option is expressed in exalted equivalents.
    # Adjacent inclusive endpoints deliberately overlap. The pool deduplicates listing IDs.
    if cap <= 0:
        return []
    thresholds = sorted({x for x in (round(cap * 0.1, 2), round(cap * 0.4, 2)) if 1 <= x < cap})
    points = [0, *thresholds, cap]
    return [dict(min=lo, max=hi) for lo, hi in zip(points, points[1:])]


def scan(spec, *, entry=None, profile=None, modifiers=None, market=None, remaining_ex=None):
    import p2f_procurement_expert as pe
    import p2f_shopping_list as sl

    spec = validate(spec)
    cfg = sl._load_vault_config().get("poe_cn") or {}
    cookie = str(cfg.get("cookie") or "").strip()
    if not cookie or "在这里填入" in cookie:
        raise ValueError("需配置国服市集登录信息。")
    if market is None:
        rates = sl._build_currency_rates(sl._load_intel_economy(auto_refresh=False))
        market = (cfg.get("league") or "瓦尔克拉斯征服者", rates, float(rates["divine"]))
    league, rates, div = market
    if cfg.get("league") and cfg["league"] != league:
        raise ValueError("市集赛季已改变，请重新建单。")
    metric = spec["metric"]
    market_order = entry is not None
    entry = entry or dict(slot="主手武器", name=spec["category"], rarity="rare")
    low = spec["minimum"]
    item_cap = spec.get("budget_e") or spec.get("budget_d", 0) * div or None
    cap = item_cap
    if remaining_ex is not None:
        cap = max(0, remaining_ex) if cap is None else max(0, min(remaining_ex, cap))
    # A cross-currency cheapest page also covers rate differences between Trade2 and P2F.
    # Small markets need no further requests when that page contains every listing.
    if cap is not None:
        requests = [("price", low, None)]
        requests.extend((metric, low, band) for band in budget_bands(cap))
    else:
        requests = [(metric, low, None), ("price", low, None)]
    if market_order and profile and (cap is None or cap>0):
        weights = profile.get("stat_weights") or {}
        axis_limit = 4 if profile.get("search_depth") == "high" else 2
        axes = {"pdps": ("inc_phys","flat_phys"), "edps": ("flat_fire","flat_cold","flat_light","inc_ele_atk"),
                "aps": ("attack_speed",), "crit": ("crit_chance","crit_multi")}
        scores = {m:max(weights.get(k,0) for k in keys) for m,keys in axes.items() if m!=metric}
        for axis in sorted((k for k,v in scores.items() if v>0),key=scores.get,reverse=True)[:axis_limit]:
            requests.append((axis,low,dict(max=cap) if cap else None))
    samples = []
    pool = {}
    complete = True
    count = 0
    for sort, threshold, price in requests:
        request = payload(spec, sort, threshold)
        if price is not None:
            request["query"]["filters"]["trade_filters"] = {"filters": {"price": price}}
        if market_order:
            request["query"]["filters"]["type_filters"]["filters"]["rarity"] = {"option": "rare"}
        result = pe._fetch_and_pareto_prune(
            request,
            entry,
            str(cfg.get("base_url") or "https://poe.game.qq.com").rstrip("/"),
            league,
            cookie,
            div,
            rates=rates,
            offense_profile=profile,
            req_mods=modifiers,
            char_lvl=spec["level"],
            weapon_scan=True,
        )
        if result.get("total") is None or "预估" in result.get("price_source", ""):
            complete = False
            break
        count = max(count, result["total"])
        previous = len(pool)
        for o in result["listings"]:
            if not o.get("listing_id") or o["price_ex"] <= 0 or not eligible(o, spec):
                continue
            o["price_ex"] = o["price_amount"] * rates[o["price_currency"]]
            if item_cap is not None and o["price_ex"] > item_cap + 1e-8:
                continue
            if not market_order and cap is not None and o["price_ex"] > cap + 1e-8:
                continue
            # For orders keep the cheapest cross-budget alternatives for the existing
            # explicit rescue/extra-budget proposal. The solver enforces the cash ceiling.
            pool[o["listing_id"]] = o
        samples.append(dict(price=price, sort=sort, matched=result["total"], added=len(pool) - previous))
        if (
            price is None
            and threshold == low
            and result["total"] <= 10
            and result["total"] == len(result["listings"])
        ):
            break
        if (
            cap is not None
            and price
            and not price.get("option")
            and result["total"] > 10
            and not any(p and p.get("option") == "exalted" for _, _, p in requests)
        ):
            # Prevent other currencies crowding out E listings in crowded tiers.
            requests.append((metric, low, dict(option="exalted", max=cap)))
        if cap is None and sort == metric and pool:
            top = max(o["weapon"][metric] for o in pool.values())
            if low < top * 0.75:
                requests.append(("price", round(top * 0.75, 2), None))
    return list(pool.values()), dict(
        league=league,
        div=div,
        complete=complete,
        matched=count,
        eligible=len(pool),
        budgetEx=cap,
        samples=samples,
    )


def compare(spec):
    if not LOCK.acquire(blocking=False):
        raise ValueError("已有武器比价在进行中。")
    try:
        rows, info = scan(spec)
    finally:
        LOCK.release()
    metric = spec["metric"]
    ordered = rank(rows, metric)
    info.update(ok=bool(rows), metric=metric, frontier=len(ordered))
    if not ordered:
        return dict(
            info,
            error="已取样挂单没有满足当前面板与预算的武器。"
            if info["complete"]
            else "市集查询失败，请检查登录和限速。",
        )
    winner = ordered[0]
    req = winner["live_reqs"]
    return dict(
        info,
        name=winner["live_display_name"],
        weapon=winner["weapon"],
        requirements={k: req.get("req_" + k) for k in ("level", "str", "dex", "int")},
        amount=winner["price_amount"],
        currency=winner["price_currency"],
        priceEx=winner["price_ex"],
        perDiv=round(winner["weapon"][metric] * info["div"] / winner["price_ex"], 2),
        url=winner.get("exact_trade_url") or winner.get("trade_url"),
    )
