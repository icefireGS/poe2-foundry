"""Direct character stats shared by the procurement solver and PoB translator."""

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import p2f_resistance as resistance

ATTR = {
    "力量": "str",
    "敏捷": "dex",
    "智慧": "int",
    "智力": "int",
    "strength": "str",
    "dexterity": "dex",
    "intelligence": "int",
}
ELEMENT = {
    "火焰": "fire",
    "冰霜": "cold",
    "闪电": "light",
    "混沌": "chaos",
    "fire": "fire",
    "cold": "cold",
    "lightning": "light",
    "chaos": "chaos",
}
EN = {
    "str": "Strength",
    "dex": "Dexterity",
    "int": "Intelligence",
    "fire": "Fire",
    "cold": "Cold",
    "light": "Lightning",
    "chaos": "Chaos",
}
NUM = r"([+-]?\d+(?:\.\d+)?)"


def flat(line):
    """Only direct, unconditional additions. Never read the first number of a scaling condition."""
    text = re.sub(r"^\[[^\]]+\]\s*", "", str(line or "")).strip().lower()
    text = re.sub(
        r"\((\d+(?:\.\d+)?)\s*[—\-~至]\s*(\d+(?:\.\d+)?)\)",
        lambda m: f"{(float(m[1]) + float(m[2])) / 2:g}",
        text,
    )
    front = re.fullmatch(NUM + r"\s*(%?)\s*(?:to\s+|点\s*)?(.+)", text)
    back = re.fullmatch(r"(.+?)\s*" + NUM + r"\s*(%?)", text)
    if front:
        value, percent, name = front.groups()
    elif back:
        name, value, percent = back.groups()
    else:
        return {}
    name = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", name.strip())
    if name in ("所有元素抗性", "全元素抗性", "all elemental resistances", "all elemental resistance"):
        keys = ("fire", "cold", "light")
    elif name in ("所有属性", "全属性", "全能力", "所有能力", "all attributes") and not percent:
        keys = ("str", "dex", "int")
    else:
        stripped = re.sub(r"(?:抗性| resistances?)$", "", name)
        mapping = ELEMENT if stripped != name else ATTR
        if percent and mapping is ATTR:
            return {}
        parts = re.split(r"\s*(?:、|, |与|和|及|and|/)\s*", stripped)
        keys = [mapping.get(re.sub(r"(?:抗性| resistances?)$", "", part)) for part in parts]
        if not all(keys):
            return {}
    return {key: float(value) for key in keys}


def stat_lines(stats):
    if set(stats) == {"str", "dex", "int"} and len(set(stats.values())) == 1:
        return [f"{stats['str']:+g} to all Attributes"]
    if set(stats) == {"fire", "cold", "light"} and len(set(stats.values())) == 1:
        return [f"{stats['fire']:+g}% to all Elemental Resistances"]
    return [
        f"{v:+g} to {EN[k]}" if k in ("str", "dex", "int") else f"{v:+g}% to {EN[k]} Resistance"
        for k, v in stats.items()
    ]


def special(line):
    """Exact effect scope matters. Only translate the supported wording."""
    s = re.sub(r"\s+", "", line)
    if s == "火之化身":
        return "Avatar of Fire"
    if s == "使用该武器击中时必定点燃满血目标":
        return "Hits with this Weapon always Ignite targets that are on Full Life"
    m = re.fullmatch(r"\+?(\d+)点?(命中值|护甲|闪避值|晕眩阈值|精魂)", s)
    if m:
        stat = {
            "命中值": "Accuracy Rating",
            "护甲": "Armour",
            "闪避值": "Evasion Rating",
            "晕眩阈值": "Stun Threshold",
            "精魂": "Spirit",
        }[m[2]]
        return f"+{m[1]} to {stat}"
    m = re.fullmatch(
        r"(生命上限|最大生命|魔力上限|最大魔力|魔力再生率|魔力回复率|能量护盾充能率|格挡几率)提高(\d+(?:\.\d+)?)%",
        s,
    )
    if m:
        stat = {
            "生命上限": "maximum Life",
            "最大生命": "maximum Life",
            "魔力上限": "maximum Mana",
            "最大魔力": "maximum Mana",
            "魔力再生率": "Mana Regeneration Rate",
            "魔力回复率": "Mana Regeneration Rate",
            "能量护盾充能率": "Energy Shield Recharge Rate",
            "格挡几率": "Block chance",
        }[m[1]]
        return f"{m[2]}% increased {stat}"
    m = re.fullmatch(r"生命每秒再生(\d+(?:\.\d+)?)", s)
    if m:
        return f"{m[1]} Life Regeneration per second"
    m = re.fullmatch(r"每击败一名敌人获得(\d+)点(生命|魔力)", s)
    if m:
        return f"Gain {m[1]} {'Life' if m[2] == '生命' else 'Mana'} per enemy killed"
    m = re.fullmatch(r"攻击每击中一名敌人获得(\d+)点生命", s)
    if m:
        return f"Gain {m[1]} Life per Enemy Hit with Attacks"
    m = re.fullmatch(r"物理攻击伤害的(\d+(?:\.\d+)?)%转化为(生命|魔力)偷取", s)
    if m:
        return f"{m[1]}% of Physical Attack Damage Leeched as {'Life' if m[2] == '生命' else 'Mana'}"
    m = re.fullmatch(r"\+?(\d+)%的?护甲同样作用于(元素|火焰|冰霜|闪电|混沌)伤害", s)
    if m:
        elem = {"元素": "Elemental", "火焰": "Fire", "冰霜": "Cold", "闪电": "Lightning", "混沌": "Chaos"}[
            m[2]
        ]
        return f"+{m[1]}% of Armour also applies to {elem} Damage"
    m = re.fullmatch(r"获得等同于(\d+)%物理伤害的额外火焰伤害", s)
    if m:
        return f"Gain {m[1]}% of Physical Damage as Extra Fire Damage"
    m = re.fullmatch(r"每有一层奉献之焰，获得等同于伤害(\d+)%的额外火焰伤害", s)
    if m:
        return f"Gain {m[1]}% of Damage as Extra Fire Damage per Sacrificial Flame"
    m = re.fullmatch(r"每(\d+)%格挡几率获得相当于伤害(\d+)%的火焰伤害", s)
    if m:
        return f"Gain {m[2]}% of damage as Fire damage per {m[1]}% Chance to Block"
    m = re.fullmatch(r"将避免的火焰伤害的(\d+)%吸纳为生命", s)
    if m:
        return f"{m[1]}% of Fire Damage prevented Recouped as Life"
    return None


def item_effect(line):
    """Item-context effects never count as the wearer's unconditional flat stats."""
    s = re.sub(r"\s+", "", re.sub(r"^\[[^\]]+\]", "", line))
    if m := re.fullmatch(r"具有([1-3])个咒符位", s):
        return f"Has {m[1]} Charm Slots"
    if m := re.fullmatch(r"(?:该装备|此装备|此物品)精魂(提高|降低)(\d+)%", s):
        return f"{m[2]}% {'increased' if m[1] == '提高' else 'reduced'} Spirit"
    if s == "无法使用咒符":
        return "Charms cannot be Used"
    if s == "根据你的咒符获得荒林强化加成":
        return "Grants Wildwood Empowerment Bonuses based on your Charms"
    m = re.fullmatch(r"咒符栏\+(\d+)", s)
    if m:
        return f"+{m[1]} Charm Slots"
    m = re.fullmatch(r"奉献之焰达到上限时，每(\d+(?:\.\d+)?)秒获得(\d+)个狂怒球", s)
    if m:
        return f"Gain {m[2]} Frenzy Charge every {m[1]} seconds while at maximum Sacrificial Flame"
    m = re.fullmatch(r"在场范围内的敌人的火焰抗性([+-]\d+)%", s)
    if m:
        return f"Enemies in your Presence have {m[1]}% to Fire Resistance"
    m = re.fullmatch(r"在场的敌人获得等同于物理伤害(\d+)%的额外火焰伤害", s)
    if m:
        return f"Enemies in your Presence Gain {m[1]}% of their Physical Damage as Extra Fire Damage"
    m = re.fullmatch(r"(?:最大(火焰|冰霜|闪电|混沌)抗性|(火焰|冰霜|闪电|混沌)抗性上限)([+-]\d+)%", s)
    if m:
        return f"{m[3]}% to Maximum {EN[ELEMENT[m[1] or m[2]]]} Resistance"
    return None


def indirect(line):
    return bool(
        re.search(
            r"召唤(?:物|生物)(?:的|获得|有|攻击|施法)|敌人的|在场的敌人|友军|每(?:有)?\s*\d+\s*(?:点)?(?:力量|敏捷|智慧)|近期|满血时|低血时",
            line,
        )
    )


def _fallback(mod_texts: list[str]) -> list[str]:
    """将国服 Trade2 / WeGame 中文词缀（或英文 PoB 词缀）转为 PoB2 Headless 引擎可直接识别的英文 Custom Mod 行。"""
    out: list[str] = []
    _SK_EN = {
        "近战": "Melee",
        "法术": "Spell",
        "投射物": "Projectile",
        "召唤生物": "Minion",
        "召唤物": "Minion",
        "召唤": "Minion",
        "melee": "Melee",
        "spell": "Spell",
        "projectile": "Projectile",
        "minion": "Minion",
    }
    for raw in mod_texts or []:
        s = re.sub(r"^\[[^\]]+\]\s*", "", str(raw or "")).strip()
        if not s or not resistance.personal_line(s):
            continue
        if indirect(s):
            continue
        sl_low = s.lower()
        # 已是标准英文 PoB 词缀直接透传
        if re.match(r"^[+\-]?\d", s) and not re.search(r"[\u4e00-\u9fff]", s):
            out.append(s)
            continue
        if sl_low.startswith("adds ") and not re.search(r"[\u4e00-\u9fff]", s):
            out.append(s)
            continue

        # 2. +技能等级
        mp = re.search(
            r"所有(近战|法术|投射物|召唤生物|召唤物|召唤)?技能(?:的)?等级\s*\+?(\d+)|\+(\d+)\s*.*所有(近战|法术|投射物|召唤生物|召唤物|召唤)?技能等级",
            s,
        )
        if mp:
            sk = _SK_EN.get(mp.group(1) or mp.group(4) or "", "")
            lv = mp.group(2) or mp.group(3)
            out.append(f"+{lv} to Level of all {sk} Skills" if sk else f"+{lv} to Level of all Skills")
            continue

        # 3. 攻速 / 施速
        mas = re.search(r"攻击速度提高\s*(\d+(?:\.\d+)?)%", s)
        if mas:
            out.append(f"{mas.group(1)}% increased Attack Speed")
            continue
        mcs = re.search(r"施法速度提高\s*(\d+(?:\.\d+)?)%", s)
        if mcs:
            out.append(f"{mcs.group(1)}% increased Cast Speed")
            continue

        # 4. 百分比增伤
        mwed = re.search(r"攻击(?:技能)?的元素伤害提高\s*(\d+(?:\.\d+)?)%", s)
        if mwed:
            out.append(f"{mwed.group(1)}% increased Elemental Damage with Attack Skills")
            continue
        mel = re.search(
            r"(火焰|冰霜|闪电|元素|物理|混沌|近战|法术|攻击|召唤物)伤害提高\s*(\d+(?:\.\d+)?)%", s
        )
        if mel:
            kmap = {
                "火焰": "Fire",
                "冰霜": "Cold",
                "闪电": "Lightning",
                "元素": "Elemental",
                "物理": "Physical",
                "混沌": "Chaos",
                "近战": "Melee",
                "法术": "Spell",
                "攻击": "Attack",
                "召唤物": "Minion",
            }
            tk = kmap.get(mel.group(1), "")
            if tk == "Minion":
                out.append(f"Minions deal {mel.group(2)}% increased Damage")
            elif tk:
                out.append(f"{mel.group(2)}% increased {tk} Damage")
            continue

        # 5. 暴击 / 暴伤
        mcc = re.search(r"暴击率提高\s*(\d+(?:\.\d+)?)%", s)
        if mcc:
            out.append(f"{mcc.group(1)}% increased Critical Hit Chance")
            continue
        mcm = re.search(r"暴击伤害加成\s*\+?(\d+(?:\.\d+)?)%", s)
        if mcm:
            out.append(f"+{mcm.group(1)}% to Critical Damage Bonus")
            continue

        # 6. 生命 / 能量护盾 / 魔力 / 护甲转元素 / 抗性 / 移速 / 三维
        mms = re.search(r"移动速度提高\s*(\d+)%", s)
        if mms:
            out.append(f"{mms.group(1)}% increased Movement Speed")
            continue
    return out


from p2f_paths import POB2_DIR, trade_data
POOLS = {"生命": "Life", "魔力": "Mana", "能量护盾": "Energy Shield"}


def template(line):
    return re.sub(r"\s+", "", re.sub(r"[+-]?\d+(?:\.\d+)?", "#", line)).replace("+#", "#")


@lru_cache(maxsize=1)
def catalog():
    """Join only exact templates with the same trade id. No network on the solver path."""
    en = {}
    cn = {}
    try:
        lua = (POB2_DIR / "Data/TradeSiteStats.lua").read_text(encoding="utf8")
        en = dict(re.findall(r'\["id"\] = "([^"]+)",\s*\["text"\] = "([^"]+)"', lua))
    except OSError:
        return {}
    for path in trade_data("stats.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        for group in data.get("result", []):
            for entry in group.get("entries", []):
                sid = entry.get("id", "")
                if sid in en and ".stat_" in sid and not entry.get("option"):
                    cn.setdefault(template(entry["text"]), {})[sid] = en[sid]
        if cn:
            break
    return cn


DAMAGE = re.compile(
    r"Adds (\d+(?:\.\d+)?) to (\d+(?:\.\d+)?) (Fire|Cold|Lightning|Physical|Chaos) Damage(?: to (Attacks|Spells))?",
    re.IGNORECASE,
)


def damage_line(text, english):
    # Only bind two rolls where both templates describe the same ordered range.
    m = re.fullmatch(
        r"(攻击|法术)?附加\s*(\d+(?:\.\d+)?)\s*(?:到|-|—|~|至)\s*(\d+(?:\.\d+)?)\s*点?(?:基础)?(火焰|冰霜|闪电|物理|混沌)伤害",
        text,
    )
    if m:
        kind = {"火焰": "Fire", "冰霜": "Cold", "闪电": "Lightning", "物理": "Physical", "混沌": "Chaos"}[
            m[4]
        ]
        scope = "Spells" if m[1] == "法术" else "Attacks"
        if english.startswith("Adds # to #"):
            en = DAMAGE.fullmatch(english.replace("#", m[2], 1).replace("#", m[3], 1))
            if en and en[4]:
                scope = en[4].title()
        return f"Adds {m[2]} to {m[3]} {kind} Damage to {scope}"
    if DAMAGE.fullmatch(text):
        return text


@dataclass(frozen=True)
class Parsed:
    status: str
    stat_id: str = ""
    lines: tuple = ()
    stats: tuple = ()
    pool: str = ""
    amount: float = 0
    item: str = ""

    def value(self, key):
        return self.amount if self.pool == key else 0


@lru_cache(maxsize=16384)
def parse(raw, stat_id=""):
    text = re.sub(r"^\[[^\]]+\]\s*", "", str(raw or "")).strip()
    options = catalog().get(template(text), {})
    sid = stat_id if stat_id in options else ""
    if not sid and stat_id and ".stat_" in str(stat_id):
        # Rune, implicit and explicit affixes may share a numeric stat hash.
        sid = next((key for key in options if key.split(".")[-1] == str(stat_id).split(".")[-1]), "")
    if stat_id and ".stat_" in str(stat_id) and options and not sid:
        return Parsed("conflict", str(stat_id))
    if not sid and len(set(options.values())) == 1:
        sid = next(iter(options))
    english = options.get(sid, "")
    numbers = re.findall(r"[+-]?\d+(?:\.\d+)?", text)
    # A single scalar is safe to transfer. Do not guess ordering on multi-roll effects.
    canonical = english.replace("#", numbers[0]) if english.count("#") == len(numbers) == 1 else ""
    # Keep constants separate from rolled values when languages reorder the condition.
    if m := re.fullmatch(
        r"生命在你过去\s*10\s*秒内使用过生命药剂的情况下每秒再生\s*(\d+(?:\.\d+)?)%", text
    ):
        return Parsed(
            "item",
            sid,
            item=f"Regenerate {m[1]}% of maximum Life per Second if you've used a Life Flask in the past 10 seconds",
        )
    if m := re.fullmatch(r"你受到的中毒持续时间缩短\s*(\d+)%", text):
        return Parsed("mapped", sid, (f"{m[1]}% reduced Poison Duration on you",))
    if m := re.fullmatch(r"(力量|敏捷|智慧)提高\s*(\d+)%", text):
        return Parsed("mapped", sid, (f"{m[2]}% increased {EN[ATTR[m[1]]]}",))
    if item := item_effect(text):
        return Parsed("item", sid, item=item)
    if canonical and re.fullmatch(r"Damage Penetrates \d+(?:\.\d+)?% (?:Fire|Cold|Lightning|Elemental|Chaos) Resistance", canonical):
        return Parsed("item", sid, item=canonical)
    if canonical and re.search(r" to all Maximum Elemental Resistances$", canonical):
        return Parsed("item", sid, item=canonical)
    if (
        canonical
        and not re.search(r"\\n|[{}\[\]]", canonical)
        and re.search(
            r"\b(if|while|when|during|Minions|Companions|Enemies|Totems|Allies)\b", canonical, re.IGNORECASE
        )
    ):
        return Parsed("item", sid, item=canonical)
    if not resistance.personal_line(text) or indirect(text):
        return Parsed("conditional", sid)
    stats = flat(canonical) or flat(text)
    if stats:
        return Parsed("mapped", sid, tuple(stat_lines(stats)), tuple(stats.items()))
    pool = re.fullmatch(r"\+?(\d+) to maximum (Life|Mana|Energy Shield)", canonical or text, re.IGNORECASE)
    if pool:
        name, num = pool[2].title(), pool[1]
    else:
        m = re.fullmatch(
            r"\+?(\d+)点?(?:最大(生命|魔力|能量护盾)|(生命|魔力|能量护盾)上限)|(?:最大(生命|魔力|能量护盾)|(生命|魔力|能量护盾)上限)\+?(\d+)",
            re.sub(r"\s+", "", text),
        )
        if m:
            name, num = POOLS[m[2] or m[3] or m[4] or m[5]], m[1] or m[6]
        else:
            name = None
    if name:
        return Parsed("mapped", sid, (f"+{num} to maximum {name}",), pool=name, amount=float(num))
    # PoB otherwise partially parses "Non-Fire" as FireDamageAsFire.
    compact = re.sub(r"\s+", "", text)
    if m := re.fullmatch(r"受到的非火焰伤害的(\d+)%视为火焰伤害", compact):
        return Parsed(
            "mapped",
            sid,
            tuple(
                f"{m[1]}% of {source} Damage taken as Fire Damage"
                for source in ("Physical", "Cold", "Lightning", "Chaos")
            ),
        )
    if m := re.fullmatch(r"\+?(\d+)晕眩和异常状态阈值", compact):
        return Parsed("mapped", sid, tuple(f"+{m[1]} to {kind} Threshold" for kind in ("Stun", "Ailment")))
    if effect := special(text):
        return Parsed("mapped", sid, (effect,))
    if re.fullmatch(
        r"(?:护甲|闪避值?|能量护盾|护甲与闪避|护甲与能量护盾|闪避与能量护盾|护甲、闪避和能量护盾)提高\s*\d+%",
        text,
    ):
        return Parsed("local", sid)
    if m := re.fullmatch(r"(?:属性|能力值)需求降低(\d+)%", compact):
        return Parsed("item", sid, item=f"{m[1]}% reduced Attribute Requirements")
    if text == "没有物理伤害":
        return Parsed("weapon", sid)
    if re.fullmatch(
        r"(?:物品稀有度|照亮范围)提高\s*\d+%|具有\s*\d+\s*个咒符[栏位]|镶嵌宝石|获得\s*\d+\s*个额外技能栏位",
        text,
    ):
        return Parsed("utility", sid)
    if re.search(r"每有|每隔|期间|若|当你|时，|时获得|队友|召唤生物的|召唤物的|友方|每\s*\d+", text):
        return Parsed("conditional", sid)
    if damage := damage_line(text, english):
        return Parsed("mapped", sid, (damage,))
    if re.fullmatch(r"\+?\d+ to Level of all (?:(?:Melee|Spell|Minion|Projectile) )?Skills", canonical):
        return Parsed("mapped", sid, ("+" + canonical.lstrip("+"),))
    # Retain full restrictions in PoB. Do not give a spell-only or conditional bonus to all attacks.
    if canonical and not re.search(r"\\n|[{}\[\]]", canonical):
        if re.search(
            r"\b(if|while|when|during|Minions|Companions|Enemies|Totems|Allies)\b|for Spells|with Spells",
            canonical,
            re.IGNORECASE,
        ):
            return Parsed("item", sid, item=canonical)
        return Parsed("mapped", sid, (canonical,))
    if english and not numbers and "#" not in english and not re.search(r"\\n|[{}\[\]]", english):
        return Parsed("item", sid, item=english)
    if english == "# to # Physical Thorns damage" and (
        m := re.fullmatch(r"(\d+)\s*[-—至]\s*(\d+)\s*物理荆棘伤害", text)
    ):
        return Parsed("mapped", sid, (f"{m[1]} to {m[2]} Physical Thorns damage",))
    lines = tuple(_fallback([text]))
    return Parsed("fallback" if lines else "unknown", sid, lines)


def records(mods, ids=None):
    ids = ids or []
    return [
        parse(str(raw or ""), str(ids[i] or "") if i < len(ids) else "") for i, raw in enumerate(mods or [])
    ]


def item_records(o):
    import p2f_affix_pools as pools

    mods, ids = o.get("mods") or [], o.get("mod_ids") or []
    result = records(mods, ids)
    if pools.is_heart(o):
        rows = pools.heart_rows()
        for i, line in enumerate(mods):
            hit = pools.heart_match(line, rows, ids[i] if i < len(ids) else None)
            if hit:
                row, en = hit
                result[i] = Parsed("exact", row["id"], (en,))
    return result


def comparison_xml(xml):
    """Expand only explicit, untagged item lines in a disposable PoB comparison copy."""
    import xml.etree.ElementTree as ET

    if "non-fire damage is taken as fire damage" not in xml.lower():
        return xml
    root = ET.fromstring(xml)
    for item in root.findall("Items/Item"):
        text = item.text or ""
        match = re.search(r"(?m)^Implicits: (\d+)\r?\n", text)
        if not match:
            continue
        lines = text[match.end() :].splitlines(keepends=True)
        n = int(match[1])
        header = text[: match.end()] + "".join(lines[:n])
        explicit = "".join(lines[n:])

        def expand(m):
            return "\n".join(parse(f"受到的非火焰伤害的{m[1]}%视为火焰伤害").lines)

        item.text = header + re.sub(
            r"(?im)^(\d+)% of Non-Fire Damage is taken as Fire damage[ \t]*\r?$", expand, explicit
        )
    return ET.tostring(root, encoding="unicode")


def engine_stamp():
    try:
        return tuple(
            (POB2_DIR / name).stat().st_mtime_ns
            for name in ("Modules/ModParser.lua", "Data/ModCache.lua", "manifest.xml")
        )
    except OSError:
        return ()


PROBE_FILE = Path(__file__).resolve().parent / ".purchase_data" / "affix-probe.json"


@lru_cache(maxsize=1)
def probe_results(stamp, mtime):
    try:
        data = json.loads(PROBE_FILE.read_text(encoding="utf8"))
        if stamp and tuple(data.get("engine", [])) == stamp:
            return data["results"]
    except (OSError, ValueError, KeyError):
        pass
    return {}


@lru_cache(maxsize=1)
def mod_cache(stamp):
    try:
        cache = (POB2_DIR / "Data/ModCache.lua").read_text(encoding="utf8")
    except OSError:
        return {}
    states = {}
    for text, result in re.findall(r'^c\["([^"]+)"\]=\{(.+)$', cache, re.MULTILINE):
        key = template(text).lower()
        state = (
            "unsupported"
            if result.startswith("nil,")
            else "parsed"
            if result.rstrip().endswith(",nil}")
            else "partial"
        )
        states.setdefault(key, set()).add(state)
    return {k: next(iter(v)) for k, v in states.items() if len(v) == 1}


def engine_status(lines):
    stamp = engine_stamp()
    try:
        probe = probe_results(stamp, PROBE_FILE.stat().st_mtime_ns)
    except OSError:
        probe = {}
    cache = mod_cache(stamp)
    return [probe.get(x, cache.get(template(x).lower(), "unverified")) for x in lines]


def audit(o):
    issues = []
    for raw, r in zip(o.get("mods", []), item_records(o)):
        reason = {
            "unknown": "未识别",
            "fallback": "文本推断，未经词缀表验证",
            "conflict": "市集 ID 与词缀不符",
            "conditional": "条件或对象未建模",
        }.get(r.status)
        # A hybrid rune on a pure-evasion base can only affect its existing defence.
        if r.status == "local" and not any(
            word in raw
            and (
                (o.get("def_props") or {}).get(k)
                or any(str(x).startswith(word) for x in o.get("props") or [])
            )
            for word, k in (("护甲", "armour"), ("闪避", "evasion"), ("能量护盾", "es"))
        ):
            reason = "缺少物品防御面板"
        states = engine_status([x for x in (*r.lines, r.item) if x])
        if "unsupported" in states or "error" in states:
            reason = "本地 PoB 未识别"
        elif "partial" in states:
            reason = "本地 PoB 仅部分识别"
        elif "unverified" in states and not reason:
            reason = "本地 PoB 尚未验证"
        if reason:
            issues.append({"text": raw, "id": r.stat_id, "reason": reason})
    return issues
