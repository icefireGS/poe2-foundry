"""Per-purchase passive classifications. Priority lists only seed a search."""

from __future__ import annotations

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from contextvars import ContextVar
from pathlib import Path

import p2f_build_importer as bi

REPORTS = ContextVar("p2f_passive_reports", default=None)
ROOT = Path(__file__).resolve().parent
KINDS = {"required", "conditional", "benefit"}


def fingerprint(xml):
    return hashlib.sha256(xml.encode("utf8")).hexdigest()


def notable(node):
    return bool(
        node.get("is_notable") or node.get("is_keystone") or node.get("t") in ("核心天赋", "基石天赋")
    )


def expert_request():
    path = ROOT / "last_pob_debug.xml"
    import p2f_character_snapshot as cs
    xml = cs.reference_xml(path)
    if not xml:
        return "", ""
    try:
        root = ET.fromstring(xml)
        build = root.find("Build")
        cls = (build.get("className") or build.get("ascendClassName")) if build is not None else ""
        tree = root.find("Tree")
        spec = tree.findall("Spec")[int(tree.get("activeSpec", "1")) - 1]
        ids = set(spec.get("nodes", "").split(","))
        seed = ROOT / "last_ai_tree_plan.json"
        if seed.exists() and cs.WG_TARGET.get() is None:
            ids.update(json.loads(seed.read_text(encoding="utf8")).get("node_ids", []))
        nodes = bi.passive_nodes_for_class(bi._load_local_passive_graph()["nodes"], cls)
        facts = [
            f"{i} {nodes[i]['n']} {' '.join(nodes[i]['s'])}"
            for i in sorted(ids)
            if i in nodes and not nodes[i]["asc"] and notable(nodes[i])
        ]
    except (ET.ParseError, ValueError, IndexError, KeyError, AttributeError):
        return "", ""
    text = f"""
职业 {cls or "未知"}。共享位置的天赋随职业改变，以本表编号和效果为准，禁止套用其他职业的同位置效果。
请独立判断下列天赋对本 BD 的作用。末尾另起一行 <P2F_CORE>...</P2F_CORE>，中间只填 JSON 数组。
每条使用 id（下表节点编号字符串）、kind、reason（移除后哪条机制失效，30字内）。
required 仅限失去后构筑机制无法运作；conditional 仅在特定装备存在或缺失时必需，另填
when（equipped 或 absent）及 item（具体中文装备名，不含部位和底材括号）。
benefit 表示只改变数值，包括增伤、生命、抗性、属性、晕眩累积、低血/击杀收益。
普通收益可以省略。规划优先级、目标树已点、节点类型均不能证明机制必需。若没有机制核心返回空数组。
""" + "\n".join(facts)
    return fingerprint(xml), text


def extract(reply):
    match = re.search(r"<P2F_CORE>(.*?)</P2F_CORE>", reply, re.DOTALL)
    clean = re.sub(r"<P2F_CORE>.*?(?:</P2F_CORE>|$)", "", reply, flags=re.DOTALL).strip()
    if not match:
        return clean, None
    try:
        data = json.loads(match[1])
    except ValueError:
        return clean, None
    if not isinstance(data, list):
        return clean, None
    records = {}
    for row in data:
        if not isinstance(row, dict):
            continue
        i, kind, reason = str(row.get("id", "")), str(row.get("kind", "")), row.get("reason")
        if not i.isdecimal() or kind not in KINDS or not isinstance(reason, str) or not reason.strip():
            continue
        rule = {"kind": kind, "reason": reason.strip()[:100]}
        if kind == "conditional":
            item = row.get("item")
            if (
                row.get("when") not in ("equipped", "absent")
                or not isinstance(item, str)
                or not item.strip()
            ):
                continue
            rule.update(when=row["when"], item=item.strip()[:80])
        records[i] = rule
    return clean, records


def current(xml):
    data = REPORTS.get()
    if not data or data.get("fingerprint") != fingerprint(xml):
        return {}
    return {key: data.get(key) for key in ("mechanism", "passive")}


def equipped_names(s):
    names = set()
    for b, k in zip(s["bundles"], s["current"]["ids"]):
        o = b["options"][k]
        for name in (o.get("name"), o.get("live_item_name")):
            if name:
                names.add(name.strip())
                names.add(re.split("[（(]", name)[0].strip())
    return names


def applies(rule, names):
    if rule.get("kind") == "conditional":
        return (rule["item"] in names) == (rule["when"] == "equipped")
    return rule.get("kind") == "required"


def agreed(s):
    reviews = s.get("tree_context", {}).get("reviews", {})
    names = equipped_names(s)
    a, b = (reviews.get(k) or {} for k in ("mechanism", "passive"))
    return {i for i in a.keys() & b.keys() if applies(a[i], names) and applies(b[i], names)}


def classify(s, main, nodes):
    reviews = s.get("tree_context", {}).get("reviews", {})
    complete = all(isinstance(reviews.get(key), dict) for key in ("mechanism", "passive"))
    names = equipped_names(s)
    locks, optional = {}, []
    for i in sorted(main):
        n = nodes[i]
        if not notable(n):
            continue
        a, b = ((reviews.get(k) or {}).get(i, {}) for k in ("mechanism", "passive"))
        if applies(a, names) and applies(b, names):
            matched = [r for r in (a, b) if r["kind"] == "conditional"]
            cond = "、".join(
                ("已装备" if r["when"] == "equipped" else "未装备") + r["item"] for r in matched
            )
            locks[i] = (
                "双专家确认"
                + ("（" + cond + "）" if cond else "")
                + " · "
                + " / ".join(dict.fromkeys([a["reason"], b["reason"]]))
            )
        elif n.get("is_keystone") or n.get("t") == "基石天赋":
            # Keystone changes can invalidate the equipment solver's own requirement modifiers.
            locks[i] = "基石保护 · 保留现有规则与装备需求修正"
        else:
            optional.append(i)
    return locks, optional, complete
