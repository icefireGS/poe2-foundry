#!/usr/bin/env python3
"""
WeGame《流放之路2：降临》国服角色分享链接解析器 &「我的当前国服角色」档案管理（零第三方依赖）
- 仅调用 WeGame 公开只读分享接口（无需登录、无需 Cookie、零内存读取）
- 完整解析：角色面板、抗性、精魂、游戏内真实技能 DPS、全套穿戴装备（含武器组/符文/暗金词缀）、全部技能与辅助宝石连线、全部天赋节点（关联 P2F 1.0 本地中文天赋树）
- 自动持久化保存为 my_cn_character.json，供 P2F 随时做「我的国服角色 vs 目标 BD」对比优化
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any
import p2f_character_snapshot as snapshots

WEGAME_API_BASE = "https://www.wegame.com.cn/api/v1/wegame.pallas.poe2.Profile"
WEGAME_SHARE_RE = re.compile(
    r"https?://(?:www\.)?wegame\.com\.cn/helper/poe2/(?:\?[^#\s]*)?#/share/([A-Za-z0-9_%~.=+-]{16,256})",
    re.IGNORECASE,
)

ROOT_DIR = Path(__file__).resolve().parent
MY_CHAR_FILE = ROOT_DIR / "my_cn_character.json"
MY_CHAR_MD_FILE = ROOT_DIR / "my_cn_character.md"

_WISDOM_OF_MAJI_NODE_ID = "42253"


def _is_bonded_mod_text(text: str) -> bool:
    """符文/魔偶的羁绊（Bonded）词缀仅在萨满「圣贤智慧」等显式效果下生效。"""
    return bool(re.search(r"羁绊|Bonded\s*:", str(text or ""), re.I))


def _has_wisdom_of_the_maji(node_ids: list[str] | set[str] | None, passive_map: dict[str, Any] | None = None) -> bool:
    ids = {str(x) for x in (node_ids or [])}
    if _WISDOM_OF_MAJI_NODE_ID in ids:
        return True
    for nid in ids:
        nm = str(((passive_map or {}).get(nid) or {}).get("name") or "")
        if "Wisdom of the Maji" in nm or "圣贤智慧" in nm:
            return True
    return False


SLOT_CN_MAP = {
    "Weapon": "主手武器",
    "Offhand": "副手",
    "Weapon2": "武器套II主手",
    "Offhand2": "武器套II副手",
    "Weapon3": "武器套III主手",
    "Offhand3": "武器套III副手",
    "Helm": "头盔",
    "BodyArmour": "胸甲",
    "Gloves": "手套",
    "Boots": "鞋子",
    "Amulet": "项链",
    "Ring": "左戒",
    "Ring2": "右戒",
    "Ring3": "第三戒指",
    "Belt": "腰带",
    "Flask": "药剂/咒符",
}

SLOT_ORDER = [
    "Weapon", "Offhand", "Weapon2", "Offhand2", "Weapon3", "Offhand3",
    "Helm", "BodyArmour", "Gloves", "Boots", "Amulet", "Ring", "Ring2", "Ring3", "Belt", "Flask",
]

_SLOT_CN_ORDER = {cn: SLOT_ORDER.index(inv) for inv, cn in SLOT_CN_MAP.items()}


def _equipped_sort_key(it: dict[str, Any]) -> int:
    sl = str(it.get("slot") or "")
    if sl in _SLOT_CN_ORDER:
        return _SLOT_CN_ORDER[sl]
    return 100 if "药剂" in sl or "咒符" in sl else 99


def _stats_signature(st: dict[str, Any] | None) -> tuple[str, ...]:
    s = st or {}
    keys = ("生命", "魔力", "能量护盾", "属性(力/敏/智)", "抗性(火/冰/电/混)")
    return tuple(str(s.get(k) or "").strip() for k in keys)


def _merge_missing_rings_from_cache(
    old_saved: dict[str, Any],
    new_overview: dict[str, Any],
    new_stats: dict[str, Any],
    equipped_list: list[dict[str, Any]],
) -> None:
    """WeGame 公开分享接口偶尔会只返回一枚戒指（属性仍按双戒计算）。

    若同一角色、核心面板完全一致，而旧缓存中的戒指在本次接口响应里消失，则把旧缓存里的
    缺失戒指补回当前穿戴，避免把已购/已戴戒指误判为“没穿”而重复购买。
    """
    old_ov = old_saved.get("overview") or {}
    if str(old_ov.get("name") or "") != str(new_overview.get("name") or ""):
        return
    if _stats_signature(old_saved.get("stats")) != _stats_signature(new_stats):
        return
    old_eq = old_saved.get("equipped_items") or []
    ring_slots = ("左戒", "右戒", "第三戒指")
    new_slots = {str(it.get("slot") or "") for it in equipped_list}
    new_names = {str(it.get("name") or "") for it in equipped_list}
    added = False
    for it in old_eq:
        if not isinstance(it, dict):
            continue
        sl = str(it.get("slot") or "")
        nm = str(it.get("name") or "")
        if sl in ring_slots and sl not in new_slots and nm and nm not in new_names:
            equipped_list.append(dict(it, raw_index=None, from_cache=True))
            new_names.add(nm)
            added = True
    if added:
        equipped_list.sort(key=_equipped_sort_key)

CLASS_CN_MAP = {
    "Knight": "骑士 (Knight)",
    "Duelist": "决斗者 (Duelist)",
    "Master at Arms": "万兵之主 (Master at Arms)",
    "Warrior": "战士 (Warrior)",
    "Titan": "泰坦 (Titan)",
    "Warbringer": "战争使者 (Warbringer)",
    "Ranger": "游侠 (Ranger)",
    "Deadeye": "锐眼 (Deadeye)",
    "Pathfinder": "追猎者 (Pathfinder)",
    "Mercenary": "佣兵 (Mercenary)",
    "Witchhunter": "猎巫人 (Witchhunter)",
    "Gemling Legionnaire": "宝石军团 (Gemling Legionnaire)",
    "Sorceress": "女巫/魔巫 (Sorceress)",
    "Stormweaver": "风暴编织者 (Stormweaver)",
    "Chronomancer": "时空术士 (Chronomancer)",
    "Witch": "女巫 (Witch)",
    "Infernalist": "狱火师 (Infernalist)",
    "Blood Mage": "血法师 (Blood Mage)",
    "Monk": "武僧 (Monk)",
    "Invoker": "祈求者 (Invoker)",
    "Acolyte of Chayula": "夏乌拉侍僧 (Acolyte of Chayula)",
    "Huntress": "女猎手 (Huntress)",
    "Amazon": "亚马逊 (Amazon)",
    "Ritualist": "仪式师 (Ritualist)",
    "Shadow": "暗影 (Shadow)",
    "Infiltrator": "渗透者 (Infiltrator)",
}


def strip_poe_markup(text: str) -> str:
    """将 PoE2 国服接口中的 [Keyword|中文] 与 <underline>{...} 标记清洗为纯中文。"""
    if not text:
        return ""
    s = re.sub(r"\[[^|\]]+\|([^\]]+)\]", r"\1", str(text))
    s = re.sub(r"\[([^\]]+)\]", r"\1", s)
    s = re.sub(r"<[^>]+>\{([^}]+)\}", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def extract_wegame_share_code(text: str) -> tuple[str | None, str | None]:
    """从文本或 URL 中提取 (share_code, full_url)。"""
    raw = (text or "").strip()
    m = WEGAME_SHARE_RE.search(raw)
    if m:
        token = urllib.parse.unquote(m.group(1).split("?", 1)[0].split("&", 1)[0]).strip()
        if re.fullmatch(r"[A-Za-z0-9_=-]{16,256}", token):
            return token, m.group(0)
    if re.fullmatch(r"[A-Za-z0-9_=-]{24,256}", raw) and not raw.startswith(("eJ", "eN", "eA")):
        return raw, f"https://www.wegame.com.cn/helper/poe2/#/share/{raw}"
    return None, None


def _post_wegame(endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return _read_wegame(endpoint, payload)
    except ValueError as exc:
        if "WG_COMM_ERR_SEND" not in str(exc):
            raise
        time.sleep(0.25)
        return _read_wegame(endpoint, payload)


def _read_wegame(endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
    url = f"{WEGAME_API_BASE}/{endpoint}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Origin": "https://www.wegame.com.cn",
            "Referer": "https://www.wegame.com.cn/helper/poe2/",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        },
        method="POST",
    )
    # 国内站点直连（不走系统代理，速度快且不受海外节点干扰）
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    res = data.get("result")
    if isinstance(res, dict) and res.get("error_code") not in (None, 0):
        raise ValueError(f"WeGame {endpoint} 返回错误: {res.get('error_message') or res.get('error_code')}")
    return data


def _extract_mod_list(raw_mods: Any, prefix: str = "") -> list[str]:
    out: list[str] = []
    if not isinstance(raw_mods, list):
        return out
    for m in raw_mods:
        desc = m.get("description") if isinstance(m, dict) else str(m)
        clean = strip_poe_markup(desc)
        if clean:
            out.append(f"{prefix}{clean}" if prefix else clean)
    return out


def jewel_identity(gem):
    """GetJewels uses display_name for the unique and name for its base."""
    base = strip_poe_markup(gem.get("baseType") or gem.get("typeLine") or gem.get("name") or "")
    rarity = str(gem.get("rarity") or gem.get("frameTypeId") or "").lower()
    return dict(base_type=base, rarity={"3": "unique", "传奇": "unique", "暗金": "unique",
                                      "2": "rare", "1": "magic"}.get(rarity, rarity or "rare"))


def passive_jewels(raw):
    """Combine occupancy from GetTalentTree with details from GetJewels by socket ID."""
    occupied = (raw.get("passives") or {}).get("jewel_data") or {}
    entries = (raw.get("jewels") or {}).get("jewel_data") or []
    if isinstance(entries, str):
        try:
            entries = json.loads(entries)
        except ValueError:
            entries = []
    rows = {}
    if isinstance(occupied, dict):
        for index, info in occupied.items():
            if str(index).isdigit() and isinstance(info, dict) and info.get("type"):
                socket = f"PassiveJewel_{index}"
                rows[socket] = dict(socket_id=socket, name="已镶嵌 · 详情未返回", mods=[], incomplete=True)
    for i, entry in enumerate(entries if isinstance(entries, list) else []):
        if not isinstance(entry, dict):
            continue
        gem = entry.get("jewel", entry)
        if not isinstance(gem, dict):
            continue
        name = strip_poe_markup(gem.get("display_name") or gem.get("name") or gem.get("typeLine") or "")
        if not name:
            continue
        socket = str(entry.get("socket_id") or "")
        mods = [strip_poe_markup(v) for m in gem.get("mod_descriptions") or [] if isinstance(m, dict)
                for v in m.get("values") or [] if isinstance(v, str)]
        if not mods:
            mods = _extract_mod_list(gem.get("implicitMods")) + _extract_mod_list(gem.get("explicitMods"))
        rows[socket or f"unknown_{i}"] = dict(socket_id=socket, name=name, mods=mods, **jewel_identity(gem))
    return list(rows.values())


def _fetch_jewels(request, passives):
    best, count = {}, -1
    for attempt in range(2):
        if attempt:
            time.sleep(0.3)
        try:
            response = _post_wegame("GetJewels", request)
        except (OSError, ValueError, TimeoutError):
            continue
        if not isinstance(response, dict):
            continue
        rows = passive_jewels({"passives": passives, "jewels": response})
        complete = sum(not j.get("incomplete") for j in rows)
        if complete == len(rows):
            return response
        if complete > count:
            best, count = response, complete
    return best


def skill_level(value):
    value = str(value or "").strip()
    capped = re.fullmatch(r"(\d+)\s*[(（]最高等级[)）]", value)
    return capped[1] if capped else value


def item_quality(props):
    for line in props or []:
        match = re.match(r"^(?:品质|质量|Quality|CatalystQuality)(?:\s*[(（][^）)]*[）)])?\s*[:：]\s*\+?(\d+)%?$", str(line).strip(), re.I)
        if match:
            return int(match[1])
    return None


def equipment_metadata(raw, props):
    def flag(key):
        return str(raw.get(key)).strip().lower() in ("1", "true")

    quality = item_quality(props)
    direct = re.fullmatch(r"\+?(\d+)%?", str(raw.get("quality")).strip())
    if quality is None and direct:
        quality = int(direct[1])
        props.append(f"品质: +{quality}%")
    return dict(
        item_quality=quality,
        corrupted=flag("corrupted"),
        corruption_reported=raw.get("corrupted") is not None,
        mirrored=flag("duplicated") or flag("mirrored"),
        sanctified=flag("sanctified"),
        enchant_mods=_extract_mod_list(raw.get("enchantMods")),
    )


def _format_item_props(props: Any) -> list[str]:
    keep_kw = ("Quality", "质量", "催化剂", "Catalyst", "伤害", "暴击", "每秒攻击", "护甲", "闪避", "能量护盾", "格挡", "精魂", "品质")
    out: list[str] = []
    if not isinstance(props, list):
        return out
    for p in props:
        if not isinstance(p, dict):
            continue
        pname = strip_poe_markup(p.get("name") or "")
        vals = p.get("values") or []
        v_strs = [strip_poe_markup(str(v[0])) for v in vals if isinstance(v, list) and v]
        if not pname:
            continue
        if v_strs and any(k in pname for k in keep_kw):
            out.append(f"{pname}: {' '.join(v_strs)}")
        elif not v_strs and len(pname) <= 10 and any(k in pname for k in ("剑", "斧", "锤", "弓", "弩", "矛", "杖", "盾", "药剂", "咒符")):
            out.append(pname)
    return out


def fetch_and_parse_wegame_character(share_url_or_code: str, db: Any = None, save_as_mine: bool = True) -> dict[str, Any]:
    """拉取并完整解析 WeGame 国服角色数据（零 Cookie / 公开只读分享接口）。"""
    share_code, full_url = extract_wegame_share_code(share_url_or_code)
    if not share_code:
        raise ValueError("未识别到有效的 WeGame 角色分享链接（格式应为 https://www.wegame.com.cn/helper/poe2/#/share/...）")
    old_saved: dict[str, Any] = {}
    if save_as_mine:
        try:
            if MY_CHAR_FILE.exists():
                old_saved = json.loads(MY_CHAR_FILE.read_text(encoding="utf-8"))
        except Exception:
            old_saved = {}

    base_req: dict[str, Any] = {"share_code": share_code, "area": 0, "from_src": "poe2_helper"}
    role_info = _post_wegame("GetRoleInfo", base_req)
    role = role_info.get("role") if isinstance(role_info.get("role"), dict) else {}
    role_id = role.get("role_id")
    if not role_id:
        raise ValueError("WeGame 分享链接未返回有效角色信息，请确认角色已设为公开分享。")

    dreq = {**base_req, "role_id": role_id}
    key_data = {}
    try:
        key_data = (_post_wegame("GetRoleKeyData", dreq).get("data") or {})
    except Exception:
        pass
    equip_raw = (_post_wegame("GetEquipments", dreq).get("equipments") or [])
    skills_raw = (_post_wegame("GetSkills", dreq).get("skills") or [])
    import p2f_snapshot_integrity as integrity
    try:
        talent_raw = _post_wegame("GetTalentTree", dreq).get("talent_tree") or {}
    except (ValueError, OSError, RuntimeError):
        talent_raw = {}
    talent_raw, report = integrity.recover(
        _post_wegame, dreq, role, talent_raw,
        evidence=(("GetRoleKeyData", "data", key_data), ("GetEquipments", "equipments", equip_raw),
                  ("GetSkills", "skills", skills_raw)),
    )
    jewels_raw = _fetch_jewels(dreq, talent_raw)

    # 1. 角色概览与核心面板
    cls_raw = str(role.get("class_name") or "")
    overview = {
        "name": str(role.get("name") or ""),
        "account": str(role.get("account_name") or ""),
        "level": role.get("level") or 0,
        "class": CLASS_CN_MAP.get(cls_raw, cls_raw),
        "league": str((equip_raw[0].get("league") if equip_raw else "") or "国服当前赛季"),
        "share_url": full_url or "",
        "share_code": share_code,
        "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }

    res_attr = key_data.get("resist_attr") if isinstance(key_data.get("resist_attr"), dict) else {}
    ab_attr = key_data.get("abilities") if isinstance(key_data.get("abilities"), dict) else {}
    def_attr = key_data.get("defense_attr") if isinstance(key_data.get("defense_attr"), dict) else {}
    stats = {
        "生命": key_data.get("life", ""),
        "魔力": key_data.get("mana", ""),
        def_attr.get("name", "护盾"): def_attr.get("value", ""),
        "精魂": key_data.get("spirit", ""),
        "移速": key_data.get("movement_velocity", ""),
        "抗性(火/冰/电/混)": f"{res_attr.get('fire_resistance','?')}/{res_attr.get('cold_resistance','?')}/{res_attr.get('lightning_resistance','?')}/{res_attr.get('chaos_resistance','?')}",
        "属性(力/敏/智)": f"{ab_attr.get('strength','?')}/{ab_attr.get('dexterity','?')}/{ab_attr.get('intelligence','?')}",
    }
    ingame_dps = [
        {"skill": str(s.get("name") or ""), "dps": str(s.get("total_dps") or "")}
        for s in (key_data.get("skills") or [])
        if isinstance(s, dict) and s.get("total_dps")
    ]

    # 2. 穿戴装备（按部位排序，保留暗金/词缀/符文/武器面板）
    def _slot_rank(it: dict[str, Any]) -> int:
        inv = str(it.get("inventoryId") or "")
        return SLOT_ORDER.index(inv) if inv in SLOT_ORDER else 99

    equip_sorted = sorted(equip_raw, key=_slot_rank)
    equipped_list: list[dict[str, Any]] = []
    flask_idx = 0
    for raw_index, it in enumerate(equip_sorted, 1):
        if not isinstance(it, dict):
            continue
        inv = str(it.get("inventoryId") or "Other")
        slot_label = SLOT_CN_MAP.get(inv, inv)
        if inv == "Flask":
            flask_idx += 1
            slot_label = f"药剂/咒符{flask_idx}"
        rar = str(it.get("rarity") or it.get("frameTypeId") or "")
        nm = strip_poe_markup(it.get("name") or "")
        tl = strip_poe_markup(it.get("typeLine") or it.get("baseType") or "")
        display_name = f"{nm} ({tl})" if nm and tl and nm != tl else (nm or tl)

        props = _format_item_props(it.get("properties"))
        mods: list[str] = []
        mods.extend(_extract_mod_list(it.get("enchantMods"), "[附魔]"))
        mods.extend(_extract_mod_list(it.get("runeMods"), "[符文]"))
        mods.extend(_extract_mod_list(it.get("implicitMods"), "[基底]"))
        mods.extend(_extract_mod_list(it.get("fracturedMods"), "[分裂]"))
        mods.extend(_extract_mod_list(it.get("desecratedMods"), "[渎灵]"))
        mods.extend(_extract_mod_list(it.get("explicitMods"), ""))
        mods.extend(_extract_mod_list(it.get("craftedMods"), "[工艺]"))

        # 镶嵌符文名补充
        sock_runes = []
        for si in it.get("socketedItems") or []:
            if isinstance(si, dict):
                rn = strip_poe_markup(si.get("baseType") or si.get("typeLine") or "")
                if si.get("socket") is None and (si.get("frameType") == 4 or si.get("gemTabs")):
                    continue
                sock_runes.append(rn or "未知镶嵌物")
        from p2f_augments import jewel_only
        jewel = jewel_only(dict(name=display_name, mods=mods))
        if sock_runes:
            props.append(("宝石:" if jewel else "符文:") + "/".join(sock_runes))

        equipped_list.append({
            "slot": slot_label,
            "base_type": tl,
            "raw_index": raw_index,
            # WeGame omits sockets on undrilled gear. A legacy cache omits this normalized field.
            "sockets": len(it["sockets"]) if isinstance(it.get("sockets"), list) else int(it.get("sockets") or 0),
            **equipment_metadata(it, props),
            "socketed_items": sock_runes,
            "socket_kind": "jewel" if jewel else "augment",
            "rarity": rar,
            "name": display_name,
            "ilvl": it.get("ilvl", ""),
            "props": props,
            "mods": mods,
        })

    # 3. 技能与辅助宝石连线
    skill_groups: list[dict[str, Any]] = []
    for sk in skills_raw:
        if not isinstance(sk, dict):
            continue
        main_name = strip_poe_markup(sk.get("baseType") or sk.get("typeLine") or "")
        if not main_name:
            continue
        lv = ""
        quality = None
        cost = ""
        for p in sk.get("properties") or []:
            if not isinstance(p, dict):
                continue
            pn = strip_poe_markup(p.get("name") or "")
            vals = p.get("values") or []
            val0 = strip_poe_markup(str(vals[0][0])) if vals and isinstance(vals[0], list) and vals[0] else ""
            if pn == "等级" and val0:
                lv = skill_level(val0)
            elif "品质" in pn and (match := re.search(r"(\d+)%", val0)):
                quality = int(match[1])
            elif pn in ("消耗", "保留") and val0:
                cost = f"{pn}:{val0}"
        supports = []
        for si in sk.get("socketedItems") or []:
            if isinstance(si, dict):
                sn = strip_poe_markup(si.get("baseType") or si.get("typeLine") or "")
                if sn:
                    supports.append(sn)
        skill_groups.append({
            "main": main_name,
            "group": len(skill_groups)+1,
            **snapshots.sockets(sk),
            "independent_gem": bool(sk.get("id")),
            "level": lv,
            "quality": quality,
            "cost": cost,
            "supports": supports,
        })

    # 4. 天赋树节点映射（直接查 P2F 1.0 本地中文天赋图鉴 + 解析 WeGame specialisations 武器套专精 + skill_overrides 多选升华分支！）
    hashes, weapon_set_nodes, _ = integrity.allocations(talent_raw)
    skill_overrides = talent_raw.get("skill_overrides") if isinstance(talent_raw.get("skill_overrides"), dict) else {}
    passive_map = getattr(db, "passive_nodes", {}) or {} if db is not None else {}
    # 若 db 未传入 passive_nodes，则回退直接读本地 poe2_passive_graph.json 确保 100% 不丢升华节点
    if not passive_map:
        gp = ROOT_DIR / "output" / "passive_tree" / "poe2_passive_graph.json"
        if gp.exists():
            try:
                passive_map = (json.loads(gp.read_text(encoding="utf-8")).get("nodes") or {})
            except Exception:
                passive_map = {}

    # 符文羁绊（Bonded）只在萨满「圣贤智慧」等显式效果下生效；未激活时从装备词缀中移除，
    # 既与游戏内 tooltip 一致，也避免下游把 +20 生命/魔力误当成真实面板。
    bonded_mods_active = _has_wisdom_of_the_maji(hashes, passive_map)
    ignored_bonded_mods: list[str] = []
    if not bonded_mods_active:
        for eq in equipped_list:
            kept: list[str] = []
            for m in eq.get("mods") or []:
                if _is_bonded_mod_text(m):
                    ignored_bonded_mods.append(str(m))
                else:
                    kept.append(m)
            eq["mods"] = kept

    asc_nodes: list[dict[str, Any]] = []
    keystones: list[dict[str, Any]] = []
    notables: list[dict[str, Any]] = []
    asc_choices: list[dict[str, Any]] = []
    attr_choices: dict[str, str] = {}
    unmatched = 0

    for _ov_nid, _ov_val in skill_overrides.items():
        if isinstance(_ov_val, dict):
            _oid = str(_ov_val.get("id") or "").lower()
            if "strength" in _oid or int(_ov_val.get("grantedStrength") or 0) > 0:
                attr_choices[str(_ov_nid)] = "str"
            elif "dexterity" in _oid or int(_ov_val.get("grantedDexterity") or 0) > 0:
                attr_choices[str(_ov_nid)] = "dex"
            elif "intelligence" in _oid or int(_ov_val.get("grantedIntelligence") or 0) > 0:
                attr_choices[str(_ov_nid)] = "int"

    cls_sw_map: dict[str, dict[str, Any]] = {}
    try:
        import p2f_build_importer as _bi_sw
        cls_sw_map = _bi_sw.get_class_switchable_overrides(cls_raw or overview.get("class") or "")
    except Exception:
        pass

    for nid in hashes:
        pnode = passive_map.get(nid)
        ov = skill_overrides.get(nid) if isinstance(skill_overrides.get(nid), dict) else None
        is_attr_ov = bool(ov and "generic_attribute" in str(ov.get("id") or ""))
        if not pnode:
            unmatched += 1
            continue
        sw_hit = cls_sw_map.get(nid)
        p_name = str(sw_hit["name"]) if sw_hit else str(pnode.get("name") or "")
        p_stats = list(sw_hit["stats"])[:4] if (sw_hit and sw_hit.get("stats")) else list((pnode.get("stats") or [])[:4])
        # 若 WeGame skill_overrides 返回了官方多选分支（如 30726 成长岁月→角斗士、57008 防御架势→丰饶），直接还原真实名称与词条！
        if ov and not is_attr_ov and ov.get("name"):
            ov_nm = strip_poe_markup(ov.get("name") or "")
            ov_stats = [strip_poe_markup(x) for x in (ov.get("stats") or []) if str(x).strip()]
            asc_choices.append({
                "parent_id": nid,
                "parent_name": p_name,
                "choice": ov_nm,
                "stats": ov_stats or [f"已选分支：{ov_nm}"],
            })
            p_name = f"{p_name} → [已选: {ov_nm}]"
            if ov_stats:
                p_stats = ov_stats

        # 标注武器套专精归属（set1/set2/set3）
        ws_tag = ""
        for ws_k, ws_ids in weapon_set_nodes.items():
            if nid in ws_ids:
                ws_tag = f" [武器组{ws_k[-1]}]"
                break

        entry = {"id": nid, "name": p_name + ws_tag, "stats": p_stats}
        ntype = pnode.get("node_type", "")
        if pnode.get("ascendancy") or "升华" in ntype:
            asc_nodes.append(entry)
        elif pnode.get("is_keystone") or ntype == "基石天赋":
            keystones.append(entry)
        elif pnode.get("is_notable") or ntype == "核心天赋":
            notables.append(entry)

    # 补充 34566 战斗传统 -> 瓦尔神器 & 50042 多重大师 -> 武器组 1/2/3 专精汇总到 asc_choices
    hash_set = set(hashes)
    if "34566" in hash_set and "1718" in hash_set:
        n1718 = passive_map.get("1718") or {}
        asc_choices.append({
            "parent_id": "34566",
            "parent_name": str((passive_map.get("34566") or {}).get("name") or "Traditions of Combat(战斗传统)"),
            "choice": str(n1718.get("name") or "Vaal Artefacts(瓦尔神器)"),
            "stats": [f"已选文明：{n1718.get('name', '瓦尔神器')}"] + list((n1718.get("stats") or [])[:3]),
        })
    if "50042" in hash_set and weapon_set_nodes:
        ws_lines: list[str] = []
        for ws_k in ("set1", "set2", "set3"):
            for nid in weapon_set_nodes.get(ws_k) or []:
                nm = str((passive_map.get(nid) or {}).get("name") or nid)
                ws_lines.append(f"武器套{ws_k[-1]}: {nm}")
        if ws_lines:
            asc_choices.append({
                "parent_id": "50042",
                "parent_name": str((passive_map.get("50042") or {}).get("name") or "Manifold Master(多重大师)"),
                "choice": " / ".join(x.split("(")[-1].rstrip(")") if "(" in x else x for x in ws_lines),
                "stats": ws_lines,
            })

    # 统计真实升华点数（扣除 0 点免费子选项：Artefacts / Weapon Mastery / Warband）
    real_asc_points = sum(
        1 for a in asc_nodes
        if not any(k in a["name"].lower() for k in ("artefacts(", "weapon mastery:", "warband:"))
    )

    jewel_list = [
        j["name"] + ("：" + " ; ".join(j["mods"]) if j["mods"] else "")
        for j in passive_jewels({"passives": talent_raw, "jewels": jewels_raw})
    ]

    if old_saved:
        _merge_missing_rings_from_cache(old_saved, overview, stats, equipped_list)

    parsed = {
        "ok": True,
        "source_type": "wegame_cn_share",
        "overview": overview,
        "stats": stats,
        "bonded_mods_active": bonded_mods_active,
        "ignored_bonded_mods": ignored_bonded_mods,
        "ingame_dps": ingame_dps,
        "equipped_items": equipped_list,
        "skill_groups": skill_groups,
        "jewels": jewel_list,
        "passive_tree": {
            "total_allocated_nodes": len(hashes),
            "node_ids": hashes,
            "real_ascendancy_points": real_asc_points,
            "ascendancy_nodes": asc_nodes,
            "asc_choices": asc_choices,
            "attr_choices": attr_choices,
            "weapon_set_nodes": weapon_set_nodes,
            "keystones": keystones,
            "notables": notables,
            "unmatched_nodes": unmatched,
        },
    }

    raw = {
        "skills": [sk for sk in skills_raw if isinstance(sk, dict) and strip_poe_markup(sk.get("baseType") or sk.get("typeLine") or "")],
        "equipment": equip_sorted, "passives": talent_raw, "jewels": jewels_raw, "stats": key_data,
    }
    parsed["snapshot_integrity"] = report
    integrity.grants(equipped_list, skill_groups, raw, strip_poe_markup)
    if save_as_mine:
        snapshots.carry_confirmations(old_saved, parsed)
        parsed["character_snapshot"] = snapshots.save(parsed, raw)
    else:
        parsed["raw"] = raw
    md = format_wegame_character_markdown(parsed)
    parsed["markdown"] = md

    if save_as_mine:
        try:
            MY_CHAR_FILE.write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
            MY_CHAR_MD_FILE.write_text(md, encoding="utf-8")
        except Exception:
            pass

    return parsed


def format_wegame_character_markdown(parsed: dict[str, Any], *, target=False) -> str:
    ov = parsed.get("overview") or {}
    st = parsed.get("stats") or {}
    dps_list = parsed.get("ingame_dps") or []
    lines: list[str] = []
    if target:
        lines.append("### 【WeGame 国服目标 BD · 仅作参考】")
    elif parsed.get("character_snapshot"):
        lines.append(f"<!--P2F-Character:{parsed['character_snapshot']}-->")
    if not target:
        lines.append("### 【我的国服当前角色档案（来自 WeGame 官方实时分享）】")
    lines.append(
        f"- **角色**：{ov.get('name', '?')} | **职业**：{ov.get('class', '?')} Lv.{ov.get('level', '?')} | **赛季**：{ov.get('league', '')} | **同步时间**：{ov.get('fetched_at', '')}"
    )
    report = parsed.get("snapshot_integrity") or {}
    if report.get("blocked"):
        lines.append("- **国服快照待复核，暂停采购和 PoB 比较**：" + "；".join(report["issues"]))
    elif "recovered_from" in report:
        lines.append(f"- 天赋已复查恢复：{report['recovered_from']} → {report['count']} 个节点。")
    stat_str = " | ".join(f"{k}:{v}" for k, v in st.items() if str(v).strip())
    if stat_str:
        lines.append(f"- **生存与基础面板**：{stat_str}")
        lines.append("- WeGame 抗性为生效值，未返回未封顶总抗。达到上限时不可直接据此推算换装损失。")
    from p2f_quest_panel import reservation
    costs = reservation(parsed.get("skill_groups") or [])
    if costs:
        detail = "、".join(f"{name} {cost}" for name, cost in costs)
        lines.append(f"- WeGame 精魂总量 {st.get('精魂') or '未知'}。技能基础保留 {detail}，合计 {sum(v for _, v in costs)}。未确认实际启用、辅助倍率及武器组，不能直接推断剩余精魂。")
    if dps_list:
        dps_str = " | ".join(f"{d['skill']}: {d['dps']} DPS" for d in dps_list)
        lines.append(f"- **游戏内实时技能 DPS**：{dps_str}")

    eq = parsed.get("equipped_items") or []
    if eq:
        lines.append("\n#### 1. 当前穿戴装备（含双武器套、符文与完整词缀）")
        for it in eq:
            rar = it.get("rarity", "")
            tag = "[暗金]" if rar.lower() == "unique" else f"[{rar}]"
            props = list(it.get("props") or [])
            for key, label in (("corrupted", "已腐化"), ("mirrored", "已镜像"), ("sanctified", "已圣化")):
                if it.get(key):
                    props.append(label)
            mods = it.get("mods") or []
            p_str = (" [" + ", ".join(props) + "]") if props else ""
            m_str = " ; ".join(mods)
            lines.append(f"- **{it.get('slot','')}** {tag} **{it.get('name','')}**{p_str}" + (f"：{m_str}" if m_str else ""))
        ignored_bonded = parsed.get("ignored_bonded_mods") or []
        if ignored_bonded:
            lines.append(
                "- **已忽略未生效符文羁绊**（需萨满升华「圣贤智慧」Wisdom of the Maji）："
                + " ; ".join(ignored_bonded)
            )

    jewels = parsed.get("jewels") or []
    if jewels:
        lines.append("- **已镶嵌珠宝**：" + " | ".join(jewels))

    sgs = parsed.get("skill_groups") or []
    if sgs:
        lines.append("\n#### 2. 当前技能与辅助宝石连线")
        for idx, sg in enumerate(sgs, 1):
            lv_s = f"(Lv{sg['level']})" if sg.get("level") else ""
            if sg.get("granted_by"):
                lv_s += f"（{sg['granted_by']}授予，不可单独降级）"
            cost_s = f" [{sg['cost']}]" if sg.get("cost") else ""
            sups = sg.get("supports") or []
            sup_s = (" + " + " + ".join(sups)) if sups else ""
            count = sg.get("socket_count")
            if count is not None:
                sup_s += f"（共 {count} 个辅助孔，接口返回 {sg.get('reported_count', len(sups))} 颗"
                missing = sg.get("unreported_slots", sg.get("empty_slots"))
                confirmed = sg.get("user_confirmed_slots") or []
                for i in confirmed:
                    sup_s += f"，第 {i} 孔用户确认：{sg['support_slots'][i-1]}"
                if missing:
                    unknown = [i for i in missing if i not in confirmed]
                    if unknown:
                        sup_s += "，第 " + "、".join(map(str, unknown)) + " 孔未识别"
                elif missing is None:
                    sup_s += "，孔位对应关系未知"
                sup_s += "）"
            else:
                sup_s += "（总孔数未知）"
            lines.append(f"- **技能组{idx}**：{sg.get('main','')}{lv_s}{cost_s}{sup_s}")

    pt = parsed.get("passive_tree") or {}
    if pt:
        real_asc = pt.get("real_ascendancy_points")
        asc_hdr = f"（已点 {real_asc}/8 真实升华点）" if real_asc else ""
        lines.append(f"\n#### 3. 当前已点天赋树（共 {pt.get('total_allocated_nodes', 0)} 节点{asc_hdr}，未匹配 {pt.get('unmatched_nodes', 0)} 节点）")
        asc = pt.get("ascendancy_nodes") or []
        if asc:
            lines.append(f"- **已点升华节点（共 {len(asc)} 节点 / {real_asc or len(asc)} 真实升华点）**：")
            for n in asc:
                st_s = "；".join(n.get("stats") or [])
                lines.append(f"  - {n['name']}" + (f"：{st_s}" if st_s else ""))
        ach = pt.get("asc_choices") or []
        if ach:
            lines.append("- **已选升华多选分支与武器组专精（来自 WeGame 官方实时记录）**：")
            for c in ach:
                lines.append(f"  - {c['parent_name']} → **{c['choice']}**：{'；'.join(c.get('stats') or [])}")
        ks = pt.get("keystones") or []
        if ks:
            lines.append("- **基石天赋**：")
            for n in ks:
                st_s = "；".join(n.get("stats") or [])
                lines.append(f"  - {n['name']}" + (f"：{st_s}" if st_s else ""))
        nots = pt.get("notables") or []
        if nots:
            lines.append("- **已点核心大点**：" + "、".join(n["name"] for n in nots))

    return "\n".join(lines)


def fresh_for_plan(db=None, *, optional=False):
    """Require a live, verified response. Never turn a cached fallback into a new plan."""
    import p2f_snapshot_integrity as integrity
    import tempfile

    if optional and not MY_CHAR_FILE.exists():
        return None
    saved = load_saved_my_character(db=db, refresh=False)
    ov = saved.get("overview") or {}
    link = ov.get("share_url") or ov.get("share_code")
    if not saved.get("ok") or not link:
        raise ValueError("请在设置中心绑定有效的国服角色分享链接后再生成方案。")
    try:
        fresh = fetch_and_parse_wegame_character(link, db=db, save_as_mine=False)
    except Exception as exc:
        raise ValueError("WeGame 刷新我的角色失败，已停止生成，未使用旧快照。请重试或检查分享链接。") from exc
    now = fresh.get("overview") or {}
    if not fresh.get("ok") or any(ov.get(k) and ov[k] != now.get(k) for k in ("name", "account")):
        raise ValueError("刷新返回的角色与绑定角色不符，请在设置中心核对。")
    raw = fresh.get("raw") or {}
    if not now.get("level") or not all(raw.get(k) for k in ("stats", "equipment", "skills")):
        raise ValueError("WeGame 未返回完整的角色面板、装备或技能，已停止生成，请重试。")
    integrity.require(integrity.status(fresh))
    snapshots.carry_confirmations(saved, fresh)
    fresh["character_snapshot"] = snapshots.save(fresh, fresh.pop("raw"))
    fresh["markdown"] = format_wegame_character_markdown(fresh)
    latest = load_saved_my_character(db=db, refresh=False)
    if latest.get("character_snapshot") != saved.get("character_snapshot") or latest.get("overview") != ov:
        raise ValueError("生成期间角色绑定发生变化，请重新生成。")
    for path, text in ((MY_CHAR_MD_FILE, fresh["markdown"]),
                       (MY_CHAR_FILE, json.dumps(fresh, ensure_ascii=False, indent=2))):
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
            tmp.write(text)
        Path(tmp.name).replace(path)
    return fresh


def load_saved_my_character(db: Any = None, refresh: bool = False) -> dict[str, Any]:
    """读取本地已保存的「我的国服当前角色」；若 refresh=True 且保存了 share_url，则实时向 WeGame 重新拉取最新进度！"""
    if not MY_CHAR_FILE.exists():
        return {
            "ok": False,
            "error": "尚未绑定你的国服角色。请从 WeGame → 流放之路2 → 数据 → 角色 → 点「一键分享」，在设置中心的「我的国服角色」中绑定分享链接。",
        }
    try:
        saved = snapshots.upgrade_slots(json.loads(MY_CHAR_FILE.read_text(encoding="utf-8")))
        if saved.get("ok") and not saved.get("markdown"):
            saved["markdown"] = format_wegame_character_markdown(saved)
    except Exception as e:
        return {"ok": False, "error": f"读取本地角色档案失败: {e}"}

    if refresh:
        share_url = (saved.get("overview") or {}).get("share_url") or (saved.get("overview") or {}).get("share_code")
        if share_url:
            try:
                return fetch_and_parse_wegame_character(share_url, db=db, save_as_mine=True)
            except Exception as e:
                saved["refresh_warning"] = f"实时刷新失败({e})，已回退使用上次缓存档案"
    return saved
