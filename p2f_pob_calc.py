#!/usr/bin/env python3
"""
PoB2 本地无头计算引擎 & 增量更新器（零第三方依赖）
- 直接调用本地 PathOfBuilding-PoE2 自带的 x64 lua51.dll + HeadlessWrapper 跑官方计算引擎
- 支持：
  1) 计算任意 PoB 码 / XML 的精确面板（TotalDPS / CombinedDPS / 点燃 / 攻速 / 暴击 / 蓝耗 / 抗性 / EHP / 最大承伤）
  2) What-If 试穿模拟（传入 custom_mods，单次进程内输出 改前 vs 改后 精确增幅百分比）
  3) 自动检测 GitHub 最新版 PoB2 并支持 SHA-1 增量更新（只下载变动文件，几秒完成）
"""
from __future__ import annotations

import argparse
import contextvars
import functools
import queue
import threading
import ctypes
import hashlib
import json
import os
import re
import p2f_resistance as resistance
import p2f_affixes as affixes
import subprocess
import sys
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from p2f_paths import POB2_DIR
P2F_DIR = Path(__file__).resolve().parent
GITHUB_REPO = "PathOfBuildingCommunity/PathOfBuilding-PoE2"

_POB2_INDEX_CACHE: dict[str, Any] | None = None
_BASE_CN_TO_EN_CACHE: dict[str, str] | None = None
_SKILL_CN_TO_EN_CACHE: dict[str, str] | None = None

STAT_KEYS = [
    "Str", "Dex", "Int", "ReqStr", "ReqDex", "ReqInt",
    "TotalDPS", "CombinedDPS", "FullDPS", "TotalDotDPS", "IgniteDPS", "BleedDPS", "PoisonDPS",
    "AverageDamage", "Speed", "CritChance", "CritMultiplier", "HitChance",
    "ManaPerSecondCost", "ManaUnreserved", "NetManaRegen", "ManaPercentCost", "TotalBuildDegen",
    "ManaCost", "LifeCost", "ManaRegenRecovery", "LifeRegenRecovery", "Accuracy",
    "Life", "EnergyShield", "Mana", "Spirit", "SpiritUnreserved", "CharmLimit", "EmptyCharms",
    "Armour", "Evasion", "PhysicalDamageReduction", "EffectiveBlockChance", "BlockChance",
    "BlockChanceMax", "BlockChanceOverCap", "Rage", "MaximumRage",
    *resistance.FIELDS,
    "TotalEHP", "PhysicalMaximumHitTaken", "FireMaximumHitTaken",
    "ColdMaximumHitTaken", "LightningMaximumHitTaken", "ChaosMaximumHitTaken",
    "EffectiveMovementSpeedMod",
]

if os.environ.get("P2F_CODEX") == "1":
    STAT_KEYS.extend(["LifeLeechRateTotal", "LifeLeechAmountPerHit", "LifeOnHit",
                      "ManaLeechRateTotal", "ManaLeechAmountPerHit", "ManaOnHit"])


def get_local_pob2_version() -> str:
    manifest = POB2_DIR / "manifest.xml"
    if not manifest.exists():
        return ""
    try:
        txt = manifest.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r'<Version\s+[^>]*number="([^"]+)"', txt)
        if m:
            return m.group(1).strip()
    except Exception:
        pass
    return ""


def _build_url_opener() -> urllib.request.OpenerDirector:
    """自动继承 Windows 系统代理（含 Clash/v2ray 等注册表代理）。"""
    proxies = urllib.request.getproxies()
    handlers: list[Any] = []
    if proxies:
        handlers.append(urllib.request.ProxyHandler(proxies))
    return urllib.request.build_opener(*handlers)


def check_pob2_update(apply: bool = False) -> dict[str, Any]:
    local_ver = get_local_pob2_version()
    if not local_ver:
        return {"ok": False, "error": f"未找到本地 PoB2 目录或 manifest.xml: {POB2_DIR}"}

    opener = _build_url_opener()
    req = urllib.request.Request(
        f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
        headers={"User-Agent": "P2F-PoB2-Updater/1.0", "Accept": "application/vnd.github+json"},
    )
    try:
        with opener.open(req, timeout=15) as resp:
            rel = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        return {"ok": False, "local_version": local_ver, "error": f"检查 GitHub 更新失败: {e}"}

    tag = str(rel.get("tag_name") or "").strip()
    latest_ver = tag.lstrip("vV")
    published = str(rel.get("published_at") or "")
    notes = str(rel.get("body") or "")[:600]
    has_update = bool(latest_ver and latest_ver != local_ver)

    result: dict[str, Any] = {
        "ok": True,
        "local_version": local_ver,
        "latest_version": latest_ver,
        "tag": tag,
        "published_at": published,
        "has_update": has_update,
        "release_notes_preview": notes,
    }
    if not apply or not has_update:
        result["message"] = (
            f"本地 PoB2 已是最新版 v{local_ver}"
            if not has_update
            else f"发现 PoB2 新版本 v{latest_ver}（当前 v{local_ver}，发布于 {published[:10]}），传入 apply=true 即可一键增量更新！"
        )
        return result

    # 执行 SHA-1 增量更新（对比新旧 manifest.xml，仅下载改动过的脚本/数据文件，不重下 400MB 资源包）
    try:
        manifest_url = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{tag}/manifest.xml"
        # PoB2 正式版 manifest 通常在 release 分支根目录或 portable zip 内，先尝试 raw manifest.xml
        try:
            with opener.open(urllib.request.Request(manifest_url, headers={"User-Agent": "P2F-PoB2-Updater/1.0"}), timeout=20) as r:
                new_manifest_bytes = r.read()
        except Exception:
            # 回退到 master 分支 manifest.xml
            alt_url = f"https://raw.githubusercontent.com/{GITHUB_REPO}/master/manifest.xml"
            with opener.open(urllib.request.Request(alt_url, headers={"User-Agent": "P2F-PoB2-Updater/1.0"}), timeout=20) as r:
                new_manifest_bytes = r.read()

        new_root = ET.fromstring(new_manifest_bytes.decode("utf-8", errors="replace"))
        sources = {s.attrib.get("id", ""): s.attrib.get("url", "") for s in new_root.findall("Source")}
        default_src = sources.get("default") or f"https://raw.githubusercontent.com/{GITHUB_REPO}/{tag}/src/"

        from concurrent.futures import ThreadPoolExecutor, as_completed

        to_download: list[tuple[str, str, Path]] = []
        for f_el in new_root.findall("File"):
            fname = f_el.attrib.get("name", "")
            part = f_el.attrib.get("part", "")
            want_sha1 = (f_el.attrib.get("sha1") or "").lower()
            if not fname or part == "runtime" or fname.lower().endswith((".dll", ".exe")) or fname.lower() == "changelog.txt":
                continue
            target = POB2_DIR / fname
            if target.exists() and want_sha1:
                cur_sha1 = hashlib.sha1(target.read_bytes()).hexdigest().lower()
                if cur_sha1 == want_sha1:
                    continue
            base_url = sources.get(part) or default_src
            file_url = base_url.replace("{branch}", tag).rstrip("/") + "/" + fname.lstrip("/")
            to_download.append((fname, file_url, target))

        def _dl_one(item: tuple[str, str, Path]) -> tuple[str, str | None]:
            fname, file_url, target = item
            try:
                with opener.open(urllib.request.Request(file_url, headers={"User-Agent": "P2F-PoB2-Updater/1.0"}), timeout=25) as fr:
                    data = fr.read()
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                return fname, None
            except Exception as fe:
                return fname, f"{fname}: {fe}"

        updated_files = 0
        failed_files: list[str] = []
        if to_download:
            with ThreadPoolExecutor(max_workers=8) as pool:
                futs = [pool.submit(_dl_one, it) for it in to_download]
                for fut in as_completed(futs):
                    _, err = fut.result()
                    if err:
                        failed_files.append(err)
                    else:
                        updated_files += 1

        # 顺手同步最新的 HeadlessWrapper.lua 与 _SimpleGraphic.def.lua
        for extra in ("HeadlessWrapper.lua", "_SimpleGraphic.def.lua"):
            try:
                u = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{tag}/src/{extra}"
                with opener.open(urllib.request.Request(u, headers={"User-Agent": "P2F-PoB2-Updater/1.0"}), timeout=15) as er:
                    (POB2_DIR / extra).write_bytes(er.read())
            except Exception:
                pass

        if not failed_files:
            (POB2_DIR / "manifest.xml").write_bytes(new_manifest_bytes)

        result["updated_files"] = updated_files
        result["failed_files"] = failed_files[:10]
        result["local_version"] = get_local_pob2_version()
        result["message"] = f"PoB2 增量更新完成：v{local_ver} -> v{latest_ver}（共更新 {updated_files} 个文件，失败 {len(failed_files)} 个）"
        return result
    except Exception as e:
        result["ok"] = False
        result["error"] = f"增量更新失败: {e}（也可直接运行 {POB2_DIR / 'Path of Building-PoE2.exe'} 点左下角 Update Ready 一键更新）"
        return result


def get_pob2_gem_and_skill_index() -> dict[str, Any]:
    """解析本地 PoB2 Data/Gems.lua 与 Data/Skills/*.lua，建立 1.0 技能/宝石精确映射与官方机制描述缓存。"""
    global _POB2_INDEX_CACHE
    if _POB2_INDEX_CACHE is not None:
        return _POB2_INDEX_CACHE

    gems_by_name: dict[str, dict[str, str]] = {}
    skills_by_name: dict[str, dict[str, Any]] = {}

    gems_lua = POB2_DIR / "Data" / "Gems.lua"
    if gems_lua.exists():
        try:
            txt = gems_lua.read_text(encoding="utf-8", errors="ignore")
            for m in re.finditer(r'\["([^"]+)"\]\s*=\s*\{([^}]+(?:\{[^}]*\}[^}]*)*)\}', txt):
                gid, body = m.group(1), m.group(2)
                nm = re.search(r'name\s*=\s*"([^"]+)"', body)
                ge = re.search(r'grantedEffectId\s*=\s*"([^"]+)"', body)
                vid = re.search(r'variantId\s*=\s*"([^"]+)"', body)
                if nm and ge:
                    rec = {
                        "name": nm.group(1),
                        "gemId": gid,
                        "skillId": ge.group(1),
                        "variantId": vid.group(1) if vid else "",
                    }
                    k = nm.group(1).strip().lower()
                    gems_by_name.setdefault(k, rec)
                    if k.endswith(" support"):
                        gems_by_name.setdefault(k[:-8].strip(), rec)
        except Exception:
            pass

    skills_dir = POB2_DIR / "Data" / "Skills"
    if skills_dir.exists():
        for lua_f in skills_dir.glob("*.lua"):
            if lua_f.name.lower() in ("skillassets.lua", "sup_int.lua", "sup_str.lua", "sup_dex.lua"):
                continue
            try:
                txt = lua_f.read_text(encoding="utf-8", errors="ignore")
                for m in re.finditer(r'skills\["([^"]+)"\]\s*=\s*\{', txt):
                    sid = m.group(1)
                    chunk = txt[m.start() : m.start() + 900]
                    nm = re.search(r'name\s*=\s*"([^"]+)"', chunk)
                    desc = re.search(r'description\s*=\s*"([^"]*)"', chunk)
                    if not nm:
                        continue
                    sname = nm.group(1).strip()
                    wtypes = re.findall(r'\["([^"]+)"\]\s*=\s*true', chunk[chunk.find("weaponTypes"):] if "weaponTypes" in chunk else "")
                    rec = {
                        "skillId": sid,
                        "name": sname,
                        "description": (desc.group(1).strip() if desc else ""),
                        "is_attack": "SkillType.Attack" in chunk,
                        "is_spell": "SkillType.Spell" in chunk,
                        "is_damage": ("SkillType.Damage" in chunk or "SkillType.Hit" in chunk or "SkillType.Attack" in chunk),
                        "weapon_types": wtypes[:6],
                    }
                    k = sname.lower()
                    if k not in skills_by_name or sid.endswith("Player"):
                        skills_by_name[k] = rec
            except Exception:
                pass

    _POB2_INDEX_CACHE = {"gems": gems_by_name, "skills": skills_by_name}
    return _POB2_INDEX_CACHE


def _load_base_cn_to_en() -> dict[str, str]:
    global _BASE_CN_TO_EN_CACHE
    if _BASE_CN_TO_EN_CACHE is not None:
        return _BASE_CN_TO_EN_CACHE
    mp: dict[str, str] = {}
    bp = P2F_DIR / "output" / "bases" / "poe2_bases.jsonl"
    if bp.exists():
        try:
            for ln in bp.read_text(encoding="utf-8").splitlines():
                if not ln.strip():
                    continue
                b = json.loads(ln)
                cn = str(b.get("name") or "").strip()
                en = str(b.get("name_en") or "").strip()
                if cn and en:
                    mp[cn] = en
        except Exception:
            pass
    # Trade2 also returns 幻影匕首 for the 49/57/40 Phantom Kris listed as 幻影短剑.
    if mp.get("幻影短剑") == "Phantom Kris":
        mp.setdefault("幻影匕首", "Phantom Kris")
    _BASE_CN_TO_EN_CACHE = mp
    return mp


def _load_skill_cn_to_en() -> dict[str, str]:
    global _SKILL_CN_TO_EN_CACHE
    if _SKILL_CN_TO_EN_CACHE is not None:
        return _SKILL_CN_TO_EN_CACHE
    mp: dict[str, str] = {
        "地狱步伐": "Infernal Step",
        "炼狱步": "Infernal Step",
        "剔骨": "Eviscerate",
        "回响打击": "Echoing Strikes",
        "闪现打击": "Flicker Strike",
        "熔炉之铸": "Forge of the Molten One",
        "竞技场之血": "Blood of the Arena",
        "斗场之血": "Blood of the Arena",
        "乌旗守卫之刃": "Blades of the Blackguard",
        "大漠之沙": "Sand of the Dunes",
    }
    sp = P2F_DIR / "output" / "skills" / "poe2_skills.jsonl"
    if sp.exists():
        try:
            for ln in sp.read_text(encoding="utf-8").splitlines():
                if not ln.strip():
                    continue
                s = json.loads(ln)
                cn = str(s.get("name") or "").strip()
                en = str(s.get("english_name") or "").strip()
                if cn and en:
                    mp[cn] = en
        except Exception:
            pass
    _SKILL_CN_TO_EN_CACHE = mp
    return mp


def _cn_mod_to_pob_en(mod_text: str) -> str | None:
    """将 P2F 1.0 图鉴里的中文暗金词缀转换为 PoB2 可直接计算的英文标准词缀。"""
    s = str(mod_text or "").strip()
    if not s:
        return None
    # 已经是英文则直接保留
    if re.search(r"[A-Za-z]{4,}", s) and not re.search(r"[\u4e00-\u9fff]", s):
        return s

    # 取区间均值，如 (20—30) -> 25
    def _mid(txt: str) -> str:
        return re.sub(
            r"\((\d+(?:\.\d+)?)\s*[—\-~]\s*(\d+(?:\.\d+)?)\)",
            lambda m: str(int(round((float(m.group(1)) + float(m.group(2))) / 2.0))),
            txt,
        )

    s = _mid(s)
    if affixes.indirect(s) or not resistance.personal_line(s):
        return None
    if stats := affixes.flat(s):
        return "\n".join(affixes.stat_lines(stats))
    if s == "没有物理伤害":
        return "No Physical Damage"
    if "总是点燃满生命" in s:
        return "Always Ignite Full Life Enemies on Hit"

    # 附加 X - Y 基础火焰/冰霜/闪电/物理/混沌伤害
    m = re.search(r"附加\s*(\d+)\s*[-—~到至]\s*(\d+)\s*(?:点)?(?:基础)?(火焰|冰霜|闪电|物理|混沌)伤害", s)
    if m:
        em = {"火焰": "Fire", "冰霜": "Cold", "闪电": "Lightning", "物理": "Physical", "混沌": "Chaos"}[m.group(3)]
        return f"Adds {m.group(1)} to {m.group(2)} {em} Damage"

    m = re.search(r"攻击速度提高\s*(\d+(?:\.\d+)?)%", s)
    if m:
        return f"{m.group(1)}% increased Attack Speed"

    m = re.search(r"物理伤害提高\s*(\d+(?:\.\d+)?)%", s)
    if m:
        return f"{m.group(1)}% increased Physical Damage"

    m = re.search(r"元素伤害提高\s*(\d+(?:\.\d+)?)%", s)
    if m:
        return f"{m.group(1)}% increased Elemental Damage"

    m = re.search(r"火焰伤害提高\s*(\d+(?:\.\d+)?)%", s)
    if m:
        return f"{m.group(1)}% increased Fire Damage"

    m = re.search(r"暴击率提高\s*(\d+(?:\.\d+)?)%", s)
    if m:
        return f"{m.group(1)}% increased Critical Hit Chance"

    m = re.search(r"\+?(\d+)\s*生命上限|生命上限\s*\+(\d+)", s)
    if m:
        v = m.group(1) or m.group(2)
        return f"+{v} to maximum Life"

    m = re.search(r"获得技能[:：]\s*等级\s*(\d+)\s*(.+)", s)
    if m:
        sk_cn = m.group(2).strip()
        sk_en = _load_skill_cn_to_en().get(sk_cn, sk_cn)
        return f"Grants Skill: Level {m.group(1)} {sk_en}"

    return None


def patch_pob_xml_with_frontend(
    xml_text: str,
    fe_skill_groups: list[dict[str, Any]] | None = None,
    fe_uniques: list[dict[str, Any]] | None = None,
) -> tuple[str, list[str]]:
    """
    自动修补 poe.ninja 导出的残缺 1.0 PoB XML：
    1) 若 Weapon 1 缺失且前端识别到了暗金武器（如欧罗的贡品 Oro's Sacrifice），自动用 PoB2 英文基底与词缀注入 <Item> 并装备到 Weapon 1；
    2) 若前端提取的技能组比 PoB XML 完整（补回了 1.0 新技能如 Eviscerate/Infernal Step），按 1-to-1 顺序同步到 <Skills>/<SkillSet>，
       确保 Markdown 的「技能组 N」与 PoB2 的 mainSocketGroup=N 严格一一对应！
    """
    notes: list[str] = []
    if not xml_text or "<PathOfBuilding" not in xml_text:
        return xml_text, notes

    root = ET.fromstring(xml_text)
    idx = get_pob2_gem_and_skill_index()
    gems_idx = idx["gems"]
    base_cn_en = _load_base_cn_to_en()

    # 1. 补全缺失的主武器暗金（如 Weapon 1 itemId=0）
    items_el = root.find("Items")
    if items_el is not None and fe_uniques:
        existing_txt = "\n".join((it.text or "") for it in items_el.findall("Item")).lower()
        item_sets = items_el.findall("ItemSet") or [items_el]
        w1_filled = False
        for iset in item_sets:
            for sl in iset.findall("Slot"):
                if sl.attrib.get("name") == "Weapon 1" and sl.attrib.get("itemId", "0") != "0":
                    w1_filled = True
                    break

        if not w1_filled:
            max_id = max((int(it.attrib.get("id", "0")) for it in items_el.findall("Item") if str(it.attrib.get("id", "")).isdigit()), default=0)
            for u in fe_uniques:
                item_cls = str(u.get("item_class") or "")
                is_weapon = any(k in item_cls for k in ("剑", "斧", "锤", "弓", "弩", "矛", "杖", "爪", "匕", "武器", "权杖", "细剑"))
                if not is_weapon:
                    continue
                en_name = str(u.get("english_name") or "").strip()
                cn_name = str(u.get("name") or "").strip()
                if en_name and en_name.lower() in existing_txt:
                    continue
                cn_base = str(u.get("base_type") or "").strip()
                en_base = base_cn_en.get(cn_base, "")
                if not en_base:
                    # 针对双手剑等给出安全兜底基底
                    if "双手剑" in item_cls:
                        en_base = "Twilight Longsword"
                    elif "单手剑" in item_cls:
                        en_base = "Shortsword"
                    else:
                        continue
                en_mods: list[str] = []
                for m in (u.get("explicit_mods") or []):
                    conv = _cn_mod_to_pob_en(m)
                    if conv:
                        en_mods.append(conv)
                if not en_mods:
                    continue
                max_id += 1
                new_id = str(max_id)
                is_2h = "双手" in item_cls
                item_lines = [
                    "",
                    "Rarity: UNIQUE",
                    en_name or cn_name,
                    en_base,
                    "Quality: 20",
                    "Sockets: S S" if is_2h else "Sockets: S",
                    "Implicits: 0",
                    *en_mods,
                    "",
                ]
                new_el = ET.SubElement(items_el, "Item", {"id": new_id})
                new_el.text = "\n".join(item_lines)
                for iset in item_sets:
                    w1_el = None
                    for sl in iset.findall("Slot"):
                        if sl.attrib.get("name") == "Weapon 1":
                            w1_el = sl
                            break
                    if w1_el is None:
                        ET.SubElement(iset, "Slot", {"name": "Weapon 1", "itemId": new_id})
                    else:
                        w1_el.set("itemId", new_id)
                notes.append(f"已自动向 PoB2 XML 补全主武器 Weapon 1: {en_name or cn_name} ({en_base})")
                break

    # 2. 用前端完整技能组同步补全 PoB2 <Skills>/<SkillSet>（保持组序号 1-to-1 对齐）
    skills_el = root.find("Skills")
    if skills_el is not None and fe_skill_groups:
        container = next((e for e in skills_el.findall("SkillSet") if e.get("id") == skills_el.get("activeSkillSet","1")), skills_el)
        old_skills = list(container.findall("Skill"))
        if len(fe_skill_groups) > len(old_skills):
            # 备份旧组用于保留找不到 Gems.lua 条目的特殊宝石
            old_by_first: dict[str, ET.Element] = {}
            for osg in old_skills:
                og = osg.find("Gem")
                if og is not None:
                    nm0 = (og.attrib.get("nameSpec") or "").strip().lower()
                    if nm0:
                        old_by_first[nm0] = osg
                container.remove(osg)

            patched_cnt = 0
            for fsg in fe_skill_groups:
                original = fsg.get("pob_group_idx")
                if isinstance(original, int) and 1 <= original <= len(old_skills):
                    # Preserve the full XML group, including source, disabled gems and weapon flags.
                    container.append(old_skills[original-1])
                    patched_cnt += 1
                    continue
                gems_in = fsg.get("gems") or []
                first_raw = str((gems_in[0].get("raw_name") if gems_in else "") or "").strip().lower()
                sg_el = ET.SubElement(
                    container,
                    "Skill",
                    {
                        "enabled": "true" if fsg.get("enabled", True) else "false",
                        "mainActiveSkill": "1",
                        "mainActiveSkillCalcs": "1",
                        "includeInFullDPS": "nil",
                    },
                )
                if fsg.get("weapon_sets") is not None:
                    from p2f_weapon_sets import binding_ids
                    sets = binding_ids(fsg["weapon_sets"])
                    for group_id in (1, 2, 3):
                        sg_el.set(f"set{group_id}", str(group_id in sets).lower())
                added_any = False
                for gem_index, g in enumerate(gems_in):
                    raw_nm = str(g.get("raw_name") or "").strip()
                    if not raw_nm:
                        # 从 "剔骨 (Eviscerate)" 括号提取英文名
                        m_en = re.search(r"\(([A-Za-z0-9'\- ]+)\)", str(g.get("name") or ""))
                        raw_nm = m_en.group(1).strip() if m_en else str(g.get("name") or "").strip()
                    raw_nm = re.sub(r"\s*\(trigger\)\s*", "", raw_nm, flags=re.IGNORECASE).strip()
                    hit = gems_idx.get(raw_nm.lower())
                    if not hit and raw_nm.lower().endswith(" support"):
                        hit = gems_idx.get(raw_nm.lower()[:-8].strip())
                    if not hit and gem_index == 0:
                        # A linked gem must never become the active skill on a lookup miss.
                        break
                    if hit:
                        lv = str(g.get("level") or "").strip()
                        if not lv.isdigit():
                            lv = "20" if added_any is False else "1"
                        q = str(g.get("quality") or "0").strip()
                        if not q.isdigit():
                            q = "0"
                        ET.SubElement(
                            sg_el,
                            "Gem",
                            {
                                "nameSpec": hit["name"],
                                "gemId": hit["gemId"],
                                "skillId": hit["skillId"],
                                "variantId": hit["variantId"],
                                "level": lv,
                                "quality": q,
                                "enabled": "true" if g.get("enabled", True) else "false",
                                "enableGlobal1": "true",
                                "enableGlobal2": "true",
                                "count": "1",
                            },
                        )
                        added_any = True
                # 若整个组都没在 Gems.lua 命中且旧 PoB 里有对应组，回退保留旧宝石
                if not added_any and first_raw in old_by_first and not any(
                    row.get("pob_group_idx") for row in fe_skill_groups
                ):
                    container.remove(sg_el)
                    container.append(old_by_first[first_raw])
                    added_any = True
                if not added_any:
                    sg_el.set("enabled", "false")
                    notes.append(f"主技能未识别，保留空组且不计算辅助保留：{first_raw}")
                if added_any:
                    patched_cnt += 1
            notes.append(f"已同步补全 {patched_cnt}/{len(fe_skill_groups)} 组前端 1.0 技能到 PoB2 计算引擎（组号与档案 1-to-1 对齐）")

    return ET.tostring(root, encoding="unicode"), notes


def resolve_skill_group_index(xml_text: str, skill_name: str) -> int | None:
    """根据中/英文技能名在 PoB XML 的 SkillSet 中精准定位对应的 mainSocketGroup（1-based）。"""
    q = str(skill_name or "").strip()
    if not q or "<PathOfBuilding" not in xml_text:
        return None
    cn_map = _load_skill_cn_to_en()
    targets = {q.lower()}
    if q in cn_map:
        targets.add(cn_map[q].lower())
    for k_cn, v_en in cn_map.items():
        if k_cn and k_cn in q:
            targets.add(v_en.lower())
    try:
        root = ET.fromstring(xml_text)
        skills_el = root.find("Skills")
        if skills_el is None:
            return None
        container = skills_el.find("SkillSet")
        if container is None:
            container = skills_el
        for idx, sg in enumerate(container.findall("Skill"), 1):
            g0 = sg.find("Gem")
            if g0 is None:
                continue
            ns = (g0.attrib.get("nameSpec") or "").strip().lower()
            sid = (g0.attrib.get("skillId") or "").strip().lower()
            if ns in targets or any(t in ns or (len(t) >= 4 and t in sid) for t in targets):
                return idx
    except Exception:
        return None
    return None


def _inject_xml_tweaks(xml_text: str, custom_mods: str = "", main_skill_group: int | None = None) -> str:
    """在 PoB XML 中安全注入自定义词条 (<CustomModifierBlock>) 或切换主技能组，用于 What-If 模拟计算。"""
    root = ET.fromstring(xml_text)
    if main_skill_group is not None and main_skill_group >= 1:
        b_el = root.find("Build")
        if b_el is not None:
            b_el.set("mainSocketGroup", str(main_skill_group))

    if custom_mods and custom_mods.strip():
        cfg = root.find("Config")
        if cfg is None:
            cfg = ET.SubElement(root, "Config", {"activeConfigSet": "1"})
        active_id = cfg.attrib.get("activeConfigSet", "1")
        cset = None
        for cs in cfg.findall("ConfigSet"):
            if cs.attrib.get("id") == active_id:
                cset = cs
                break
        if cset is None:
            cset = ET.SubElement(cfg, "ConfigSet", {"id": active_id})
        # 追加一个启用的 CustomModifierBlock
        blk = ET.SubElement(cset, "CustomModifierBlock", {"enabled": "true", "title": "P2F_WhatIf"})
        blk.text = "\n" + custom_mods.strip() + "\n"

    return ET.tostring(root, encoding="unicode")


def _run_lua_calc_in_process(
    xml_base_path: str,
    xml_mod_path: str | None = None,
    pin_group: bool = False,
    batch_items: list[tuple[str, str]] | None = None,
    session=None,
    probe=False,
) -> dict[str, Any]:
    """在当前子进程中加载 PoB2 的 x64 lua51.dll 执行无头计算（隔离在独立子进程中，绝不影响 P2F 主服务）。"""
    t0 = time.time()
    if not (POB2_DIR / "lua51.dll").exists():
        return {"ok": False, "error": f"未找到 PoB2 运行库: {POB2_DIR / 'lua51.dll'}"}

    os.chdir(str(POB2_DIR))
    if hasattr(os, "add_dll_directory"):
        os.add_dll_directory(str(POB2_DIR))
    if not session:
        os.environ["PATH"] = str(POB2_DIR) + os.pathsep + os.environ.get("PATH", "")

    lua = ctypes.CDLL(str(POB2_DIR / "lua51.dll"))
    lua.luaL_newstate.restype = ctypes.c_void_p
    lua.luaL_openlibs.argtypes = [ctypes.c_void_p]
    lua.luaL_loadstring.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    lua.luaL_loadstring.restype = ctypes.c_int
    lua.lua_pcall.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    lua.lua_pcall.restype = ctypes.c_int
    lua.lua_tolstring.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_size_t)]
    lua.lua_tolstring.restype = ctypes.c_char_p
    lua.lua_close.argtypes = [ctypes.c_void_p]

    warm = bool(session)
    if warm:
        lua, L = session
        lua.lua_settop.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lua.lua_settop(L, 0)
    else:
        L = lua.luaL_newstate()
        lua.luaL_openlibs(L)

    keys_lua = ", ".join(f'"{k}"' for k in STAT_KEYS)
    mod_path_lua = json.dumps(xml_mod_path) if xml_mod_path else "nil"
    pin_lua = "true" if pin_group else "false"
    batch_lua_entries = []
    for bid, bpath in (batch_items or []):
        batch_lua_entries.append(f'{{id={json.dumps(str(bid))}, path={json.dumps(str(bpath))}}}')
    batch_lua = "{" + ", ".join(batch_lua_entries) + "}"

    lua_code = f"""
arg = {{}}
package.path = "./lua/?.lua;./lua/?/init.lua;./?.lua;" .. package.path
package.cpath = "./?.dll;" .. package.cpath
dofile("_SimpleGraphic.def.lua")
function GetVirtualScreenSize() return 1920, 1080 end
__callbackTable__ = {{}}
function runCallback(name, ...)
    if __callbackTable__[name] then return __callbackTable__[name](...)
    elseif __mainObject__ and __mainObject__[name] then return __mainObject__[name](__mainObject__, ...) end
end
local _orig_require = require
function require(name)
    if name == "lcurl.safe" then return end
    return _orig_require(name)
end
dofile("Launch.lua")
__mainObject__.continuousIntegrationMode = false
runCallback("OnInit")
runCallback("OnFrame")
if __mainObject__.promptMsg then
    error("PoB init error: " .. tostring(__mainObject__.promptMsg))
end

local STAT_KEYS = {{{keys_lua}}}
local PIN_GROUP = {pin_lua}
local function read_xml(p)
    local f = assert(io.open(p, "rb"))
    local s = f:read("*a")
    f:close()
    return s
end

local function json_escape(s)
    s = tostring(s or "")
    s = s:gsub('\\\\', '\\\\\\\\'):gsub('"', '\\\\"'):gsub('\\n', '\\\\n'):gsub('\\r', '')
    return '"' .. s .. '"'
end

local function extract_snapshot(build)
    local out = (build and build.calcsTab and build.calcsTab.mainOutput) or {{}}
    local parts = {{}}
    for _, k in ipairs(STAT_KEYS) do
        local v = out[k]
        if type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge then
            table.insert(parts, string.format('"%s": %.6g', k, v))
        end
    end
    local env = build and build.calcsTab and build.calcsTab.mainEnv
    if env and env.weaponSet then
        table.insert(parts, string.format('"P2FWeaponSet": %d', env.weaponSet))
    end
    local conditions = env and env.player and env.player.modDB and env.player.modDB.conditions
    if conditions then
        for _, key in ipairs({{"UsingMeleeWeapon", "UsingTwoHandedWeapon", "UsingShield"}}) do
            table.insert(parts, json_escape("P2F"..key)..":"..(conditions[key] and "1" or "0"))
        end
    end
    -- Keep hand-specific non-critical hit components separate from total DPS.
    for _, hand in ipairs({{"MainHand", "OffHand", "Spell"}}) do
        local source = hand == "Spell" and out or out[hand]
        if type(source) == "table" and (hand ~= "Spell" or not out.MainHand) then
            for _, element in ipairs({{"Physical","Fire","Cold","Lightning","Chaos"}}) do
                local v = source[element.."HitAverage"]
                if type(v)=="number" and v==v and math.abs(v)<math.huge then
                    table.insert(parts, string.format('"%s%sHitAverage": %.6g', hand, element, v))
                end
            end
        end
    end
    local supports = {{}}
    local mainName = ""
    if build and build.calcsTab and build.calcsTab.mainEnv and build.calcsTab.mainEnv.player and build.calcsTab.mainEnv.player.mainSkill then
        local ms = build.calcsTab.mainEnv.player.mainSkill
        for _, eff in ipairs(ms.effectList or {{}}) do
            local ge = eff.grantedEffect
            if ge and ge.support then
                table.insert(supports,json_escape(ge.id or ge.name))
            end
        end
        if ms.activeEffect and ms.activeEffect.grantedEffect then
            mainName = ms.activeEffect.grantedEffect.name or ""
        end
    end
    local tdps = (type(out.TotalDPS) == "number" and out.TotalDPS == out.TotalDPS) and out.TotalDPS or 0
    local cdps = (type(out.CombinedDPS) == "number" and out.CombinedDPS == out.CombinedDPS) and out.CombinedDPS or 0
    local idps = (type(out.IgniteDPS) == "number" and out.IgniteDPS == out.IgniteDPS) and out.IgniteDPS or 0
    local ddps = (type(out.TotalDotDPS) == "number" and out.TotalDotDPS == out.TotalDotDPS) and out.TotalDotDPS or 0
    local avg = (type(out.AverageDamage) == "number" and out.AverageDamage == out.AverageDamage) and out.AverageDamage or 0
    local spd = (type(out.Speed) == "number" and out.Speed == out.Speed) and out.Speed or 0
    local mcost = (type(out.ManaCost) == "number" and out.ManaCost == out.ManaCost) and out.ManaCost or 0
    return mainName, '{{' .. table.concat(parts, ", ") .. '}}', tdps, cdps, idps, ddps, avg, spd, mcost, '['..table.concat(supports,',')..']'
end

-- Granted skills can move the exported group when a weapon is swapped.
-- For procurement only, use an unambiguous active gem, never a support or a DPS fallback.
local function purchase_group(build, xml, fallback)
    local wanted = xml:match('p2fActiveGem="([^"]+)"')
    if not PIN_GROUP or not wanted or not build.skillsTab then return fallback end
    local found
    for i, group in ipairs(build.skillsTab.socketGroupList or {{}}) do
        if group.enabled then
            for _, gem in ipairs(group.gemList or {{}}) do
                if gem.enabled ~= false and gem.nameSpec and gem.nameSpec:lower() == wanted then
                    if i == fallback then return i end
                    if found and found ~= i then return fallback end
                    found = i
                end
            end
        end
    end
    return found or fallback
end

-- Read calculated reservation per active skill before the main-group sweep moves on.
local function spirit_trace(build)
    local env = build.calcsTab and build.calcsTab.mainEnv
    local player = env and env.player
    local rows = {{}}
    for _, skill in ipairs(player and player.activeSkillList or {{}}) do
        local data = skill.skillData or {{}}
        local amount = data.SpiritReservedBase
        if type(amount) == "number" and amount > 0 and amount < math.huge and
            (skill.actor == player or data.reservesInAllWeaponSets) then
            local effect = skill.activeEffect and skill.activeEffect.grantedEffect
            local name = effect and effect.name or "?"
            table.insert(rows, '{{"skill":' .. json_escape(name) .. ',"amount":' .. tostring(amount) .. '}}')
        end
    end
    return '[' .. table.concat(rows, ',') .. ']'
end

local function calc_file(p, sweep_all)
    local xml = read_xml(p)
    __mainObject__.main:SetMode("BUILD", false, "P2FCalc", xml)
    runCallback("OnFrame")
    runCallback("OnFrame")
    local build = __mainObject__.main.modes["BUILD"]
    local initGrp = purchase_group(build, xml, build.mainSocketGroup or 1)
    if initGrp ~= build.mainSocketGroup then
        build.mainSocketGroup = initGrp
        build.buildFlag = true
        runCallback("OnFrame")
    end
    local mainName, statsJson, tdps0, cdps0 = extract_snapshot(build)
    local chosenGrp = initGrp
    local reserved = spirit_trace(build)
    local bestReserved = reserved

    local allParts = {{}}
    local bestGrp = initGrp
    local bestScore = math.max(tdps0, cdps0)
    local bestName = mainName
    local bestStats = statsJson

    if sweep_all and build and build.skillsTab and build.skillsTab.socketGroupList then
        local sgList = build.skillsTab.socketGroupList
        local maxSweep = math.min(#sgList, 14)
        for idx = 1, maxSweep do
            local sg = sgList[idx]
            if sg and sg.enabled and sg.gemList and #sg.gemList > 0 then
                build.mainSocketGroup = idx
                build.buildFlag = true
                runCallback("OnFrame")
                local gn, gs, td, cd, ig, dd, av, sp, mc = extract_snapshot(build)
                local sc = math.max(td, cd, dd)
                if sc > 1 or #sg.gemList >= 4 then
                    table.insert(allParts, string.format(
                        '{{"group": %d, "name": %s, "gems_count": %d, "TotalDPS": %.6g, "CombinedDPS": %.6g, "IgniteDPS": %.6g, "TotalDotDPS": %.6g, "AverageDamage": %.6g, "Speed": %.4g, "ManaCost": %.4g}}',
                        idx, json_escape(gn), #sg.gemList, td, cd, ig, dd, av, sp, mc
                    ))
                end
                if (not PIN_GROUP) and sc > bestScore then
                    bestScore = sc
                    bestGrp = idx
                    bestName = gn
                    bestStats = gs
                    bestReserved = spirit_trace(build)
                end
            end
        end
        -- 若未固定技能组且默认组 DPS=0，自动切到最高 DPS 技能组
        if (not PIN_GROUP) and math.max(tdps0, cdps0) < 1 and bestScore > 1 then
            chosenGrp = bestGrp
            mainName = bestName
            statsJson = bestStats
            reserved = bestReserved
        elseif initGrp ~= build.mainSocketGroup then
            build.mainSocketGroup = initGrp
            build.buildFlag = true
            runCallback("OnFrame")
        end
    end

    return '{{"main_skill": ' .. json_escape(mainName) .. ', "main_skill_group": ' .. tostring(chosenGrp) .. ', "stats": ' .. statsJson .. ', "spirit_reservations": ' .. reserved .. ', "all_skills_dps": [' .. table.concat(allParts, ", ") .. ']}}'
end

local base_json = calc_file({json.dumps(xml_base_path)}, true)
local base_grp = tonumber(base_json:match('"main_skill_group":%s*(%d+)')) or 1
local mod_path = {mod_path_lua}
local batch_list = {batch_lua}
if #batch_list > 0 then
    local b_parts = {{}}
    for _, item in ipairs(batch_list) do
        local xml = read_xml(item.path)
        __mainObject__.main:SetMode("BUILD", false, "P2FCalc", xml)
        runCallback("OnFrame")
        local b = __mainObject__.main.modes["BUILD"]
        local selected_grp = purchase_group(b, xml, base_grp)
        if b.mainSocketGroup ~= selected_grp then
            b.mainSocketGroup = selected_grp
            b.buildFlag = true
        end
        runCallback("OnFrame")
        local mn, sj, _, _, _, _, _, _, _, linked = extract_snapshot(b)
        local arena = {{}}
        for _, active in ipairs(b.calcsTab.mainEnv.player.activeSkillList or {{}}) do
            local ge = active.activeEffect and active.activeEffect.grantedEffect
            if ge and ge.id == "WeaponmasterBloodLossReservationPlayer" then
                local effects = {{}}
                for _, eff in ipairs(active.effectList or {{}}) do
                    if eff.grantedEffect and eff.grantedEffect.support then
                        table.insert(effects, json_escape(eff.grantedEffect.id))
                    end
                end
                table.insert(arena, '['..table.concat(effects,',')..']')
            end
        end
        table.insert(b_parts, '{{"id": ' .. json_escape(item.id) .. ', "main_skill": ' .. json_escape(mn) .. ', "supports": ' .. linked .. ', "spirit_reservations": ' .. spirit_trace(b) .. ', "arena": [' .. table.concat(arena,",") .. '], "stats": ' .. sj .. '}}')
    end
    return '{{"base": ' .. base_json .. ', "batch": [' .. table.concat(b_parts, ", ") .. ']}}'
elseif mod_path then
    local mod_json = calc_file(mod_path, false)
    return '{{"base": ' .. base_json .. ', "modified": ' .. mod_json .. '}}'
else
    return '{{"base": ' .. base_json .. '}}'
end
""".encode("utf-8")

    if probe:
        # Stream plain data to PoB. Never interpolate item text into Lua source.
        lua_code = lua_code[:lua_code.index(b"local STAT_KEYS =")] + b"""
local results = {}
for line in io.lines() do
    local ok, mods, extra = pcall(modLib.parseMod, (line:gsub("%s+$","")))
    local state = not ok and "error" or not mods and "unsupported" or extra and string.find(extra,"%S") and "partial" or "parsed"
    table.insert(results, '"' .. state .. '"')
end
return '{"probe":[' .. table.concat(results, ",") .. ']}'
"""
    if warm:
        lua_code = lua_code[lua_code.index(b"local STAT_KEYS ="):]
    rc = lua.luaL_loadstring(L, lua_code)
    if rc != 0:
        err = lua.lua_tolstring(L, -1, None)
        lua.lua_close(L)
        return {"ok": False, "error": f"Lua load error: {err.decode('utf-8', errors='replace') if err else rc}"}

    rc = lua.lua_pcall(L, 0, 1, 0)
    res = lua.lua_tolstring(L, -1, None)
    txt = res.decode("utf-8", errors="replace") if res else ""
    if session is None or rc:
        lua.lua_close(L)
    elif not warm:
        session.extend([lua,L])

    if rc != 0:
        return {"ok": False, "error": f"PoB2 Lua 执行报错: {txt}"}

    try:
        parsed = json.loads(txt)
    except Exception as e:
        return {"ok": False, "error": f"PoB2 输出解析失败: {e}", "raw": txt[:500]}

    if probe:
        return parsed
    out: dict[str, Any] = {
        "ok": True,
        "pob_version": get_local_pob2_version(),
        "elapsed_sec": round(time.time() - t0, 2),
        "main_skill": parsed["base"].get("main_skill", ""),
        "main_skill_group": parsed["base"].get("main_skill_group"),
        "stats": parsed["base"].get("stats", {}),
        "all_skills_dps": parsed["base"].get("all_skills_dps", []),
        "spirit_reservations": parsed["base"].get("spirit_reservations", []),
    }
    if "modified" in parsed:
        b_st = out["stats"]
        m_st = parsed["modified"].get("stats", {})
        diff: dict[str, Any] = {}
        for k in STAT_KEYS:
            bv = b_st.get(k)
            mv = m_st.get(k)
            if bv is None or mv is None:
                continue
            delta = round(mv - bv, 4)
            if abs(delta) >= 1e-4:
                pct = round((delta / bv) * 100.0, 2) if abs(bv) > 1e-6 else None
                diff[k] = {"before": bv, "after": mv, "delta": delta, "pct": pct}
        out["modified_stats"] = m_st
        out["diff"] = diff
    if "batch" in parsed:
        b_st = out["stats"]
        b_dps = max(float(b_st.get("CombinedDPS") or 0), float(b_st.get("TotalDPS") or 0))
        b_ehp = float(b_st.get("TotalEHP") or 0)
        b_life = float(b_st.get("Life") or 0)
        batch_out: dict[str, Any] = {}
        for row in parsed.get("batch") or []:
            rid = str(row.get("id") or "")
            mst = row.get("stats") or {}
            m_dps = max(float(mst.get("CombinedDPS") or 0), float(mst.get("TotalDPS") or 0))
            m_ehp = float(mst.get("TotalEHP") or 0)
            m_life = float(mst.get("Life") or 0)
            dps_pct = round(((m_dps - b_dps) / b_dps) * 100.0, 2) if b_dps > 1.0 else 0.0
            ehp_pct = round(((m_ehp - b_ehp) / b_ehp) * 100.0, 2) if b_ehp > 1.0 else 0.0
            batch_out[rid] = {
                "main_skill": row.get("main_skill", ""),
                "supports": row.get("supports", []),
                "arena": row.get("arena", []),
                "spirit_reservations": row.get("spirit_reservations", []),
                "stats": mst,
                "dps_before": round(b_dps, 1),
                "dps_after": round(m_dps, 1),
                "dps_pct": dps_pct,
                "ehp_before": round(b_ehp, 1),
                "ehp_after": round(m_ehp, 1),
                "ehp_pct": ehp_pct,
                "life_delta": round(m_life - b_life, 1),
            }
        out["batch"] = batch_out
    return out


_session = contextvars.ContextVar("pob_session", default=None)


class _Worker:
    proc = None

    def request(self, path, manifest, pin, timeout):
        if self.proc is None:
            self.proc = subprocess.Popen(
                [sys.executable, "-u", str(Path(__file__).resolve()), "--resident"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.responses = queue.Queue()
            self.reader = threading.Thread(target=self.read, daemon=True)
            self.reader.start()
        self.proc.stdin.write((json.dumps([path,manifest,pin]) + "\n").encode())
        self.proc.stdin.flush()
        try:
            return self.responses.get(timeout=timeout)
        except queue.Empty:
            self.close()
            return {"ok":False,"error":"PoB 批次超时"}

    def read(self):
        try:
            for line in self.proc.stdout:
                if line.startswith(b"P2F_RESULT "):
                    self.responses.put(json.loads(line[11:]))

        finally:
            self.responses.put({"ok":False,"error":"PoB 计算进程已退出"})

    def close(self):
        if self.proc:
            self.proc.kill()
            self.proc.wait()
            self.proc.stdin.close()
            self.reader.join(timeout=1)
            self.proc.stdout.close()
            self.proc = None


def _can_split():
    """A second isolated Lua VM needs about 1 GiB plus space for the game."""
    if (os.cpu_count() or 1) < 6 or os.getenv("P2F_SERIAL_POB") == "1":
        return False
    if os.name != "nt":
        return False
    try:
        # MEMORYSTATUSEX begins with two DWORDs, total physical and available physical.
        info = (ctypes.c_uint64 * 8)()
        info[0] = ctypes.sizeof(info)
        return bool(ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info))) and info[2] >= 5 * 1024**3
    except (OSError, AttributeError):
        return False


def _wide_batch():
    # Reserve headroom for the game and other concurrent calculations.
    if not _can_split() or (os.cpu_count() or 1)<12:
        return False
    try:
        info=(ctypes.c_uint64*8)()
        info[0]=ctypes.sizeof(info)
        return bool(ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info))) and info[2]>=10*1024**3
    except (OSError, AttributeError):
        return False


class _Search:
    def __init__(self):
        self.primary = _Worker()
        self.second = None
        self.extra = []
        self.solved_models = {}
        self.verified_rows = {}
        self.last_base = None

    def measured(self, path, manifest, pin, timeout, keys, base):
        """Exact injected inputs only. Cache lifetime is one warm_search."""
        from copy import deepcopy
        wanted=dict(zip((k for k,_ in manifest),keys,strict=True))
        if not manifest or len(wanted)!=len(manifest):
            return self.request(path,manifest,pin,timeout)
        if self.last_base!=base:
            self.verified_rows.clear()
            self.last_base=base
        known={k:deepcopy(self.verified_rows[key]) for k,key in wanted.items() if key in self.verified_rows}
        missing=[row for row in manifest if row[0] not in known]
        # Run at least one row to return fresh base statistics and metadata.
        result=self.request(path,missing or manifest[:1],pin,timeout)
        if not result.get("ok"):
            return result
        rows=result.get("batch",{})
        if any(k not in rows for k,_ in (missing or manifest[:1])):
            return {"ok":False,"error":"PoB 复算结果不完整"}
        for k,row in rows.items():
            if len(self.verified_rows)<512 and row.get("stats") and k in wanted:
                self.verified_rows[wanted[k]]=deepcopy(row)
        known.update(rows)
        result["batch"]={k:known[k] for k in wanted}
        return result

    def request(self, path, manifest, pin, timeout):
        if len(manifest) < 28 or (self.second is None and not _can_split()):
            return self.primary.request(path, manifest, pin, timeout)
        from concurrent.futures import ThreadPoolExecutor
        if self.second is None:
            self.second = _Worker()
        workers = [self.primary, self.second]
        if len(manifest)>=80 and _wide_batch():
            if not self.extra:
                self.extra = [_Worker(),_Worker()]
            workers.extend(self.extra)
        count=len(workers)
        with ThreadPoolExecutor(max_workers=count-1) as executor:
            tasks=[executor.submit(w.request,path,manifest[i::count],pin,timeout)
                   for i,w in enumerate(workers[1:],1)]
            first=self.primary.request(path,manifest[::count],pin,timeout)
            results=[first,*(task.result() for task in tasks)]
        combined={}
        for i,result in enumerate(results):
            if not result.get("ok"):
                return result
            if set(result.get("batch",{}))!={k for k,_ in manifest[i::count]}:
                return {"ok":False,"error":"PoB 分批计算结果不完整"}
            combined.update(result["batch"])
        if len(combined) != len(manifest) or any(k not in combined for k, _ in manifest):
            return {"ok": False, "error": "PoB 分批计算结果不完整"}
        first["batch"] = {k: combined[k] for k, _ in manifest}
        return first

    def close(self):
        self.primary.close()
        if self.second:
            self.second.close()
        for w in self.extra:
            w.close()


def warm_search(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        if _session.get() is not None:
            return fn(*args,**kwargs)
        worker = _Search()
        token = _session.set(worker)
        try:
            return fn(*args,**kwargs)
        finally:
            _session.reset(token)
            worker.close()
    return wrapper


def batch_what_if_pob_xml(
    xml_text: str,
    scenarios: list[dict[str, str]],
    main_skill_group: int | None = None,
    skill_name: str = "",
    timeout_sec: int = 45,
) -> dict[str, Any]:
    """
    单次 Lua VM 启动批量跑多个 What-If 装备换装模拟（典型 15~30 个候选约 3~5 秒），
    返回每个 scenario 的精确 PoB2 实算 CombinedDPS / TotalEHP / Life 变化百分比！
    """
    if not (POB2_DIR / "lua51.dll").exists():
        return {"ok": False, "error": f"本地 PoB2 未安装: {POB2_DIR}"}
    if not scenarios:
        return {"ok": False, "error": "scenarios 为空"}

    resolved_group = main_skill_group
    if resolved_group is None and skill_name and skill_name.strip():
        resolved_group = resolve_skill_group_index(xml_text, skill_name.strip())
    pin_group = resolved_group is not None

    with tempfile.TemporaryDirectory(prefix="p2f_pob_batch_") as td:
        td_p = Path(td)
        base_xml = _inject_xml_tweaks(xml_text, custom_mods="", main_skill_group=resolved_group)
        base_file = td_p / "base.xml"
        base_file.write_text(base_xml, encoding="utf-8")

        import hashlib
        worker = _session.get()
        keys = []
        manifest: list[list[str]] = []
        for idx, sc in enumerate(scenarios):
            sid = str(sc.get("id") or f"s{idx}")
            cmods = str(sc.get("custom_mods") or "").strip()
            s_xml = _inject_xml_tweaks(sc.get("xml") or xml_text, custom_mods=cmods, main_skill_group=resolved_group)
            s_file = td_p / f"sc_{idx}.xml"
            s_file.write_text(s_xml, encoding="utf-8")
            manifest.append([sid, str(s_file)])
            if worker:
                keys.append(hashlib.sha256(s_xml.encode()).digest())

        if worker:
            return worker.measured(str(base_file),manifest,pin_group,timeout_sec,keys,
                                   (pin_group,hashlib.sha256(base_xml.encode()).digest()))
        mf_file = td_p / "batch_manifest.json"
        mf_file.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

        args = [
            sys.executable, str(Path(__file__).resolve()),
            "--worker", "--xml", str(base_file),
            "--batch-file", str(mf_file),
        ]
        if pin_group:
            args.append("--pin-group")

        creationflags = 0x08000000 if os.name == "nt" else 0
        try:
            proc = subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
                creationflags=creationflags,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"PoB2 批量计算超时（>{timeout_sec}秒）"}
        except Exception as e:
            return {"ok": False, "error": f"启动 PoB2 批量子进程失败: {e}"}

        for line in reversed((proc.stdout or "").splitlines()):
            s = line.strip()
            if s.startswith("{") and s.endswith("}"):
                try:
                    return json.loads(s)
                except Exception:
                    pass
        return {
            "ok": False,
            "error": f"PoB2 批量子进程未返回有效结果 (exit={proc.returncode})",
            "stderr": (proc.stderr or "")[-400:],
        }


def calculate_pob_xml_isolated(
    xml_text: str,
    custom_mods: str = "",
    main_skill_group: int | None = None,
    skill_name: str = "",
    timeout_sec: int = 30,
) -> dict[str, Any]:
    """通过隔离的 Python 子进程运行 PoB2 无头计算，确保绝对不崩溃且不阻塞主服务。"""
    if not (POB2_DIR / "lua51.dll").exists():
        return {"ok": False, "error": f"本地 PoB2 未安装: {POB2_DIR}"}

    resolved_group = main_skill_group
    if resolved_group is None and skill_name and skill_name.strip():
        resolved_group = resolve_skill_group_index(xml_text, skill_name.strip())
    pin_group = resolved_group is not None

    with tempfile.TemporaryDirectory(prefix="p2f_pob_") as td:
        td_p = Path(td)
        base_xml = _inject_xml_tweaks(xml_text, custom_mods="", main_skill_group=resolved_group)
        base_file = td_p / "base.xml"
        base_file.write_text(base_xml, encoding="utf-8")

        args = [sys.executable, str(Path(__file__).resolve()), "--worker", "--xml", str(base_file)]
        if pin_group:
            args.append("--pin-group")
        if custom_mods and custom_mods.strip():
            mod_xml = _inject_xml_tweaks(xml_text, custom_mods=custom_mods, main_skill_group=resolved_group)
            mod_file = td_p / "mod.xml"
            mod_file.write_text(mod_xml, encoding="utf-8")
            args.extend(["--mod-xml", str(mod_file)])

        creationflags = 0x08000000 if os.name == "nt" else 0
        try:
            proc = subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
                creationflags=creationflags,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"PoB2 计算超时（>{timeout_sec}秒）"}
        except Exception as e:
            return {"ok": False, "error": f"启动 PoB2 子进程失败: {e}"}

        # 从 stdout 最后一行 JSON 解析结果（跳过 Lua 启动日志行）
        for line in reversed((proc.stdout or "").splitlines()):
            s = line.strip()
            if s.startswith("{") and s.endswith("}"):
                try:
                    return json.loads(s)
                except Exception:
                    pass
        return {
            "ok": False,
            "error": f"PoB2 子进程未返回有效结果 (exit={proc.returncode})",
            "stderr": (proc.stderr or "")[-400:],
            "stdout_tail": (proc.stdout or "")[-400:],
        }


def main() -> None:
    parser = argparse.ArgumentParser(description="P2F PoB2 Headless Calculator & Updater")
    parser.add_argument("--probe-affixes", action="store_true")
    parser.add_argument("--resident", action="store_true")
    parser.add_argument("--worker", action="store_true", help="Internal worker mode")
    parser.add_argument("--xml", help="Path to base PoB XML")
    parser.add_argument("--mod-xml", help="Optional path to modified What-If PoB XML")
    parser.add_argument("--batch-file", help="Optional JSON file of [[id, xml_path], ...] for single-VM batch What-If")
    parser.add_argument("--pin-group", action="store_true", help="Keep specified mainSocketGroup pinned")
    parser.add_argument("--check-update", action="store_true", help="Check GitHub for PoB2 updates")
    parser.add_argument("--update", action="store_true", help="Apply incremental PoB2 update")
    args = parser.parse_args()

    if args.check_update or args.update:
        res = check_pob2_update(apply=bool(args.update))
        print(json.dumps(res, ensure_ascii=False))
        return

    if args.probe_affixes:
        print("\nP2F_PROBE " + json.dumps(_run_lua_calc_in_process("", probe=True)), flush=True)
        return
    if args.resident:
        session = []
        for line in sys.stdin:
            path, batch, pin = json.loads(line)
            res = _run_lua_calc_in_process(path, pin_group=pin, batch_items=batch, session=session)
            print("\nP2F_RESULT " + json.dumps(res), flush=True)
            if not res.get("ok"):
                break
        return

    if args.worker and args.xml:
        b_items = None
        if args.batch_file:
            b_items = [(x[0], x[1]) for x in json.loads(Path(args.batch_file).read_text(encoding="utf-8"))]
        res = _run_lua_calc_in_process(args.xml, args.mod_xml, pin_group=bool(args.pin_group), batch_items=b_items)
        # 单独一行 JSON 结尾供父进程精准读取
        print("\n" + json.dumps(res, ensure_ascii=False), flush=True)
        return

    parser.print_help()


if __name__ == "__main__":
    main()
