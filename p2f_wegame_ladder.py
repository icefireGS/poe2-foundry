"""Read only publicly shared characters shown on the WeGame PoE2 ladder."""
import re
import time
from functools import lru_cache

import p2f_wegame_importer as wg

# Verified WeGame ordinary league, not a rolling alias.
LEAGUE = "1152921504606849985"
LEAGUE_NAME = "瓦尔克拉斯征服者"
PAGE = 9
SHARE = "https://www.wegame.com.cn/helper/poe2/#/share/"


def rank_page(league, base="", ascendancy="", offset=0):
    if not re.fullmatch(r"[0-9]{1,24}", str(league)) or type(offset) is not int or not 0 <= offset <= 999:
        raise ValueError("无效赛季或天梯偏移")
    filters = [dict(key=k, value=v, operator="=") for k, v in (
        ("league_id", str(league)), ("base_class", base), ("ascendancy_class", ascendancy))]
    page = wg._post_wegame("GetRank", dict(role_id="", offset=offset, limit=PAGE,
                                            filters=filters, from_src="poe2_helper"))
    rows = []
    for e in page.get("entries") or []:
        if str(e.get("league_id")) != str(league) or (ascendancy and e.get("role_class_name") != ascendancy):
            raise ValueError("天梯没有应用所选赛季或升华")
        code = e.get("share_code") or ""
        level = e.get("level")
        if type(level) is not int or not 1 <= level <= 100:
            continue
        skills = [s.get("name") for s in e.get("skills") or [] if s.get("name")]
        rows.append(dict(level=level, ascendancy=e.get("role_class_name"), skills=skills,
                         url=SHARE + code if re.fullmatch(r"[A-Za-z0-9_=-]{16,256}", code) else None))
    return rows


def find(league, base, ascendancy, low, high, skill="", limit=5):
    """Descend the public level-sorted pages; bound requests even for rare skills."""
    if not (1 <= low <= high <= 100 and 1 <= limit <= 9):
        raise ValueError("等级范围或数量不正确")

    @lru_cache(maxsize=None)
    def read(index):
        if read.cache_info().misses > 1:
            time.sleep(0.6)
        return rank_page(league, base, ascendancy, index * PAGE)

    left, right = 0, 111
    while left < right and high < 100:
        mid = (left + right) // 2
        rows = read(mid)
        if rows and min(r["level"] for r in rows) > high:
            left = mid + 1
        else:
            right = mid
    found = {}
    for index in range(left, min(112, left + 5)):
        rows = read(index)
        for row in rows:
            if row["url"] and low <= row["level"] <= high and (not skill or skill in row["skills"]):
                found[row["url"]] = row
                if len(found) == limit:
                    return list(found.values())
        if not rows or min(r["level"] for r in rows) < low:
            break
    return list(found.values())


def search(params):
    import p2f_build_profiles as profiles
    import p2f_worn_pob as worn

    term = str(params.get("ascendancy") or "").strip()
    aliases = {"武器大师": "Master at Arms", "萨满": "Shaman", "塑时术师": "Chronomancer",
               "潜行者": "Infiltrator", "夏乌拉追随者": "Acolyte of Chayula"}
    name = aliases.get(term, profiles.classes().get(term, term)).casefold()
    classes = worn.classes()
    asc = next((k for k, v in classes.items() if v[2] != "0" and
                name in (k.casefold(), wg.CLASS_CN_MAP.get(k, "").split("(")[0].strip().casefold())), None)
    if not name or not asc:
        raise ValueError("请提供有效升华名称，支持英文全名")
    low, high = params.get("min_level", 65), params.get("max_level", 75)
    if type(low) is not int or type(high) is not int:
        raise ValueError("等级需为整数")
    entries = find(LEAGUE, classes[asc][1], asc, low, high, str(params.get("skill_id") or "").strip())
    return dict(source="WeGame 天梯", league=LEAGUE_NAME, entries=entries,
                rule="仅返回有限页内公开分享。技能 ID 为天梯线索，须按角色详情复核等级、主技能、武器组及实际启用状态。"
                     "只能作为目标 BD 导入，不能绑定为我的角色。空结果不代表该流派不存在。")
