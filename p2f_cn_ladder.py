"""Read 52BD's public WeGame aggregate. No player identifiers or build inference."""
import datetime as dt
import json
import re
import threading
import time
import urllib.request
import uuid

from p2f_paths import LOCAL

URL = "https://52bd.com/poe2/ladder"
CACHE = LOCAL / "cn-ladder.json"
LOCK = threading.Lock()
RULE = ("国服普通天梯抽样，按上报伤害最高的可识别技能归类。"
        "未匹配不代表无人使用。不能推断玩家等级、装备、伤害类型、精魂、价格或采购要求。")


def count(n):
    if type(n) is not int or n < 0:
        raise ValueError("invalid count")
    return n


def label(s):
    if not isinstance(s, str) or not re.fullmatch(r"[一-鿿A-Za-z0-9 ·：:（）()'’、-]{1,64}", s):
        raise ValueError("invalid label")
    return s


def parse(page):
    match = re.search(r'"routes/\$game\.ladder"\s*:\s*(?=\{)', page)
    if not match:
        raise ValueError("ladder unavailable")
    route, _ = json.JSONDecoder().raw_decode(page, match.end())
    data = route["ladder"]
    if (route.get("failed") or route.get("closed") or route["game"] != "poe2"
            or data["available"] is not True or data["realm"] != "cn"
            or data["source"] != "wegame" or data["mode"] != "softcore"
            or data["dataLevel"] != "rank_sample"):
        raise ValueError("wrong ladder")
    total, mapped = count(data["characterTotal"]), count(data["skillsMapped"])
    rows = {}
    for a in data["ascendancies"]:
        name = label(a["name"])
        n = count(a["characterCount"])
        skills = {label(s["name"]): count(s["characterCount"]) for s in a["skills"]}
        if name in rows or len(skills) != len(a["skills"]) or sum(skills.values()) > n:
            raise ValueError("inconsistent class")
        rows[name] = {"total": n, "skills": skills}
    if (not total or sum(a["total"] for a in rows.values()) != total
            or sum(sum(a["skills"].values()) for a in rows.values()) != mapped):
        raise ValueError("inconsistent totals")
    return dict(league=label(data["leagueName"]), captured=dt.date.fromisoformat(data["capturedOn"]).isoformat(),
                total=total, mapped=mapped, rows=rows)


def snapshot():
    with LOCK:
        try:
            cached = json.loads(CACHE.read_bytes())
            if 0 <= time.time() - CACHE.stat().st_mtime < 43200:
                return cached, False
        except (OSError, ValueError):
            cached = None
        try:
            with urllib.request.urlopen(URL, timeout=10) as response:
                data = parse(response.read(2_000_000).decode("utf8"))
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return cached, True
        temp = CACHE.with_suffix("." + uuid.uuid4().hex)
        try:
            CACHE.parent.mkdir(parents=True, exist_ok=True)
            temp.write_text(json.dumps(data, ensure_ascii=False), "utf8")
            temp.replace(CACHE)
        except OSError:
            pass
        return data, False


def lookup(skill="", ascendancy=""):
    data, fallback = snapshot()
    if not data:
        return {"source": URL, "error": "国服天梯统计暂不可用"}
    result = {k: data[k] for k in ("league", "captured", "total", "mapped")}
    matches = []
    for name, row in data["rows"].items():
        if ascendancy and ascendancy != name:
            continue
        skills = row["skills"]
        if skill and skill not in skills:
            continue
        top = sorted(skills.items(), key=lambda pair: -pair[1])
        matches.append(dict(ascendancy=name, total=row["total"], mapped=sum(skills.values()),
                            skills={skill: skills[skill]} if skill else dict(top if ascendancy else top[:3])))
    return dict(result, source=URL, rule=RULE, refresh_failed=fallback, matches=matches)
