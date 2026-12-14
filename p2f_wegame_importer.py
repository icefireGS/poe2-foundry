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

WEGAME_API_BASE = "https://www.wegame.com.cn/api/v1/wegame.pallas.poe2.Profile"
WEGAME_SHARE_RE = re.compile(
    r"https?://(?:www\.)?wegame\.com\.cn/helper/poe2/(?:\?[^#\s]*)?#/share/([A-Za-z0-9_%~.=+-]{16,256})",
    re.IGNORECASE,
)

ROOT_DIR = Path(__file__).resolve().parent
MY_CHAR_FILE = ROOT_DIR / "my_cn_character.json"
MY_CHAR_MD_FILE = ROOT_DIR / "my_cn_character.md"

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
    """将 PoE2 国服接口中的 [Keyword|中文] 标记清洗为纯中文。"""
    if not text:
        return ""
    s = re.sub(r"\[[^|\]]+\|([^\]]+)\]", r"\1", str(text))
    s = re.sub(r"\[([^\]]+)\]", r"\1", s)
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


def _format_item_props(props: Any) -> list[str]:
    keep_kw = ("伤害", "暴击", "每秒攻击", "护甲", "闪避", "能量护盾", "格挡", "精魂", "品质")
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
    talent_raw = (_post_wegame("GetTalentTree", dreq).get("talent_tree") or {})
    jewels_raw = {}
    try:
        jewels_raw = _post_wegame("GetJewels", dreq)
    except Exception:
        pass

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
    for it in equip_sorted:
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
                if rn:
                    sock_runes.append(rn)
        if sock_runes:
            props.append("符文:" + "/".join(sock_runes))

        equipped_list.append({
            "slot": slot_label,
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
        cost = ""
        for p in sk.get("properties") or []:
            if not isinstance(p, dict):
                continue
            pn = strip_poe_markup(p.get("name") or "")
            vals = p.get("values") or []
            val0 = strip_poe_markup(str(vals[0][0])) if vals and isinstance(vals[0], list) and vals[0] else ""
            if pn == "等级" and val0:
                lv = val0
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
            "level": lv,
            "cost": cost,
            "supports": supports,
        })

    # 4. 天赋树节点映射（直接查 P2F 1.0 本地中文天赋图鉴！）
    hashes = [str(h) for h in (talent_raw.get("hashes") or [])]
    passive_map = getattr(db, "passive_nodes", {}) or {} if db is not None else {}
    asc_nodes: list[dict[str, Any]] = []
    keystones: list[dict[str, Any]] = []
    notables: list[dict[str, Any]] = []
    unmatched = 0
    for nid in hashes:
        pnode = passive_map.get(nid)
        if not pnode:
            unmatched += 1
            continue
        entry = {"id": nid, "name": pnode.get("name", ""), "stats": (pnode.get("stats") or [])[:4]}
        ntype = pnode.get("node_type", "")
        if pnode.get("ascendancy") or "升华" in ntype:
            asc_nodes.append(entry)
        elif pnode.get("is_keystone") or ntype == "基石天赋":
            keystones.append(entry)
        elif pnode.get("is_notable") or ntype == "核心天赋":
            notables.append(entry)

    # 珠宝补充（如有）
    jewel_data_raw = jewels_raw.get("jewel_data") if isinstance(jewels_raw, dict) else None
    jewel_list: list[str] = []
    if isinstance(jewel_data_raw, str) and jewel_data_raw.strip().startswith("["):
        try:
            j_arr = json.loads(jewel_data_raw)
            for j in j_arr:
                if isinstance(j, dict):
                    jnm = strip_poe_markup(j.get("name") or j.get("typeLine") or "")
                    jmods = _extract_mod_list(j.get("explicitMods"))
                    if jnm:
                        jewel_list.append(f"{jnm}：{' ; '.join(jmods)}" if jmods else jnm)
        except Exception:
            pass

    parsed = {
        "ok": True,
        "source_type": "wegame_cn_share",
        "overview": overview,
        "stats": stats,
        "ingame_dps": ingame_dps,
        "equipped_items": equipped_list,
        "skill_groups": skill_groups,
        "jewels": jewel_list,
        "passive_tree": {
            "total_allocated_nodes": len(hashes),
            "node_ids": hashes,
            "ascendancy_nodes": asc_nodes,
            "keystones": keystones,
            "notables": notables,
            "unmatched_nodes": unmatched,
        },
    }

    md = format_wegame_character_markdown(parsed)
    parsed["markdown"] = md

    if save_as_mine:
        try:
            MY_CHAR_FILE.write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
            MY_CHAR_MD_FILE.write_text(md, encoding="utf-8")
        except Exception:
            pass

    return parsed


def format_wegame_character_markdown(parsed: dict[str, Any]) -> str:
    ov = parsed.get("overview") or {}
    st = parsed.get("stats") or {}
    dps_list = parsed.get("ingame_dps") or []
    lines: list[str] = []
    lines.append("### 【我的国服当前角色档案（来自 WeGame 官方实时分享）】")
    lines.append(
        f"- **角色 / 账号**：{ov.get('name', '?')}（{ov.get('account', '')}）| **职业**：{ov.get('class', '?')} Lv.{ov.get('level', '?')} | **赛季**：{ov.get('league', '')} | **同步时间**：{ov.get('fetched_at', '')}"
    )
    stat_str = " | ".join(f"{k}:{v}" for k, v in st.items() if str(v).strip())
    if stat_str:
        lines.append(f"- **生存与基础面板**：{stat_str}")
    if dps_list:
        dps_str = " | ".join(f"{d['skill']}: {d['dps']} DPS" for d in dps_list)
        lines.append(f"- **游戏内实时技能 DPS**：{dps_str}")

    eq = parsed.get("equipped_items") or []
    if eq:
        lines.append("\n#### 1. 当前穿戴装备（含双武器套、符文与完整词缀）")
        for it in eq:
            rar = it.get("rarity", "")
            tag = "[暗金]" if rar.lower() == "unique" else f"[{rar}]"
            props = it.get("props") or []
            mods = it.get("mods") or []
            p_str = (" [" + ", ".join(props) + "]") if props else ""
            m_str = " ; ".join(mods)
            lines.append(f"- **{it.get('slot','')}** {tag} **{it.get('name','')}**{p_str}" + (f"：{m_str}" if m_str else ""))

    jewels = parsed.get("jewels") or []
    if jewels:
        lines.append("- **已镶嵌珠宝**：" + " | ".join(jewels))

    sgs = parsed.get("skill_groups") or []
    if sgs:
        lines.append("\n#### 2. 当前技能与辅助宝石连线")
        for idx, sg in enumerate(sgs, 1):
            lv_s = f"(Lv{sg['level']})" if sg.get("level") else ""
            cost_s = f" [{sg['cost']}]" if sg.get("cost") else ""
            sups = sg.get("supports") or []
            sup_s = (" + " + " + ".join(sups)) if sups else ""
            lines.append(f"- **技能组{idx}**：{sg.get('main','')}{lv_s}{cost_s}{sup_s}")

    pt = parsed.get("passive_tree") or {}
    if pt:
        lines.append(f"\n#### 3. 当前已点天赋树（共 {pt.get('total_allocated_nodes', 0)} 点，未匹配 {pt.get('unmatched_nodes', 0)} 点）")
        asc = pt.get("ascendancy_nodes") or []
        if asc:
            lines.append("- **升华节点**：")
            for n in asc:
                st_s = "；".join(n.get("stats") or [])
                lines.append(f"  - {n['name']}" + (f"：{st_s}" if st_s else ""))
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


def load_saved_my_character(db: Any = None, refresh: bool = False) -> dict[str, Any]:
    """读取本地已保存的「我的国服当前角色」；若 refresh=True 且保存了 share_url，则实时向 WeGame 重新拉取最新进度！"""
    if not MY_CHAR_FILE.exists():
        return {
            "ok": False,
            "error": "尚未绑定你的国服角色。请从 WeGame → 流放之路2 → 数据 → 角色 → 点「一键分享」，把链接发过来即可自动绑定！",
        }
    try:
        saved = json.loads(MY_CHAR_FILE.read_text(encoding="utf-8"))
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
