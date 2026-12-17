"""Local, anonymous poe.ninja observations shared with P2V's sensitivity library."""

import datetime
import hashlib
import importlib.util
import json
import logging
import re
import p2f_weapon_sets as ws
import threading
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET
import uuid
import p2f_build_profiles as profiles
import p2f_pob_calc as pc

_lock = threading.Lock()
_sources = {}
_pending = {}
ROLES = {"skill", "passive", "gear", "mechanism"}


def digest(xml):
    return hashlib.sha256(xml.replace("\r\n", "\n").encode()).hexdigest()


def register(xml, url):
    try:
        u = urlsplit(url)
        if (
            u.scheme != "https"
            or u.hostname not in {"poe.ninja", "www.poe.ninja"}
            or not re.match(r"^/(?:poe2/)?(?:builds|pob)/[^/]+", u.path)
        ):
            return False
    except ValueError:
        return False
    with _lock:
        _sources[digest(xml)] = True
        if len(_sources) > 64:
            _sources.pop(next(iter(_sources)))
    return True


def location(key):
    return profiles.VAULT / "cache" / "profiles" / (key + ".json")


def observed_slots(items, active):
    slots = {
        "Gloves": "手套",
        "Boots": "鞋子",
        "Ring 1": "戒指",
        "Ring 2": "戒指",
        "Helmet": "头盔",
        "Amulet": "项链",
        "Belt": "腰带",
    }
    rules = {
        "attack_speed": r"increased Attack Speed$",
        "cast_speed": r"increased Cast Speed$",
        "movement_speed": r"increased Movement Speed$",
        "life": r"to maximum Life$",
        "skill_level_melee": r"to Level of all Melee Skills$",
        "ele_flat_fire": r"Adds [0-9]+ to [0-9]+ Fire damage to Attacks$",
        "ele_flat_cold": r"Adds [0-9]+ to [0-9]+ Cold damage to Attacks$",
        "ele_flat_light": r"Adds [0-9]+ to [0-9]+ Lightning damage to Attacks$",
    }
    seen = {}
    for slot in active.findall("Slot"):
        category = slots.get(slot.get("name"))
        if not category:
            continue
        raw = next((x.text or "" for x in items.findall("Item") if x.get("id") == slot.get("itemId")), "")
        if "Rarity: RARE" not in raw:
            continue
        count = re.search(r"Implicits: (\d+)", raw)
        if not count:
            continue
        mods = raw[count.end() :].strip().splitlines()[int(count[1]) :]
        for k, pat in rules.items():
            if k in profiles.ordinary().get(category, ()) and any(
                re.search(pat, line.strip(), re.I) and "{" not in line for line in mods
            ):
                seen.setdefault(category, set()).add(profiles.TERMS[k])
    return {slot: sorted(values) for slot, values in seen.items()}


def describe(xml, result, roles):
    from p2f_expert_pob import selected, brief
    from p2f_support_sets import skills

    root = ET.fromstring(xml)
    build = root.find("Build")
    active = result["main_skill"]
    meta = skills().get(active.casefold())
    group = selected(root, int(build.get("mainSocketGroup", "1")))
    gems = [g for g in group.findall("Gem") if g.get("enabled") != "false"]
    if not meta or not any(
        g.get("nameSpec") == active and not g.get("skillId", "").startswith("Support") for g in gems
    ):
        raise ValueError("技能组不匹配")
    asc = next((cn for cn, en in profiles.classes().items() if en == build.get("ascendClassName")), None)
    if not asc:
        raise ValueError("缺少已识别升华")
    links = [
        skills()[name.casefold()]["name"]
        for g in gems
        if g.get("skillId", "").startswith("Support")
        and (name := g.get("nameSpec", "")).casefold() in skills()
    ]
    variant = "实装连线"
    items = root.find("Items")
    if items is None or root.find("Tree/Spec") is None:
        raise ValueError("缺少装备或天赋")
    active_set = next(
        (x for x in items.findall("ItemSet") if x.get("id") == items.get("activeItemSet", "1")), items
    )
    slot = "Weapon 1" + ws.SUFFIX[ws.active(items)]
    weapon = next((x.get("itemId") for x in active_set.findall("Slot") if x.get("name") == slot), None)
    raw = next((x.text or "" for x in items.findall("Item") if x.get("id") == weapon), "")
    if "Oro's Sacrifice" in raw and "No Physical Damage" in raw:
        variant = "欧罗的贡品 · 主手无物理伤害"
    return dict(
        name=asc + " · " + meta["name"],
        skill=meta["name"],
        english=active,
        ascendancy=asc,
        asc_en=build.get("ascendClassName"),
        variant=variant,
        links=links,
        experts=sorted(roles & ROLES),
        date=datetime.date.today().isoformat(),
        source="https://poe.ninja/poe2/builds/",
        origin="忍者网个人样本",
        asc_share_pct=None,
        issues=brief(result["stats"])["issues"],
        slots=observed_slots(items, active_set),
        observedVersion=1,
    )


def evidence(xml, role, result):
    if (
        not result
        or not result.get("ok")
        or result.get("snapshot") != digest(xml)[:20]
        or result.get("domain") != role
    ):
        return {}
    data = {
        "version": result.get("version"),
        "base": result.get("base", {}),
        "skill": result.get("skill"),
        "conditions": result.get("conditions", []),
    }
    if role == "skill":
        combos = result.get("combinations") or {}
        data["tested"] = combos.get("tested", 0)
        data["verified"] = combos.get("current", {}).get("bestWithoutReportedDeficit")
    if role == "passive":
        valid = [r for r in result.get("trials", []) if r.get("dps") and r.get("ehp")]
        data["tested"] = len(valid)
        data["observedDpsRange"] = (
            [min(r["dps"] for r in valid), max(r["dps"] for r in valid)] if valid else []
        )
    return data


def save(xml, roles, measurements=None):
    key = digest(xml)
    if key not in _sources or not roles & ROLES:
        return
    path = location(key)
    prior = profiles.read(path) if path.exists() else {}
    if prior.get("ninja") and prior.get("pob_version") == pc.get_local_pob2_version():
        result = prior
    else:
        if not (profiles.VAULT / "build_profiles.py").is_file():
            return
        spec = importlib.util.spec_from_file_location(
            "p2v_sample_probes", profiles.VAULT / "build_profiles.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        captured = {}

        def run(*args, **kwargs):
            captured.update(pc.batch_what_if_pob_xml(*args, timeout_sec=25, **kwargs))
            return captured

        result = {**prior, **module.profile(xml, run)}
        result["ninja"] = describe(xml, captured, roles)
    if "observedVersion" not in result["ninja"]:
        root = ET.fromstring(xml)
        items = root.find("Items")
        if items is not None:
            active = next(
                (x for x in items.findall("ItemSet") if x.get("id") == items.get("activeItemSet", "1")),
                items,
            )
            result["ninja"]["slots"] = observed_slots(items, active)
            result["ninja"]["observedVersion"] = 1
    with _lock:
        latest = profiles.read(path) if path.exists() else {}
        prev = latest.get("ninja", {}).get("experts", [])
        result["ninja"]["experts"] = sorted((roles | set(prev)) & ROLES)
        measured = latest.get("ninja", {}).get("measurements", {})
        measured.update(
            {k: v for k, v in (measurements or {}).items() if v and v["skill"] == result["main_skill"]}
        )
        result["ninja"]["measurements"] = {
            k: v for k, v in measured.items() if v.get("version") == result["pob_version"]
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
        tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
        tmp.replace(path)


def reviewed(xml, role, out, result=None):
    if (
        not xml
        or role not in ROLES
        or not isinstance(out, dict)
        or out.get("cancelled")
        or not str(out.get("reply") or "").strip()
    ):
        return
    key = digest(xml)
    with _lock:
        if key not in _sources:
            return
        if key in _pending:
            _pending[key][role] = evidence(xml, role, result)
            return
        _pending[key] = {role: evidence(xml, role, result)}

    def work():
        try:
            while True:
                with _lock:
                    roles = _pending[key].copy()
                save(xml, set(roles), roles)
                with _lock:
                    if roles == _pending[key]:
                        del _pending[key]
                        return
        except Exception:
            with _lock:
                _pending.pop(key, None)
            logging.exception("忍者网画像未完成，保留原样本")

    threading.Thread(target=work, daemon=True).start()


def observations():
    folder = location("sample").parent
    for path in sorted(folder.glob("*.json"))[:100]:
        data = profiles.read(path)
        row = data.get("ninja")
        if not isinstance(row, dict) or not row.get("experts"):
            continue
        if not all(
            isinstance(row.get(k), str)
            for k in ("skill", "english", "name", "ascendancy", "asc_en", "variant", "date")
        ):
            continue
        if not isinstance(row.get("links"), list) or not isinstance(row.get("issues"), list):
            continue
        if not isinstance(row.get("slots"), dict):
            continue
        row["check"] = (
            "个人样本，词缀仅为实装观察，不代表热度或最优解。原连线 "
            + " + ".join(map(str, row["links"]))
            + "。"
            + "、".join(map(str, row["issues"]))
        )
        yield row
