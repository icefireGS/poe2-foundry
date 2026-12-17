"""Shared procurement preferences and scoring for P2F."""

GOALS = {
    "auto": "专家建议",
    "balanced": "均衡",
    "offense": "输出优先",
    "defense": "生存优先",
    "cost": "最低成本",
    "value": "性价比",
}
GOAL_PARAM = {
    "type": "string",
    "enum": list(GOALS),
    "description": "仅当用户明确要求时指定。输出优先 offense，生存优先 defense，最低成本 cost，性价比 value，均衡 balanced，自动 auto。",
}
EXPERT_PARAM = {
    "type": "string",
    "enum": ["balanced", "offense", "defense", "cost", "value"],
    "description": "根据当前构筑和角色短板建议采购方向，用户指定的方向优先。",
}


def validate_goal(goal):
    if not isinstance(goal, str) or goal not in GOALS:
        raise ValueError("采购方向无效")
    return goal


def resolve_goal(request, expert):
    if validate_goal(request) != "auto":
        return request, "用户指定"
    if expert in ("balanced", "offense", "defense", "cost", "value"):
        return expert, "专家建议"
    return "balanced", "默认"


def utility(o, goal):
    """Use the BD-specific component scores, retaining the original score for rolls and mechanics."""
    quality = float(o.get("quality", 0))
    if goal not in ("offense", "defense") or "offense_score" not in o or "defense_score" not in o:
        return quality
    attack = 0.8 if goal == "offense" else 0.2
    components = attack * o["offense_score"] + (1 - attack) * o["defense_score"]
    delta = attack * o.get("pob_net_dps_pct", 0) + (1 - attack) * o.get("pob_net_ehp_pct", 0)
    return 0.30 * o.get("pre_pob_quality", quality) + 0.70 * components + max(-20, min(30, delta * 2))
