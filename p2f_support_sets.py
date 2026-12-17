"""Generate complete same-size PoB support sets, independent of one-gem DPS deltas."""

from collections import Counter, OrderedDict
from threading import Lock
import copy
from functools import lru_cache
from itertools import combinations, zip_longest, chain
import json
from pathlib import Path
import re
import p2f_weapon_sets as ws
import p2f_pob_calc as pc

LIMIT = 32
DEFAULT_LIMIT = 20
ROOT = Path(__file__).resolve().parent
ARRAY = {"type": "array", "items": {"type": "string"}, "maxItems": 10}
OPTIONS = {
    "support_pool": {
        **ARRAY,
        "description": "技能专用。追加候选辅助（含阶级），与现有辅助等孔搜索，含原组最多32组，按优先级传入。",
    },
    "links": {
        "type": "array",
        "items": ARRAY,
        "maxItems": 31,
        "description": "技能专用。逐套给出完整辅助名称数组，不包含主动技能。与 support_pool 二选一。",
    },
    "max_changes": {
        "type": "integer",
        "minimum": 1,
        "maximum": 10,
        "description": "最多换几颗辅助，默认允许更换所有未锁定辅助。",
    },
    "keep": {**ARRAY, "description": "每组必须保留的原辅助，例如范围扩大 II。"},
}


@lru_cache(maxsize=1)
def families():
    result = {}
    for path in (pc.POB2_DIR / "Data/Skills").glob("sup_*.lua"):
        for part in path.read_text(encoding="utf8").split('skills["')[1:]:
            found = re.search(r"gemFamily\s*=\s*\{([^}]*)\}", part)
            if found:
                result[part.partition('"')[0]] = set(re.findall(r'"([^"]+)"', found[1]))
    return result


@lru_cache(maxsize=1)
def skills():
    with (ROOT / "output/skills/poe2_skills.jsonl").open(encoding="utf8") as f:
        return {
            row["english_name"].casefold(): row for row in map(json.loads, f) if row.get("english_name")
        }


def default_pool(active, used, root):
    db = skills()
    meta = db.get(active.casefold(), {})
    allowed = set(meta.get("supported_by", []))
    recommended = [
        g["slug"] for tier in reversed(meta.get("recommended_supports", [])) for g in tier["gems"]
    ]
    names = ["Rapid Attacks II", "Rapid Casting II", "Concentrated Area"]
    items = root.find("Items")
    if items is not None:
        container = next(
            (x for x in items.findall("ItemSet") if x.get("id") == items.get("activeItemSet", "1")), items
        )
        weapon = next(
            (
                s.get("itemId")
                for s in container.findall("Slot")
                if s.get("name") == "Weapon 1" + ws.SUFFIX[ws.active(items)]
            ),
            None,
        )
        if any(
            x.get("id") == weapon and "Oro's Sacrifice" in (x.text or "") for x in items.findall("Item")
        ):
            names.insert(0, "Fire Attunement")
    if "火焰" in meta.get("tags", ""):
        names.insert(0, "Fire Attunement")
    names.extend([r["english_name"] for slug in recommended for r in db.values() if r.get("slug") == slug])
    import p2f_build_profiles as profiles

    asc = root.find("Build").get("ascendClassName", "")
    matches = profiles.lookup(active, asc)["profiles"] if active and asc else []
    terms = {
        term
        for item in matches
        if not item.get("issues")
        for values in item["slots"].values()
        for term in values
    }
    prefer = {"Rapid Attacks II": "攻击速度", "Rapid Casting II": "施法速度", "Fire Attunement": "火焰点伤"}
    names.sort(key=lambda n: prefer.get(n) not in terms)
    for sample in matches:
        verified = sample.get("measurements", {}).get("skill", {})
        if not sample.get("issues") and verified.get("version") == pc.get_local_pob2_version():
            links = (verified.get("verified") or {}).get("links", [])
            names[:0] = links
    gems = pc.get_pob2_gem_and_skill_index()["gems"]
    picked = []
    seen = set().union(*(families().get(i, set()) for i in used))
    for name in names:
        key = name.casefold()
        rec = gems.get(key, {})
        sid = rec.get("skillId", "")
        fam = families().get(sid, set())
        if (
            not sid.startswith("Support")
            or sid in used
            or db.get(key, {}).get("slug") not in allowed
            or fam & seen
            or name in picked
        ):
            continue
        picked.append(name)
        seen.update(fam)
        if len(picked) == 3:
            break
    return picked


def candidates(original, keep, extras, depth):
    unlocked = [s for s in original if s not in keep]

    def layer(n):
        drops = list(combinations(unlocked, n))
        for offset in range(0, len(drops), 3):
            for add in combinations(extras, n):
                for drop in drops[offset : offset + 3]:
                    yield tuple(s for s in original if s not in drop) + add

    layers = [layer(n) for n in range(1, min(len(unlocked), len(extras), depth) + 1)]
    for group in zip_longest(*layers):
        yield from filter(None, group)


def generate(root, group, select, options, adaptive=False):
    group_el = select(root, group)
    gems = group_el.findall("Gem")
    indices = [
        i
        for i, g in enumerate(gems)
        if g.get("enabled") != "false" and g.get("skillId", "").startswith("Support")
    ]
    original = [gems[i].get("skillId") for i in indices]
    if not original:
        if options:
            raise ValueError("该组没有已启用的辅助位")
        return None
    if len(set(original)) != len(original):
        raise ValueError("原组辅助重复，无法确定换位")
    names = {i: gems[j].get("nameSpec") or i for i, j in zip(original, indices)}
    by_name = {n.casefold(): i for i, n in names.items()}
    index = pc.get_pob2_gem_and_skill_index()["gems"]
    translations = pc._load_skill_cn_to_en()
    extras = {}

    def resolve(name):
        key = translations.get(name.strip(), name.strip()).casefold()
        if key in by_name:
            return by_name[key]
        rec = index.get(key)
        if not rec or not rec["skillId"].startswith("Support"):
            raise ValueError("未识别辅助，请提供含阶级的完整名称：" + name)
        sid = rec["skillId"]
        if sid not in original:
            extras[sid] = rec
            names[sid] = rec["name"]
        return sid

    keep = set(map(resolve, options.get("keep", [])))
    if not keep.issubset(original):
        raise ValueError("只能锁定原连线的辅助")
    depth = options.get("max_changes", len(original))
    if type(depth) is not int or not 1 <= depth <= 10 or len(original) > 10:
        raise ValueError("辅助位及换入数量仅支持1至10")
    sets = [tuple(original)]
    if "links" in options:
        if "support_pool" in options or not 1 <= len(options["links"]) <= 31:
            raise ValueError("请只传1至31组完整连线")
        for link in options["links"]:
            ids = tuple(map(resolve, link))
            if len(ids) != len(original) or len(set(ids)) != len(ids) or not keep.issubset(ids):
                raise ValueError("每组辅助须与原组数量一致、不重复并包含锁定辅助")
            if len(set(ids) - set(original)) > depth:
                raise ValueError("连线超过允许的替换数量")
            sets.append(ids)
    else:
        active = next(
            (
                g.get("nameSpec", "")
                for g in gems
                if g.get("enabled") != "false" and not g.get("skillId", "").startswith("Support")
            ),
            "",
        )
        pool = options.get("support_pool")
        if pool is None:
            pool = default_pool(active, original, root)
        if len(pool) > 10:
            raise ValueError("候选辅助最多10颗")
        for name in pool:
            resolve(name)
        sets = chain(sets, candidates(original, keep, extras, depth))
    plan = {
        "original": original,
        "names": names,
        "keep": [names[i] for i in original if i in keep],
        "cases": {},
        "maxChanges": depth,
        "truncated": False,
        "familyRejected": 0,
    }
    seen = set()
    limit = LIMIT if "links" in options or "support_pool" in options else DEFAULT_LIMIT
    plan["profile"] = profile_key(root, group_el)
    plan["limit"] = LIMIT if adaptive else limit
    if adaptive:
        limit = 96
    for attempt, ids in enumerate(sets):
        if attempt >= 512:
            plan["truncated"] = True
            break
        key = frozenset(ids)
        if key in seen:
            continue
        seen.add(key)
        fams = [f for sid in ids for f in families().get(sid, ())]
        if len(fams) != len(set(fams)) and key != frozenset(original):
            plan["familyRejected"] += 1
            continue
        if len(plan["cases"]) >= limit:
            plan["truncated"] = True
            break
        trial = copy.deepcopy(root)
        target = select(trial, group).findall("Gem")
        replacements = iter(s for s in ids if s not in original)
        actual = []
        for pos, sid in zip(indices, original):
            if sid not in key:
                sid = next(replacements)
                rec = extras[sid]
                gem = target[pos]
                gem.clear()
                gem.attrib.update(
                    nameSpec=rec["name"],
                    level="1",
                    quality="0",
                    enabled="true",
                    gemId=rec["gemId"],
                    skillId=sid,
                    variantId=rec["variantId"],
                )
            actual.append(sid)
        cid = "control" if not plan["cases"] else "set" + str(len(plan["cases"]))
        plan["cases"][cid] = (actual, trial)
    return plan


def summarize(plan, batch, skill, brief, toggled):
    names = plan["names"]
    result = {
        "pool": list(names.values()),
        "keep": plan["keep"],
        "familyRejected": plan["familyRejected"],
        "tested": sum(cid in batch for cid in plan["cases"]),
        "planned": len(plan["cases"]),
        "reviewLimited": plan.get("reviewLimited", False),
        "maxChanges": plan["maxChanges"],
        "truncated": plan["truncated"] or not plan["cases"].keys() <= batch.keys(),
        "note": "仅比较池内等孔完整连线。新增辅助1级0品质。按 CombinedDPS 排，不代表范围、清图、资源续航或机制最优。",
    }
    for prefix in ["", "toggle"] if toggled else [""]:

        def key(cid):
            return "toggle" if prefix and cid == "control" else prefix + cid

        base = batch.get(key("control"), {})
        entries = []
        for cid, (ids, _) in plan["cases"].items():
            r = batch.get(key(cid), {})
            stats = r.get("stats", {})
            if (
                r.get("main_skill") != skill
                or stats.get("CombinedDPS") is None
                or Counter(ids) - Counter(r.get("supports", []))
            ):
                continue
            if (set(plan["original"]) - set(ids)) & set(r.get("supports", [])):
                continue
            delta = stats["CombinedDPS"] - base["stats"]["CombinedDPS"]
            entries.append(
                {
                    "id": cid,
                    "links": [names[s] for s in ids],
                    "replaced": len(set(ids) - set(plan["original"])),
                    "dps": stats["CombinedDPS"],
                    "delta": round(delta, 2),
                    "ehp": stats.get("TotalEHP"),
                    "manaCost": stats.get("ManaCost"),
                    "lifeCost": stats.get("LifeCost"),
                    "issues": brief(stats)["issues"],
                }
            )
        entries.sort(key=lambda x: -x["dps"])
        valid = [x for x in entries if not x["issues"]]
        report = {
            "confirmed": len(entries),
            "noReportedDeficit": len(valid),
            "top": entries[:3],
            "bestWithoutReportedDeficit": valid[0] if valid else None,
        }
        if len(entries) <= 10:
            report["all"] = entries
        result["toggled" if prefix else "current"] = report
    return result


# Only verified, resource-feasible results can influence the next search.

_history = OrderedDict()
_history_lock = Lock()


def profile_key(root, group):
    build = root.find("Build")
    return (
        pc.get_local_pob2_version(),
        build.get("className"),
        build.get("ascendClassName"),
        tuple(
            g.get("skillId") or g.get("nameSpec")
            for g in group.findall("Gem")
            if g.get("enabled") != "false"
        ),
    )


def confirmed(plan, cid, row, skill):
    ids = plan["cases"][cid][0]
    actual = row.get("supports", [])
    return (
        row.get("main_skill") == skill
        and row.get("stats", {}).get("CombinedDPS") is not None
        and not (Counter(ids) - Counter(actual))
        and not (set(plan["original"]) - set(ids)) & set(actual)
    )


def ranked(plan, batch, skill, brief, prefix=""):
    def key(cid):
        return prefix if prefix and cid == "control" else prefix + cid

    valid = [c for c in plan["cases"] if confirmed(plan, c, batch.get(key(c), {}), skill)]

    def score(c):
        stats = batch[key(c)]["stats"]
        return (not brief(stats)["issues"], stats["CombinedDPS"])

    return sorted(valid, key=score, reverse=True)


def refine(plan, remaining, leaders, count):
    """Cross over leading sets, keeping a fifth of the batch for exploration."""
    if count >= len(remaining) or not leaders:
        return remaining[:count]
    ids = {cid: set(v[0]) for cid, v in plan["cases"].items()}
    parents = [ids[c] for c in leaders[:3]]

    def score(c):
        near = [len(ids[c] & p) for p in parents]
        return (max(near), sum(near), near[0])

    ordered = sorted(remaining, key=score, reverse=True)
    explore = max(1, count // 5) if count > 1 else 0
    chosen = ordered[: count - explore]
    for _ in range(explore):
        targets = parents + [ids[x] for x in chosen]
        chosen.append(
            min(
                (c for c in remaining if c not in chosen),
                key=lambda c: max(len(ids[c] & t) for t in targets),
            )
        )
    return chosen


def search(plan, budget, xml, scenes, group, toggle, brief, explicit=False):
    import xml.etree.ElementTree as ET

    cases = plan["cases"]
    left = list(cases)[1:]

    def scene(cid, alt=False):
        root = cases[cid][1]
        return {
            "id": ("toggle" if alt else "") + cid,
            "xml": toggle(root) if alt else ET.tostring(root, encoding="unicode"),
        }

    with _history_lock:
        prior = _history.get(plan["profile"])
    if prior and not explicit:
        left.sort(key=lambda c: frozenset(cases[c][0]) != prior)
    first = len(left) if explicit else min(10, len(left))
    result = budget.run(xml, scenes + [scene(c) for c in left[:first]], main_skill_group=group)
    batch = result["batch"]
    skill = result.get("main_skill")
    if not skill or "control" not in batch:
        raise ValueError("PoB 未完成基准连线")
    left = left[first:]
    count = first + 1
    stale = 0
    reserve = 4 if toggle else 0
    while left and count < plan["limit"] and not budget.stop:
        leaders = ranked(plan, batch, skill, brief)
        size = budget.capacity(min(9, plan["limit"] - count, len(left)), reserve)
        if not size:
            budget.reason = "预留最终复核时间"
            break
        chosen = refine(plan, left, leaders, size)
        update = budget.run(xml, [scene(c) for c in chosen], main_skill_group=group)
        if not update:
            break
        if any(result.get(k) != update.get(k) for k in ("main_skill_group", "main_skill", "stats")):
            raise ValueError("PoB 多轮基线不一致")
        batch.update(update["batch"])
        count += len(chosen)
        left = [c for c in left if c not in chosen]
        top = ranked(plan, batch, skill, brief)
        if leaders and top:
            old, new = (batch[x[0]]["stats"] for x in (leaders, top))
            stale = (
                stale + 1
                if (
                    brief(old)["issues"] == brief(new)["issues"]
                    and new["CombinedDPS"] <= old["CombinedDPS"] * 1.005
                )
                else 0
            )
        if stale >= 2:
            budget.reason = "连续两轮提升不超过0.5%"
            break
    leaders = ranked(plan, batch, skill, brief)
    if toggle and "toggle" in batch and not budget.stop:
        review = [c for c in leaders if c != "control"]
        size = budget.capacity(len(review) if explicit else 5)
        if size and review:
            update = budget.run(xml, [scene(c, True) for c in review[:size]], main_skill_group=group)
            if update:
                if any(result.get(k) != update.get(k) for k in ("main_skill_group", "main_skill", "stats")):
                    raise ValueError("PoB 场景基线不一致")
                batch.update(update["batch"])
        plan["reviewLimited"] = size < len(review)
    if leaders and not explicit and not budget.stop and not brief(batch[leaders[0]]["stats"])["issues"]:
        with _history_lock:
            _history[plan["profile"]] = frozenset(cases[leaders[0]][0])
            if len(_history) > 128:
                _history.popitem(last=False)
    return result
