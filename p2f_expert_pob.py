"""Read-only PoB experiments for the passive and skill experts."""

import contextvars
import copy
import hashlib
import json
import re
import threading
import xml.etree.ElementTree as ET
from functools import lru_cache, wraps
from pathlib import Path

import p2f_arena as arena
import p2f_affixes as affixes
import p2f_pob_calc as pc
import p2f_resistance as resistance
import p2f_support_sets as sets
import p2f_tree_optimizer as tree
import p2f_weapon_sets as ws
from p2f_search_budget import SearchBudget

ROOT = Path(__file__).resolve().parent
NAME = "compare_pob_changes"
ROLES = {"skill", "passive"}
ACTIVE = contextvars.ContextVar("expert_pob", default=None)
LOCK = threading.BoundedSemaphore(2)
RULE = """按技能组的 set1/set2/set3 开关与同号 WeaponSet 专属天赋分析。装备授予的技能还要核对来源武器；未标明的绑定不能猜测。对比不同武器组时分别调用 compare_pob_changes 指定 group 与 weapon_set，只引用该组实测结果。
涉及天赋或辅助替换时，必须使用当前档案的 PoB 数据。下方若未测具体候选，先用 compare_pob_changes 对比。
升华授予技能先查 get_skill_detail 的 ascendancy_grant、supported_by_names 和 support_guidance。三个成长岁月分支互斥，核对当前分支，不得将主技能辅助组合套给副技能。
斗场之血已启用时用 compare_pob_changes 的 domain=skill 和 arena_links=[[],["物理专精"],["活力 I"],["清晰 I"],["精准 I"]] 等整组候选实测，读取 arena 字段。斗场之血按物理击中、失血和偷取条件分析。功能辅助根据精魂余量、命中、生命或魔力需求选择，同族不同阶互斥。明确区分兼容性与实算收益；不可由主技能 DPS 不变推断增益无效。
只引用同主技能、同装备、同配置实测的变化，说明前后 DPS/EHP、需求和条件。
主输出技能推荐以 combinations 中通过校验的等孔整套连线为准，不得叠加单颗增益推算。可用 links 指定完整组、support_pool 扩展搜索、keep 锁定功能辅助。
先根据机制、功能、孔数和战斗条件缩小候选池，可用 max_changes 限定替换数量。search.stopped 或 combinations.truncated 时须说明搜索有限，只报告已实算范围内的结果，不得推断全局最优或无解。
reviewLimited 时切换场景仅复核少数领先方案，不得宣称覆盖全部候选。current 和 toggled 分开比较，标明完整连线、实际替换项、条件和功能损失。top 是面板排名，若有 issues 仅供诊断，不得声称可用。
toggledDPS 只与 toggledConfig.baseDPS 对比，表示切换敌人点燃条件。停用辅助只反映边际影响，零变化不证明无用。不要据此删除机制、范围或斩杀辅助。
换点须等点数且保留核心。无数据或未通过校验时写明未验证，不得编造数值。精魂或属性不足必须提示，不能断言方案可直接使用。"""
SCHEMA = {
    "type": "function",
    "function": {
        "name": NAME,
        "description": "用目标 PoB 原始装备与配置批量比较天赋换点或主技能组辅助替换，不修改构筑。未指定候选时自动诊断。",
        "parameters": {
            "type": "object",
            "properties": {
                **sets.OPTIONS,
                "arena_links": arena.OPTION,
                "weapon_set": {
                    "type": "integer",
                    "enum": [1, 2, 3],
                    "description": "限定 PoB 武器组，配合技能组 group 分开复算",
                },
                "domain": {"type": "string", "enum": ["skill", "passive"]},
                "group": {"type": "integer", "minimum": 1, "description": "技能组序号，默认当前 PoB 主组"},
                "changes": {
                    "type": "array",
                    "maxItems": 10,
                    "items": {
                        "type": "object",
                        "properties": {
                            "remove": {
                                "type": "string",
                                "description": "当前辅助宝石中英文全名或移除的天赋节点 ID",
                            },
                            "add": {
                                "type": "string",
                                "description": "换入辅助全名（含阶级），留空只停用。天赋必须提供换入 ID。",
                            },
                        },
                        "required": ["remove"],
                    },
                },
            },
            "required": ["domain"],
        },
    },
}


def stamp(xml):
    return hashlib.sha256(xml.replace("\r\n", "\n").encode()).hexdigest()[:20]


XML_CACHE = {}
XML_LOCK = threading.Lock()


def remember(xml):
    key = stamp(xml)
    with XML_LOCK:
        XML_CACHE[key] = xml
        if len(XML_CACHE) > 8:
            XML_CACHE.pop(next(iter(XML_CACHE)))
    return key


def snapshot(messages):
    for m in reversed(messages):
        if m.get("role") != "user":
            continue
        content = str(m.get("content", ""))
        if "<!--P2F-WeGame:" in content or "<!--P2F-Self:" in content:
            import p2f_character_snapshot as cs
            import p2f_worn_pob as worn
            frame = cs.wegame_reference([m])
            if not frame or not frame.get("ok"):
                return None
            try:
                return worn.calibrated(frame)[0]
            except (KeyError, TypeError, ValueError, RuntimeError, OSError, IndexError, AttributeError):
                return None  # Never substitute an earlier ninja build for a missing target.
        tags = re.findall(r"<!--P2F-PoB:([0-9a-f]{20})-->", content)
        if tags:
            if len(set(tags)) != 1:
                return None
            import p2f_ninja_snapshot as ninja
            xml = XML_CACHE.get(tags[0]) or ninja.restore(content, tags[0]) or latest()
            return xml if xml and stamp(xml) == tags[0] else None
        if "PoB2 角色构筑档案" in content or "<!--P2F-Ninja:" in content:
            return None
    question = next((str(m.get("content", "")) for m in reversed(messages) if m.get("role") == "user"), "")
    if re.search(r"(当前|刚才|上次|已导入|最近)(这份|的)?\s*PoB|last_pob_debug", question, re.I):
        return latest()
    return None


def latest():
    try:
        return (ROOT / "last_pob_debug.xml").read_text(encoding="utf8")
    except (OSError, ValueError):
        return None


def selected(root, group):
    sk = root.find("Skills")
    sets = sk.findall("SkillSet")
    container = (
        next((x for x in sets if x.get("id") == sk.get("activeSkillSet", "1")), None) if sets else sk
    )
    groups = container.findall("Skill") if container is not None else []
    if not 1 <= group <= len(groups) or groups[group - 1].get("enabled") == "false":
        raise ValueError("技能组缺失或已关闭")
    return groups[group - 1]


def skill_trials(root, group, changes):
    gems = selected(root, group).findall("Gem")
    mapping = pc.get_pob2_gem_and_skill_index()["gems"]
    cn = pc._load_skill_cn_to_en()

    def resolve(name):
        name = name.strip()
        return cn.get(name, name).casefold()

    linked = {
        g.get("nameSpec", "").casefold(): i
        for i, g in enumerate(gems)
        if g.get("enabled") != "false" and g.get("skillId", "").startswith("Support") and g.get("nameSpec")
    }
    requests = changes or [{"remove": gems[i].get("nameSpec")} for i in linked.values()]
    for req in requests:
        old = resolve(req["remove"])
        if old not in linked:
            raise ValueError("原辅助未启用或不在该组：" + old)
        new = resolve(req.get("add", ""))
        clone = copy.deepcopy(root)
        gem = selected(clone, group).findall("Gem")[linked[old]]
        before = gem.get("skillId")
        label = "停用 " + gem.get("nameSpec")
        after = None
        if new:
            record = mapping.get(new)
            if not record or not record["skillId"].startswith("Support"):
                raise ValueError("未识别辅助：" + new)
            after = record["skillId"]
            if any(g.get("skillId") == after and g.get("enabled") != "false" for g in gems):
                raise ValueError("该辅助已在组内")
            label = gem.get("nameSpec") + " → " + record["name"] + " (1级 0品质)"
            gem.clear()
            gem.attrib.update(
                nameSpec=record["name"],
                level="1",
                quality="0",
                enabled="true",
                gemId=record["gemId"],
                skillId=after,
                variantId=record["variantId"],
            )
        else:
            gem.set("enabled", "false")
        yield label, clone, before, after


def tree_trials(root, changes, *, frozen=None):
    spec = tree.spec_of(root)
    cls = root.find("Build").get("className", "")
    graph = tree.bi._load_local_passive_graph().copy()
    nodes = graph["nodes"] = tree.bi.passive_nodes_for_class(graph["nodes"], cls)
    start = next(
        (str(c["start"]) for c in graph["class_groups"] if cls in [n.split("(")[0] for n in c["names"]]),
        None,
    )
    ids = set(filter(None, spec.get("nodes", "").split(",")))
    unknown = ids - nodes.keys()
    main = {i for i in ids if i in nodes and not nodes[i]["asc"]}
    # Preserve opaque CN allocations verbatim. They must never serve as a bridge
    # or be counted as available points. Explicit edits still require full data.
    if not start or (unknown and (changes or not main or not all(k.isdecimal() for k in unknown)
                                  or not tree.connected(main, start, graph["_adj"]))):
        raise ValueError("职业起点或天赋版本不匹配")
    if frozen is not None:
        frozen.extend(sorted(unknown))
    locked = set()
    for el in spec:
        if el.tag.startswith("WeaponSet"):
            locked.update(el.get("nodes", "").split(","))
    for el in spec.findall("Overrides/*"):
        locked.add(el.get("nodeId"))
        for k, value in el.attrib.items():
            if k.endswith("Nodes"):
                locked.update(value.split(","))
    if not tree.connected(main, start, graph["_adj"]):
        raise ValueError("基准树无法在本地图中验证连通性")

    def allowed(i):
        return (
            i in nodes
            and i not in locked
            and not re.search(r"Attribute|能力值|能力\(", nodes[i]["n"])
            and tree.swappable(nodes[i])
            and not nodes[i].get("is_notable")
            and nodes[i]["t"] == "小天赋"
        )

    if not changes:
        protected = {i for i in main if not allowed(i)}
        changes = []
        for trial in tree.neighbors(graph, start, main, limit=100, locked=protected):
            drop, add = next(iter(main - trial)), next(iter(trial - main))
            if allowed(add):
                changes.append({"remove": drop, "add": add})
            if len(changes) >= 8:
                break
    for req in changes:
        a, b = str(req["remove"]), str(req.get("add", ""))
        if a not in main or b in ids or not allowed(a) or not allowed(b):
            raise ValueError("仅支持未锁定的普通小点等点替换，不能改动大点、珠宝、武器组或属性选择")
        trial = (main - {a}) | {b}
        if not tree.connected(trial, start, graph["_adj"]):
            raise ValueError("换点后路径不连通")
        copyroot = copy.deepcopy(root)
        sp = tree.spec_of(copyroot)
        sp.set("nodes", ",".join(sorted((ids - {a}) | {b})))
        for url in sp.findall("URL"):
            sp.remove(url)
        yield f"{a} {nodes[a]['n']} → {b} {nodes[b]['n']}", copyroot, None, None


def refine_passives(root, xml, group, trials, result, budget):
    from p2f_beam import beam, interleave

    def signature(r):
        return frozenset(tree.spec_of(r).get("nodes", "").split(","))

    seen = {signature(root), *(signature(t[1]) for t in trials)}
    stats = result["stats"]

    def rank(row):
        st = row["stats"]
        resist = all(
            st.get(a, 0) >= min(stats.get(a, 0), 75)
            for a in ("FireResist", "ColdResist", "LightningResist")
        )
        return resist, not brief(st)["issues"], row["dps"] * row["ehp"]

    def expand(row):
        label, t, _, _ = trials[row["index"]]
        for name, candidate, _, _ in tree_trials(t, None):
            yield label + "；" + name, candidate, None, None

    for _ in range(2):
        size = budget.capacity(8)
        if not size:
            break
        pool = []
        for i in range(len(trials)):
            r = result["batch"].get(str(i), {})
            st = r.get("stats", {})
            if (
                r.get("main_skill") == result["main_skill"]
                and st.get("CombinedDPS", 0) > 0
                and st.get("TotalEHP", 0) > 0
            ):
                pool.append(dict(index=i, stats=st, dps=st["CombinedDPS"], ehp=st["TotalEHP"]))
        parents = beam(pool, rank, 3)
        scenes = []
        for trial in interleave(*(expand(p) for p in parents)):
            sig = signature(trial[1])
            if sig in seen:
                continue
            seen.add(sig)
            scenes.append({"id": str(len(trials)), "xml": ET.tostring(trial[1], encoding="unicode")})
            trials.append(trial)
            if len(scenes) >= size:
                break
        if not scenes:
            break
        res = budget.run(xml, scenes, main_skill_group=group)
        if not res:
            break
        if any(res.get(k) != result.get(k) for k in ("main_skill_group", "main_skill", "stats")):
            raise ValueError("PoB 多轮天赋基线不一致")
        result["batch"].update(res["batch"])


def brief(stats):
    fields = [
        *resistance.FIELDS,
        "CombinedDPS",
        "TotalDPS",
        "TotalEHP",
        "AverageDamage",
        "Speed",
        "ManaCost", "ManaPerSecondCost", "ManaUnreserved", "NetManaRegen", "ManaRegenRecovery",
        "LifeCost",
        "Spirit",
        "SpiritUnreserved",
        "Str",
        "Dex",
        "Int",
        "ReqStr",
        "ReqDex",
        "ReqInt",
    ]
    result = {k: stats[k] for k in fields if k in stats}
    result["issues"] = [
        a + "不足" for a in ("Str", "Dex", "Int") if stats.get(a, 0) < stats.get("Req" + a, 0)
    ]
    if stats.get("SpiritUnreserved", 0) < 0:
        result["issues"].append("未保留精魂为负，须先核查剧情奖励、武器组及技能保留，不能直接认定实穿缺口")
    result["hit"] = {k: v for k, v in stats.items() if k.endswith("HitAverage")}
    return result


def active_config(root):
    cfg = root.find("Config")
    if cfg is None:
        return None
    return next(
        (x for x in cfg.findall("ConfigSet") if x.get("id") == cfg.get("activeConfigSet", "1")), cfg
    )


def toggle_ignited(root):
    clone = copy.deepcopy(root)
    config = active_config(clone)
    if config is None:
        return None
    flag = config.find("Input[@name='conditionEnemyIgnited']")
    if flag is None:
        return None
    flag.set("boolean", "false" if flag.get("boolean") == "true" else "true")
    return ET.tostring(clone, encoding="unicode")


# A running server may still hold the pre-worker calculator during an update.
@getattr(pc, "warm_search", lambda fn: fn)
def compare(xml, domain, group=None, changes=None, **options):
    budget = SearchBudget(20, 84)
    if not xml:
        raise ValueError("缺少本次对话对应的 PoB 快照，请导入目标构筑")
    if domain not in ROLES or not isinstance(changes or [], list) or len(changes or []) > 10:
        raise ValueError("仅支持 skill / passive，每批最多 10 个候选")
    original_xml = xml
    xml = affixes.comparison_xml(xml)
    expanded = xml != original_xml
    root = ET.fromstring(xml)
    if "arena_links" in options:
        if domain != "skill" or changes or group or len(options) != 1:
            raise ValueError("arena_links 只与 domain=skill 配合使用")
        return arena.compare(
            root, xml, int(root.find("Build").get("mainSocketGroup", "0")), options["arena_links"], budget
        )
    group = int(group or root.find("Build").get("mainSocketGroup", "0"))
    skill_group = selected(root, group)
    current = ws.active(root.find("Items"))
    weapon_set = ws.select(root, skill_group, options.pop("weapon_set", None))
    if weapon_set != current:
        xml = ET.tostring(root, encoding="unicode")
    if options and (changes or domain != "skill"):
        raise ValueError("整组辅助参数只用于 skill，不能与 changes 混传")
    plan = (
        sets.generate(root, group, selected, options, adaptive=True)
        if domain == "skill" and not changes
        else None
    )
    frozen = []
    trials = (
        []
        if options
        else list(skill_trials(root, group, changes) if domain == "skill" else tree_trials(root, changes, frozen=frozen))
    )
    scenes = [{"id": "control", "xml": xml}]
    scenes.extend(
        {"id": str(i), "xml": ET.tostring(t, encoding="unicode")} for i, (_, t, _, _) in enumerate(trials)
    )
    toggled = toggle_ignited(root) if domain == "skill" else None
    if toggled:
        scenes.append({"id": "toggle", "xml": toggled})
        for i, (_, candidate, _, _) in enumerate(trials):
            scenes.append({"id": "toggle" + str(i), "xml": toggle_ignited(candidate)})
    if plan:
        res = sets.search(
            plan,
            budget,
            xml,
            scenes,
            group,
            toggle_ignited if toggled else None,
            brief,
            explicit="links" in options or ("support_pool" in options and len(plan["cases"]) <= 32),
        )
    else:
        res = budget.run(xml, scenes, main_skill_group=group)
    batch = res["batch"]
    base = batch["control"]
    skill = res.get("main_skill")

    # PoB can remove granted groups during import, shifting the UI index.
    def active(g):
        return {
            x.get("nameSpec", "").casefold()
            for x in g.findall("Gem")
            if x.get("enabled") != "false" and not x.get("skillId", "").startswith("Support")
        }

    expected = active(selected(root, group))
    if not skill or base.get("main_skill") != skill or (expected and skill.casefold() not in expected):
        raise ValueError("主技能不一致，停止比较")
    if group != res.get("main_skill_group") and (
        not expected or sum(skill.casefold() in active(g) for g in root.iter("Skill")) != 1
    ):
        raise ValueError("重排后主技能组不唯一，停止比较")
    if any(base["stats"].get(k) != res["stats"].get(k) for k in ("CombinedDPS", "TotalEHP")):
        raise ValueError("PoB 基线复算不一致")
    if domain == "passive" and not changes:
        refine_passives(root, xml, group, trials, res, budget)
    rows = []
    for i, (label, _, before, after) in enumerate(trials):
        row = batch.get(str(i), {})
        if row.get("main_skill") != skill or not row.get("stats"):
            rows.append({"change": label, "error": "主技能变化或计算失败"})
            continue
        if before and (
            before not in base["supports"]
            or before in row["supports"]
            or (after and after not in row["supports"])
        ):
            rows.append({"change": label, "error": "PoB 未确认辅助生效，不能比较"})
            continue
        stats = row["stats"]
        detail = brief(stats)
        delta = {k: v for k, v in detail.items() if v != brief(base["stats"]).get(k) and k != "hit"}
        rows.append(
            {
                "change": label,
                "dps": stats.get("CombinedDPS"),
                "ehp": stats.get("TotalEHP"),
                "changed": delta,
            }
        )
    alt = batch.get("toggle", {})
    conditions = {}
    if alt.get("main_skill") == skill and alt.get("stats", {}).get("CombinedDPS") is not None:
        current = active_config(root).find("Input[@name='conditionEnemyIgnited']").get("boolean")
        conditions = {"conditionEnemyIgnited": current != "true", "baseDPS": alt["stats"]["CombinedDPS"]}
        for i, report in enumerate(rows):
            candidate = batch.get("toggle" + str(i), {})
            if (
                "error" not in report
                and candidate.get("main_skill") == skill
                and candidate.get("supports") == batch[str(i)].get("supports")
            ):
                report["toggledDPS"] = candidate["stats"].get("CombinedDPS")
    config = root.find("Config")
    flags = []
    if config is not None:
        selected_config = next(
            (
                cs
                for cs in config.findall("ConfigSet")
                if cs.get("id") == config.get("activeConfigSet", "1")
            ),
            config,
        )
        flags = [x.get("name") for x in selected_config.findall("Input") if x.get("boolean") == "true"]
    return {
        "ok": True,
        "search": budget.status(),
        "combinations": sets.summarize(plan, batch, skill, brief, bool(conditions)) if plan else None,
        "toggledConfig": conditions,
        "conditions": flags,
        "snapshot": stamp(original_xml),
        "weapon_set": weapon_set,
        "weapon_flags": ws.bindings(skill_group),
        "weapon_set_nodes": ws.nodes(ws.spec(root)),
        "frozen_unknown_nodes": frozen,
        "domain": domain,
        "skill": skill,
        "group": group,
        "engine_group": res.get("main_skill_group"),
        "version": res.get("pob_version"),
        "affix_notes": ["非火焰转火焰已拆为四条，使用本轮实算 EHP，导出值仅供核对。"] if expanded else [],
        "scope": "目标 PoB 原始配置，非采购后的角色。DPS 指 CombinedDPS。无变化不代表机制无用。未验证获取成本与跨组重复限制。",
        "base": brief(base["stats"]),
        "trials": rows,
    }


@lru_cache(maxsize=8)
def default_result(xml, domain, version):
    result = compare(xml, domain)
    if result["search"]["stopped"]:
        raise PartialResult(result)
    return result


class PartialResult(Exception):
    """Do not cache a time-limited search."""


def safe_run(xml, domain, group=None, changes=None, **options):
    try:
        if not LOCK.acquire(timeout=1):
            raise ValueError("PoB 正在计算其他方案，请稍后重试")
        try:
            if xml and group is None and not changes and not options:
                return default_result(xml, domain, pc.get_local_pob2_version())
            return compare(xml, domain, group, changes, **options)
        finally:
            LOCK.release()
    except PartialResult as partial:
        return partial.args[0]
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:220], "note": "未通过 PoB 验证，禁止推断量化收益"}


def dispatch_wrapper(original):
    @wraps(original)
    def dispatch(db, name, args):
        if name != NAME:
            raw = original(db, name, args)
            if name == "import_build_code" and ACTIVE.get() is not None:
                try:
                    key = json.loads(raw).get("pob_snapshot")
                    ACTIVE.get()["xml"] = XML_CACHE.get(key)
                except (ValueError, TypeError, AttributeError):
                    ACTIVE.get()["xml"] = None
            return raw
        params = args or {}
        session = ACTIVE.get()
        xml = session["xml"] if session is not None else latest()
        return json.dumps(
            safe_run(
                xml,
                params.get("domain"),
                params.get("group"),
                params.get("changes"),
                **{k: params[k] for k in (*sets.OPTIONS, "arena_links", "weapon_set") if k in params},
            ),
            ensure_ascii=False,
        )

    return dispatch


def expert_wrapper(original):
    @wraps(original)
    def run(db, expert_key, task_messages, *args, **kwargs):
        from p2f_ninja_samples import reviewed

        if expert_key not in ROLES:
            imported = snapshot(task_messages) if expert_key in ("gear", "mechanism") else None
            out = original(db, expert_key, task_messages, *args, **kwargs)
            reviewed(imported, expert_key, out)
            return out
        xml = snapshot(task_messages)
        result = None
        if xml:
            progress = kwargs.get("on_progress")
            if progress:
                progress("PoB 正在复核" + ("辅助连线" if expert_key == "skill" else "等点数天赋替换"))
            result = safe_run(xml, expert_key)
        token = ACTIVE.set({"xml": xml, "result": result})
        try:
            out = original(db, expert_key, task_messages, *args, **kwargs)
            if result and result.get("ok"):
                reviewed(xml, expert_key, out, result)
            if result and isinstance(out, dict):
                out.setdefault("tool_trace", []).insert(
                    0,
                    {
                        "name": NAME,
                        "args": {"domain": expert_key},
                        "summary": {
                            "ok": result["ok"],
                            "skill": result.get("skill"),
                            "weapon_set": result.get("weapon_set"),
                            "trials": len(result.get("trials", [])),
                            "support_sets": (result.get("combinations") or {}).get("tested", 0),
                            "snapshot": result.get("snapshot"),
                            "error": result.get("error"),
                        },
                    },
                )
            return out
        finally:
            ACTIVE.reset(token)

    return run


def install():
    import agent_demo
    import multi_agent
    import web_ui

    if NAME in multi_agent.TOOLS_BY_NAME:
        return
    multi_agent.TOOLS_BY_NAME[NAME] = SCHEMA
    for key in ROLES:
        multi_agent.EXPERT_META[key]["tools"].append(NAME)
    agent_demo.TOOLS.append(SCHEMA)
    if web_ui.TOOLS is not agent_demo.TOOLS:
        web_ui.TOOLS.append(SCHEMA)
    for mod in (web_ui, multi_agent, agent_demo):
        mod.dispatch_tool = dispatch_wrapper(mod.dispatch_tool)
    multi_agent.run_expert = expert_wrapper(multi_agent.run_expert)
    original = multi_agent.build_expert_prompt

    @wraps(original)
    def prompt(expert_key, *args, **kwargs):
        base = original(expert_key, *args, **kwargs)
        if expert_key not in ROLES:
            return base
        session = ACTIVE.get() or {}
        info = session.get("result") or {
            "ok": False,
            "note": "无对应构筑快照，说明需要导入 PoB，勿套用旧角色",
        }
        if session.get("xml"):
            try:
                root = ET.fromstring(session["xml"])
                context = ws.describe(root)
                if ref := tree.bi.target_reference(root):
                    info = dict(info, target_reference=ref, comparison_rule=tree.bi.TARGET_RULE)
                graph = tree.bi._load_local_passive_graph().get("nodes", {})
                context["passive_names"] = {
                    i: graph.get(i, {}).get("n") for ids in context["passives"].values() for i in ids
                }
                info = dict(info, weapon_context=context)
            except ET.ParseError:
                pass
        return base + "\n" + RULE + "\nPoB 本次对比结果 " + json.dumps(info, ensure_ascii=False)

    multi_agent.build_expert_prompt = prompt
