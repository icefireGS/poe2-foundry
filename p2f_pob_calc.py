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
import base64
import ctypes
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from typing import Any

POB2_DIR = Path(r"C:\Users\11969\.gemini\antigravity\scratch\pob2")
P2F_DIR = Path(__file__).resolve().parent
GITHUB_REPO = "PathOfBuildingCommunity/PathOfBuilding-PoE2"

STAT_KEYS = [
    "TotalDPS", "CombinedDPS", "FullDPS", "TotalDotDPS", "IgniteDPS", "BleedDPS", "PoisonDPS",
    "AverageDamage", "Speed", "CritChance", "CritMultiplier", "HitChance",
    "ManaCost", "LifeCost", "ManaRegenRecovery",
    "Life", "EnergyShield", "Mana", "Spirit", "SpiritUnreserved",
    "Armour", "Evasion", "PhysicalDamageReduction", "EffectiveBlockChance",
    "FireResist", "ColdResist", "LightningResist", "ChaosResist",
    "TotalEHP", "PhysicalMaximumHitTaken", "FireMaximumHitTaken",
    "ColdMaximumHitTaken", "LightningMaximumHitTaken", "ChaosMaximumHitTaken",
    "EffectiveMovementSpeedMod",
]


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
) -> dict[str, Any]:
    """在当前子进程中加载 PoB2 的 x64 lua51.dll 执行无头计算（隔离在独立子进程中，绝不影响 P2F 主服务）。"""
    t0 = time.time()
    if not (POB2_DIR / "lua51.dll").exists():
        return {"ok": False, "error": f"未找到 PoB2 运行库: {POB2_DIR / 'lua51.dll'}"}

    os.chdir(str(POB2_DIR))
    if hasattr(os, "add_dll_directory"):
        os.add_dll_directory(str(POB2_DIR))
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

    L = lua.luaL_newstate()
    lua.luaL_openlibs(L)

    keys_lua = ", ".join(f'"{k}"' for k in STAT_KEYS)
    mod_path_lua = json.dumps(xml_mod_path) if xml_mod_path else "nil"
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

local function calc_file(p)
    local xml = read_xml(p)
    __mainObject__.main:SetMode("BUILD", false, "P2FCalc", xml)
    runCallback("OnFrame")
    runCallback("OnFrame")
    local build = __mainObject__.main.modes["BUILD"]
    local out = (build and build.calcsTab and build.calcsTab.mainOutput) or {{}}
    local parts = {{}}
    for _, k in ipairs(STAT_KEYS) do
        local v = out[k]
        if type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge then
            table.insert(parts, string.format('"%s": %.6g', k, v))
        end
    end
    local mainName = ""
    if build and build.calcsTab and build.calcsTab.mainEnv and build.calcsTab.mainEnv.player and build.calcsTab.mainEnv.player.mainSkill then
        local ms = build.calcsTab.mainEnv.player.mainSkill
        if ms.activeEffect and ms.activeEffect.grantedEffect then
            mainName = ms.activeEffect.grantedEffect.name or ""
        end
    end
    return '{{"main_skill": ' .. json_escape(mainName) .. ', "stats": {{' .. table.concat(parts, ", ") .. '}}}}'
end

local base_json = calc_file({json.dumps(xml_base_path)})
local mod_path = {mod_path_lua}
if mod_path then
    local mod_json = calc_file(mod_path)
    return '{{"base": ' .. base_json .. ', "modified": ' .. mod_json .. '}}'
else
    return '{{"base": ' .. base_json .. '}}'
end
""".encode("utf-8")

    rc = lua.luaL_loadstring(L, lua_code)
    if rc != 0:
        err = lua.lua_tolstring(L, -1, None)
        lua.lua_close(L)
        return {"ok": False, "error": f"Lua load error: {err.decode('utf-8', errors='replace') if err else rc}"}

    rc = lua.lua_pcall(L, 0, 1, 0)
    res = lua.lua_tolstring(L, -1, None)
    txt = res.decode("utf-8", errors="replace") if res else ""
    lua.lua_close(L)

    if rc != 0:
        return {"ok": False, "error": f"PoB2 Lua 执行报错: {txt}"}

    try:
        parsed = json.loads(txt)
    except Exception as e:
        return {"ok": False, "error": f"PoB2 输出解析失败: {e}", "raw": txt[:500]}

    out: dict[str, Any] = {
        "ok": True,
        "pob_version": get_local_pob2_version(),
        "elapsed_sec": round(time.time() - t0, 2),
        "main_skill": parsed["base"].get("main_skill", ""),
        "stats": parsed["base"].get("stats", {}),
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
    return out


def calculate_pob_xml_isolated(
    xml_text: str,
    custom_mods: str = "",
    main_skill_group: int | None = None,
    timeout_sec: int = 30,
) -> dict[str, Any]:
    """通过隔离的 Python 子进程运行 PoB2 无头计算，确保绝对不崩溃且不阻塞主服务。"""
    if not (POB2_DIR / "lua51.dll").exists():
        return {"ok": False, "error": f"本地 PoB2 未安装: {POB2_DIR}"}

    with tempfile.TemporaryDirectory(prefix="p2f_pob_") as td:
        td_p = Path(td)
        base_xml = _inject_xml_tweaks(xml_text, custom_mods="", main_skill_group=main_skill_group)
        base_file = td_p / "base.xml"
        base_file.write_text(base_xml, encoding="utf-8")

        args = [sys.executable, str(Path(__file__).resolve()), "--worker", "--xml", str(base_file)]
        if custom_mods and custom_mods.strip():
            mod_xml = _inject_xml_tweaks(xml_text, custom_mods=custom_mods, main_skill_group=main_skill_group)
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
    parser.add_argument("--worker", action="store_true", help="Internal worker mode")
    parser.add_argument("--xml", help="Path to base PoB XML")
    parser.add_argument("--mod-xml", help="Optional path to modified What-If PoB XML")
    parser.add_argument("--check-update", action="store_true", help="Check GitHub for PoB2 updates")
    parser.add_argument("--update", action="store_true", help="Apply incremental PoB2 update")
    args = parser.parse_args()

    if args.check_update or args.update:
        res = check_pob2_update(apply=bool(args.update))
        print(json.dumps(res, ensure_ascii=False))
        return

    if args.worker and args.xml:
        res = _run_lua_calc_in_process(args.xml, args.mod_xml)
        # 单独一行 JSON 结尾供父进程精准读取
        print("\n" + json.dumps(res, ensure_ascii=False), flush=True)
        return

    parser.print_help()


if __name__ == "__main__":
    main()
