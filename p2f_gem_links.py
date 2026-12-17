"""One canonical active-to-support relation, with a derived reverse index."""

import re
from collections import defaultdict

TOOL = {
    "type": "function",
    "function": {
        "name": "check_support_compatibility",
        "description": "核查技能与辅助能否连接。给辅助族名可逐阶核实。不能以显示标签、推荐列表或截断结果判定不兼容。",
        "parameters": {
            "type": "object",
            "properties": {
                "skill": {"type": "string", "description": "技能中文名、英文名或 slug"},
                "support": {"type": "string", "description": "辅助中文名、英文名或 slug，可不带阶级"},
            },
            "required": ["skill", "support"],
        },
    },
}


def rebuild_reverse(rows):
    # Retain references to skills outside the local catalogue. For local skills
    # the active page is canonical, so a removed link cannot survive in reverse.
    local = {row["slug"] for row in rows if row.get("supported_by") or row.get("support_index_verified")}
    reverse = defaultdict(list)
    for row in rows:
        for support in dict.fromkeys(row.get("supported_by", [])):
            reverse[support].append(row["slug"])
    for row in rows:
        existing = row.get("supported_gems", [])
        if existing or row["slug"] in reverse:
            row["supported_gems"] = list(
                dict.fromkeys(reverse[row["slug"]] + [s for s in existing if s not in local])
            )
    return rows


def norm(name):
    value = re.sub(r"[\s_]+", " ", str(name).strip()).casefold()
    return "摧垮架势" if value == "催垮架势" else value


def names(row):
    return [
        norm(x)
        for x in (row["slug"], row.get("name"), row.get("english_name"), *row.get("aliases", []))
        if x
    ]


def check(db, skill="", support=""):
    targets = [r for r in db.skills if norm(skill) in names(r)]
    if len(targets) != 1:
        return {"status": "未确认", "reason": "请指定唯一的技能名称或 slug"}
    active = targets[0]
    q = norm(support)
    matches = [
        r
        for r in db.skills
        if (r.get("category") == "辅助宝石" or r.get("supported_gems"))
        and any(q == n or q == re.sub(r" (?:i{1,3}|iv|v)$", "", n) for n in names(r))
    ]
    if not matches:
        return {"status": "未确认", "reason": "未找到辅助，请核对名称和阶级"}
    listed = set(active.get("supported_by", []))
    recommended = {g["slug"] for tier in active.get("recommended_supports", []) for g in tier["gems"]}
    results = []
    for r in sorted(matches, key=lambda x: x["slug"]):
        forward = r["slug"] in listed
        reverse = active["slug"] in r.get("supported_gems", [])
        rec = r["slug"] in recommended
        if forward and reverse:
            status = "可辅助"
        elif forward or reverse or rec:
            status = "来源不一致，需实测"
        else:
            status = "兼容表未列出，需实测"
        results.append(
            dict(
                name=r["name"],
                slug=r["slug"],
                status=status,
                listed=forward,
                reverse=reverse,
                recommended=rec,
                effects=r.get("explicit_mods", []),
            )
        )
    return dict(
        skill=active["name"],
        active_types=active.get("active_types"),
        source=active.get("url"),
        results=results,
        note="反向索引来自同一兼容表。兼容不保证收益，需另核实生效条件、同族限制与资源。",
    )
