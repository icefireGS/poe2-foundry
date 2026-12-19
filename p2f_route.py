"""Produce a local, self-contained P2F levelling map from a verified character."""
import base64
import json
import os
from pathlib import Path
import tempfile
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "output/passive_tree"
LATEST = ROOT / ".purchase_data/passive-route.html"


def trace(graph, tree, steps):
    owned = set(map(str, tree["node_ids"]))
    shared = owned.difference(str(i) for group in tree.get("weapon_set_nodes", {}).values() for i in group)
    new = []
    if not 1 <= len(steps) <= 30:
        raise ValueError("路线需要 1 至 30 个新增节点")
    for step in steps:
        if not isinstance(step, dict) or "id" not in step or not all(
            isinstance(step.get(field, ""), str) for field in ("attr", "label", "note")
        ):
            raise ValueError("请提供节点 ID 和文本说明")
        k = str(step["id"])
        v = graph.get(k)
        if (not v or k in owned or k in new or v["ascendancy"] or v.get("is_blighted")
                or v.get("is_dnt") or v["node_type"] not in ("小天赋", "核心天赋")):
            raise ValueError(f"节点 {k} 不可用、已点或重复")
        candidates = [i for i in v["neighbors"] if i in shared or i in new]
        if not candidates:
            raise ValueError(f"节点 {k} 未连接到已点的公共天赋")
        parent = new[-1] if new and new[-1] in candidates else candidates[0]
        attr = step.get("attr", "")
        if v["name"].startswith("Attribute(") and attr not in ("str", "dex", "int"):
            raise ValueError(f"请指定节点 {k} 的属性")
        yield dict(id=k, parent=parent, attr=attr, label=step.get("label", ""),
                   note=step.get("note", ""))
        new.append(k)


def simulate(frame, steps, skills):
    import p2f_worn_pob as worn
    import p2f_tree_optimizer as tr
    import p2f_pob_calc as pc

    tree = frame["passive_tree"]
    results = [{} for _ in range(len(steps)+1)]
    for skill in dict.fromkeys(skills):
        xml, baseline, _ = worn.calibrated(frame, skill)
        root = ET.fromstring(xml)
        group = int(root.find("Build").get("mainSocketGroup"))
        ids = set(tr.spec_of(root).get("nodes").split(","))
        if not set(map(str, tree["node_ids"])).issubset(ids):
            raise ValueError("PoB 当前天赋缺失，无法可靠计算路线")
        choices = dict(tree.get("attr_choices", {}))
        cases = [dict(id="s0", xml=xml)]
        for step in steps:
            k = step["id"]
            ids.add(k)
            if step["attr"]:
                choices[k] = step["attr"]
            cases.append(dict(id=f"s{len(cases)}", xml=tr.variant(xml, ids, set(), choices)))
        batch = pc.batch_what_if_pob_xml(xml, cases, main_skill_group=group, timeout_sec=100)
        if not batch.get("ok"):
            raise ValueError(batch.get("error") or "PoB 路线实算失败")
        for i, case in enumerate(cases):
            row = batch["batch"][case["id"]]
            if row["main_skill"] != baseline["main_skill"]:
                raise ValueError("技能组发生变化，停止比较")
            stats = row["stats"]
            if not results[i]:
                results[i] = dict(ehp=stats.get("TotalEHP"), block=stats.get("BlockChance"),
                                  cap=stats.get("BlockChanceMax"), over=stats.get("BlockChanceOverCap"), dps=[])
            results[i]["dps"].append(stats.get("CombinedDPS"))
    return results, root.find("Build").get("className")


def payload(frame, steps, skills):
    graph = json.loads((DATA / "poe2_passive_graph.json").read_bytes())["nodes"]
    icons = json.loads((DATA / "poe2_passive_atlas.json").read_bytes())["icons"]
    tree = frame["passive_tree"]
    route = list(trace(graph, tree, steps))
    overview = frame["overview"]
    owned = list(map(str, tree["node_ids"]))
    nodes = {}
    for k, v in graph.items():
        if v["ascendancy"] or v.get("is_blighted") or v.get("is_dnt"):
            continue
        idx = v.get("icon_index")
        icon = (icons[idx].get("n") or icons[idx].get("t")) if isinstance(idx, int) and 0 <= idx < len(icons) else None
        nodes[k] = [round(v["x"]), round(v["y"]), v["neighbors"], v["name"], v["stats"], icon, v["is_notable"]]
    skills = list(dict.fromkeys(skills))
    if not 1 <= len(skills) <= 2 or not all(skills):
        raise ValueError("请指定一至两个主动技能")
    results, profession = simulate(frame, route, skills)
    # Shared start socket uses the Mercenary text in the general 1.0 graph.
    if profession == "Duelist" and "56910" in nodes:
        nodes["56910"][3:6] = [
            "Untouchable(不可触及)",
            ["护甲提高 15%", "格挡几率提高 10%", "力量和敏捷各 +5"],
            next((i.get("n") or i.get("t") for i in icons if i["p"].endswith("/fending.png")), None),
        ]
    for step in route:
        v = nodes[step["id"]]
        if step["label"]:
            v[3] = step["label"]
        if step["attr"]:
            v[4] = [{"str":"力量", "int":"智慧", "dex":"敏捷"}[step["attr"]] + " +5"]
    return dict(name=overview["name"], level=overview["level"], time=overview.get("fetched_at",""),
                nodes=nodes, owned=owned, steps=route, skills=skills, stats=results,
                missing=len(set(owned)-graph.keys()))


def publish(frame, steps, skills):
    data = payload(frame, steps, skills)
    sheet = base64.b64encode((DATA / "assets/skills.webp").read_bytes()).decode()
    html = (ROOT / "p2f_route.html").read_text("utf8").replace("__ATLAS__", sheet)
    html = html.replace("__ROUTE__", json.dumps(data, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c"))
    LATEST.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=LATEST.parent, delete=False) as tmp:
        tmp.write(html.encode("utf8"))
    os.replace(tmp.name, LATEST)
    return dict(file=str(LATEST), panel="BD 方案 → 加点路线", steps=len(steps),
                skills=data["skills"], stats=data["stats"], unmapped=data["missing"])
