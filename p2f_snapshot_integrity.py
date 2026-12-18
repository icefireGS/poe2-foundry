"""Check WeGame allocations before building a PoB or pricing a replacement."""
import re

import p2f_weapon_sets as ws


def allocations(tree):
    if not isinstance(tree, dict):
        return [], {}, True
    base = tree.get("hashes")
    sets = tree.get("specialisations") or {}
    if not isinstance(base, list) or not isinstance(sets, dict):
        return [], {}, True
    groups = {}
    invalid = False
    for name, values in [("base", base)] + [(f"set{i}", sets.get(f"set{i}", [])) for i in (1, 2, 3)]:
        if not isinstance(values, list):
            invalid = True
            continue
        ids = list(dict.fromkeys(str(x) for x in values if str(x).isascii() and str(x).isdigit() and len(str(x)) <= 10 and int(x) > 0))
        invalid |= len(ids) != len(values)
        if ids:
            groups[name] = ids
    base = groups.pop("base", [])
    return list(dict.fromkeys(base + [x for group in groups.values() for x in group])), groups, invalid


def audit(level, tree):
    ids, groups, malformed = allocations(tree)
    overrides = (tree.get("skill_overrides") or {}) if isinstance(tree, dict) else {}
    malformed |= not isinstance(overrides, dict)
    orphan = sorted(set(map(str, overrides)) - set(ids)) if isinstance(overrides, dict) else []
    # Deliberately conservative anomaly threshold, not a claim about quest points.
    level = int(level or 0)
    sparse = level >= 60 and 4 * len(ids) < 3 * level
    issues = []
    if malformed or orphan or (level > 1 and not ids):
        issues.append("天赋数据格式异常或存在未分配的覆盖节点")
    if sparse:
        issues.append(f"{level} 级仅返回 {len(ids)} 个不同天赋节点，可能漏传或尚未分配")
    return dict(count=len(ids), set_counts={k:len(v) for k,v in groups.items()},
                orphan_overrides=orphan, blocked=bool(issues), issues=issues)


def recover(post, request, role, initial, *, evidence=None):
    """Retry the same share only. Never union trees across API reads or levels."""
    initial = initial if isinstance(initial, dict) else {}
    level = role.get("level")
    first = audit(level, initial)
    if not first["blocked"]:
        return initial, first
    base = {k:v for k,v in request.items() if k != "role_id"}
    for attempt in range(1, 3):
        first["retries"] = attempt
        try:
            candidate = post("GetTalentTree", request).get("talent_tree") or {}
            result = audit(level, candidate)
            if result["blocked"]:
                continue
            current = post("GetRoleInfo", base).get("role") or {}
            if any(current.get(k) != role.get(k) for k in ("role_id","level","class_name","league","league_id")):
                first["issues"].append("复查期间角色或等级改变，请重新同步整份角色档案")
                break
            if not set(allocations(initial)[0]).issubset(allocations(candidate)[0]):
                first["issues"].append("两次天赋分配不一致，请重新同步")
                break
            if evidence:
                for endpoint, field, expected in evidence:
                    if expected and post(endpoint, request).get(field) != expected:
                        first["issues"].append("复查期间角色面板、装备或技能发生变化，请重新同步整份角色档案")
                        return initial, first
            return candidate, dict(result, retries=attempt, recovered_from=first["count"])
        except (ValueError, TypeError, OSError, RuntimeError, AttributeError):
            continue
    return initial, first


def status(frame):
    saved = frame.get("snapshot_integrity") or {}
    passive = frame.get("passive_tree") or {}
    if saved.get("blocked"):
        return saved
    if ("node_ids" not in passive and not (frame.get("raw") or {}).get("passives")
            and frame.get("source_type") != "wegame_cn_share" and not saved):
        return saved
    tree = (frame.get("raw") or {}).get("passives")
    level = (frame.get("overview") or {}).get("level")
    normalized = audit(level, {"hashes": passive.get("node_ids") or []})
    if normalized["blocked"]:
        return normalized
    if tree is None:
        return saved or normalized
    result = audit(level, tree)
    ids, sets, _ = allocations(tree)
    parsed_sets = passive.get("weapon_set_nodes") or {}
    if (set(ids) != set(map(str, passive.get("node_ids") or [])) or
            {k:set(v) for k,v in sets.items()} != {k:set(map(str,v)) for k,v in parsed_sets.items() if v}):
        result["blocked"] = True
        result["issues"].append("原始与解析后天赋节点不一致")
    return result if result["blocked"] else saved or result


def require(info):
    if info.get("blocked"):
        raise ValueError("国服快照待复核：" + "；".join(info["issues"]) + "。请重新同步后再计算或采购。")


def grants(items, groups, raw, strip):
    """Resolve grants before anonymisation removes instance IDs. Never guess between identical sources."""
    lookup = {}
    for item in items:
        if not isinstance(item, dict) or not item.get("slot"):
            continue
        index = item.get("raw_index", 0)
        if not isinstance(index, int) or not 1 <= index <= len(raw.get("equipment") or []):
            continue
        granted = []
        equipment = raw["equipment"][index-1]
        if not isinstance(equipment, dict):
            continue
        for entry in equipment.get("grantedSkills") or []:
            if not isinstance(entry, dict):
                continue
            for value in entry.get("values") or []:
                if not isinstance(value, list) or not value:
                    continue
                found = re.fullmatch(r"等级\s*(\d+)\s+(.+)", strip(str(value[0])).strip())
                if found:
                    level, name = found.groups()
                    granted.append(dict(main=name,level=level))
                    lookup.setdefault((name,level), []).append(ws.canonical(item["slot"]))
        if granted:
            item["granted_skills"] = granted
    for group, skill in zip(groups, raw.get("skills") or []):
        if (not isinstance(skill, dict) or skill.get("id") or group.get("granted_by")
                or group.get("independent_gem") or not group.get("main")
                or group["main"] != strip(skill.get("baseType") or skill.get("typeLine") or "")):
            continue
        slots = lookup.get((group["main"], str(group.get("level"))), [])
        if len(slots) == 1:
            group["granted_by"] = slots[0]
            if n := ws.hand_set(slots[0]):
                group["weapon_sets"] = [n]
