"""Codex read-only CN Trade2 searches. Never pass the user's credentials to the client."""
import math
import re
import time
import urllib.parse
import urllib.request

BASE = "https://poe.game.qq.com"
CATEGORIES = ("jewel", "accessory.ring", "accessory.amulet", "accessory.belt", "armour.helmet",
              "armour.chest", "armour.gloves", "armour.boots", "armour.shield", "weapon")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def trade(path, body=None):
    import p2f_procurement_expert as pe
    import p2f_shopping_list as sl

    cn = sl._load_vault_config().get("poe_cn", {})
    if not cn.get("cookie") or not cn.get("league") or cn.get("base_url", "").rstrip("/") != BASE:
        raise ValueError("请在 P2F 设置中心配置国服市集和赛季。")
    league = urllib.parse.quote(cn["league"], safe="")
    path = path.replace("{league}", league)
    headers = {"Cookie": cn["cookie"], "Accept": "application/json", "Content-Type": "application/json",
               "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
               "Referer": BASE + "/trade2/search/poe2"}
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    data = pe._trade2_http_json(op, BASE + "/api/trade2/" + path, headers, body=body, max_retries=1)
    if not isinstance(data, dict) or "result" not in data:
        raise ValueError("市集未返回有效结果，请核对登录和限流状态。等待秒数 %s" % pe.market_cooldown(BASE))
    return league, data


def stats(keyword):
    if not keyword.strip():
        raise ValueError("请填写词缀关键词")
    _, data = trade("data/stats")
    rows = [{"id": r["id"], "text": r["text"]} for group in data["result"] for r in group["entries"]
            if all(word in r.get("text", "") for word in keyword.split())]
    return {"count": len(rows), "stats": rows[:60]}


def payload(category, filters, base="", level=None):
    if category not in CATEGORIES or not isinstance(filters, list) or len(filters) > 12:
        raise ValueError("无效的市集类别或词缀数量")
    if not filters and not base.strip():
        raise ValueError("请指定底材或词缀")
    terms = []
    for item in filters:
        if not re.fullmatch(r"(explicit|implicit|pseudo|rune|enchant|fractured)\.[\w]+", item["id"]):
            raise ValueError("请使用市集词缀 ID")
        value = {k: item[k] for k in ("min", "max") if k in item}
        if any(type(v) not in (int, float) or not math.isfinite(v) for v in value.values()):
            raise ValueError("词缀上下限必须是数字")
        terms.append(dict(id=item["id"], value=value))
    groups = {"type_filters": {"filters": {"category": {"option": category}}},
              "trade_filters": {"filters": {"collapse": {"option": "true"}}}}
    if level is not None:
        if type(level) is not int or not 1 <= level <= 100:
            raise ValueError("等级范围 1 到 100")
        groups["req_filters"] = {"filters": {"lvl": {"max": level}}}
    query = dict(status={"option": "any"}, filters=groups, stats=[dict(type="and", filters=terms)])
    if base:
        query["type"] = base
    return dict(query=query, sort={"price": "asc"})


def search(**args):
    league, data = trade("search/poe2/{league}", payload(**args))
    key = urllib.parse.quote(data["id"], safe="")
    out = dict(total=data["total"], url=f"{BASE}/trade2/search/poe2/{league}/{key}", listings=[])
    ids = ",".join(urllib.parse.quote(i, safe="") for i in data["result"][:10])
    if not ids:
        return out
    time.sleep(1.1)
    _, page = trade(f"fetch/{ids}?query={key}&realm=poe2")
    for row in page["result"]:
        if not row:
            continue
        item = row["item"]
        price = row["listing"].get("price") or {}
        mods = {}
        for field in ("implicitMods", "explicitMods", "runeMods", "enchantMods", "fracturedMods"):
            lines = [m.get("description", "") if isinstance(m, dict) else m for m in item.get(field) or []]
            if lines:
                mods[field] = [re.sub(r"\[[^\]|]+\|([^\]]+)\]", r"\1", line) for line in lines]
        out["listings"].append(dict(name=item.get("name"), base=item.get("typeLine"), mods=mods,
                                    corrupted=bool(item.get("corrupted")), properties=item.get("properties"),
                                    requirements=item.get("requirements"), amount=price.get("amount"),
                                    currency=price.get("currency")))
    return out
