"""Read-only comparison. Keep game panels distinct from PoB exports."""

from collections import defaultdict
import math
import re


def number(value):
    try:
        x = float(str(value).strip().rstrip("%").replace(",", ""))
        return x if math.isfinite(x) else None
    except ValueError:
        return None


def metrics(d):
    s = d["stats"]
    result = {"等级": number(d.get("level"))}
    for cn, en in (
        ("生命", "Life"),
        ("魔力", "Mana"),
        ("护甲", "Armour"),
        ("能量护盾", "EnergyShield"),
        ("闪避值", "Evasion"),
        ("精魂", "Spirit"),
        ("剩余精魂", "SpiritUnreserved"),
        ("综合 DPS", "CombinedDPS"),
        ("总 DPS", "TotalDPS"),
        ("EHP", "TotalEHP"),
    ):
        result[cn] = number(s.get(en, s.get(cn)))
    for combined, labels, keys in (
        (
            "抗性(火/冰/电/混)",
            ["火抗", "冰抗", "电抗", "混沌抗"],
            ["FireResist", "ColdResist", "LightningResist", "ChaosResist"],
        ),
        ("属性(力/敏/智)", ["力量", "敏捷", "智慧"], ["Str", "Dex", "Int"]),
    ):
        parts = str(s.get(combined, "")).split("/")
        for i, (label, key) in enumerate(zip(labels, keys)):
            result[label] = number(s.get(key, parts[i] if len(parts) == len(keys) else None))
    return result


def paired(a, b, key):
    idx = defaultdict(list)
    for row in b:
        idx[key(row)].append(row)
    pairs = []
    for row in a:
        bucket = idx[key(row)]
        pairs.append([row, bucket.pop(0) if bucket else None])
    return pairs + [[None, x] for bucket in idx.values() for x in bucket]


def skill_key(g):
    gem = (g.get("gems") or [{}])[0]
    return gem.get("slug") or gem.get("name") or g.get("label")


def tree_diff(a, b):
    def ids(t):
        return set(map(str, t.get("node_ids") or []))

    left, right = ids(a), ids(b)
    if not left or not right:
        return None
    rows = []
    for name, field in (("基石", "keystones"), ("升华", "ascendancy_nodes"), ("大点", "notables")):

        def unique(t, other):
            return [
                x["name"]
                for x in t.get(field, [])
                if isinstance(x, dict) and x.get("id") and x.get("name") and str(x["id"]) not in other
            ]

        rows.append([name, unique(a, right), unique(b, left)])

    def choices(t):
        return [
            (x.get("parent_name") or "升华") + " · " + str(x["choice"])
            for x in t.get("asc_choices", [])
            if x.get("choice")
        ]

    rows.append(["升华选择", choices(a), choices(b)])
    for i in range(1, 4):
        key = "set" + str(i)
        sets = [(t.get("weapon_set_nodes") or {}).get(key) for t in (a, b)]
        if any(sets):
            rows.append(
                [
                    f"武器组 {i}",
                    *[["节点 " + str(x) for x in group] if group is not None else None for group in sets],
                ]
            )
    return dict(common=len(left & right), left=len(left - right), right=len(right - left), rows=rows)


def report(a, b):
    left, right = metrics(a), metrics(b)
    rows = []
    sim, ref = (d.get("simulation") or {} for d in (a, b))
    same_engine = bool(sim.get("version") and sim["version"] == ref.get("version"))
    same_skill = bool(same_engine and sim.get("skill") and sim["skill"] == ref.get("skill"))
    for name, v in left.items():
        w = right[name]
        if v is None and w is None:
            continue
        delta = w - v if v is not None and w is not None else None
        if (name in ("综合 DPS", "总 DPS") and not same_skill) or (name == "EHP" and not same_engine):
            delta = None
        percent = (
            round(100 * delta / v, 1) if name in ("综合 DPS", "EHP") and delta is not None and v else None
        )
        rows.append(dict(name=name, left=v, right=w, delta=delta, percent=percent))
    rows.sort(key=lambda m: {"综合 DPS": 0, "EHP": 1, "总 DPS": 2}.get(m["name"], 3))

    # Game tooltips are only comparable to the same in-game skill identifier.
    def game_dps(d):
        values = {}
        for entry in d.get("ingame_dps") or []:
            key = entry.get("skill")
            if key:
                values[key] = number(entry.get("dps")) if key not in values else None
        return values

    x, y = game_dps(a), game_dps(b)
    for key in sorted(x.keys() & y.keys()):
        if x[key] is not None and y[key] is not None:
            rows.append(dict(name="游戏 DPS · " + key, left=x[key], right=y[key], delta=y[key] - x[key]))
    notes = []
    if same_engine and not same_skill:
        notes.append("主技能未对齐，DPS 只列各自结果。")
    if left["等级"] is not None and right["等级"] is not None and left["等级"] != right["等级"]:
        notes.append(f"参照相差 {abs(int(right['等级'] - left['等级']))} 级，属性和天赋差异包含等级影响。")
    for label, side in (("基准", a), ("参照", b)):
        notes.extend(
            label + " · " + x
            for x in side.get("notes", [])
            if " · 国服 " in x or x.startswith(("现穿 PoB 未完成", "PoB 未匹配", "未计入模拟", "部分辅助"))
        )
    for side, s in (("基准", left), ("参照", right)):
        if (s["剩余精魂"] or 0) < 0:
            notes.append(f"{side}剩余精魂为 {s['剩余精魂']:g}，请核对技能启用状态与精魂预留。")
    for name in ("火抗", "冰抗", "电抗"):
        if left[name] is not None and left[name] < 75 and (right[name] or 0) >= 75:
            notes.append(f"基准{name}距 75% 还差 {75 - left[name]:g} 个百分点。")

    tree = tree_diff(a["tree"], b["tree"])
    if tree:
        for label, names in zip(("基准", "参照"), tree["rows"][0][1:]):
            if names:
                notes.append(label + "独有基石 · " + "、".join(names))
    skills = paired(a["groups"], b["groups"], skill_key)
    for g, h in skills:
        if not h or not h.get("gems") or not b.get("main") or str(h.get("number")) != str(b["main"]):
            continue
        name = h["gems"][0]["name"]
        if not g:
            notes.append(f"基准未找到与参照主技能「{name}」匹配的技能组。")
        else:

            def supports(x):
                return {
                    v["name"]
                    for v in x["gems"][1:]
                    if v.get("name") not in (None, "未识别") and v.get("enabled") is not False
                }

            l, r = supports(g), supports(h)
            if l != r:
                notes.append(
                    f"「{name}」已识别辅助差异 · 基准独有 "
                    + ("、".join(sorted(l - r)) or "无")
                    + " · 参照独有 "
                    + ("、".join(sorted(r - l)) or "无")
                )
        break
    if a.get("warning"):
        notes.append(a["warning"])
    if a.get("source", "").startswith("采购"):
        notes.append("采购方案的技能来自订单参考构筑。")

    def summary(d):
        return {
            k: d.get(k)
            for k in (
                "title",
                "level",
                "source",
                "subtitle",
                "conditions",
                "ingame_dps",
                "notes",
                "main",
                "warning",
                "simulation",
            )
        }

    def slot(x):
        return re.sub(r"\s+", "", str(x.get("slot", "")))

    return dict(
        left=summary(a),
        right=summary(b),
        metrics=rows,
        notes=notes,
        gear=paired(a["gear"], b["gear"], slot),
        skills=skills,
        tree=tree,
    )


def compare(db, body):
    import p2f_bd as bd
    import p2f_wegame_importer as wg

    base = body.get("base", "mine")
    if base not in ("mine", "purchase"):
        raise ValueError("请选择我的角色或当前采购方案。")
    preferred = ""
    source = body.get("reference", "target")
    if source == "target":
        b = bd.view(db, dict(kind="target", marker=body.get("marker")))
        if not b:
            raise ValueError("未找到目标快照，请先从忍者网导入 BD。")
        preferred = next(
            (
                g["gems"][0]["name"]
                for g in b["groups"]
                if g.get("gems") and b.get("main") and str(g["number"]) == str(b["main"])
            ),
            "",
        )
    elif source != "share":
        raise ValueError("未知参照来源。")
    a = bd.view(db, dict(kind=base, character=body.get("character"), preferred=preferred))
    if not a:
        raise ValueError("请先导入自己的国服角色。" if base == "mine" else "暂无有效的采购方案。")
    if source == "share":
        share = body.get("share")
        if not isinstance(share, str) or len(share) > 2048 or not wg.extract_wegame_share_code(share)[0]:
            raise ValueError("请输入有效的 WeGame 国服角色分享链接或分享码。")
        try:
            data = wg.fetch_and_parse_wegame_character(share, db=db, save_as_mine=False)
        except Exception:
            raise ValueError("无法读取国服分享，请检查公开权限、分享码或网络后重试。") from None
        if not data.get("ok"):
            raise ValueError("国服分享未返回有效角色。")
        b = bd.decorate(
            db, bd.character_sheet(data, "国服分享", (a.get("simulation") or {}).get("skill", ""))
        )
    return report(a, b)
