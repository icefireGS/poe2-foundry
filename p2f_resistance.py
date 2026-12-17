"""Keep capped defences, uncapped totals and item bonuses separate."""

import re

ELEMENTS = ("Fire", "Cold", "Lightning", "Chaos")
KEYS = ("fire", "cold", "light", "chaos")
FIELDS = tuple(e + "Resist" + suffix for e in ELEMENTS for suffix in ("", "Total", "Max", "OverCap"))


def personal_line(line):
    if not re.search(r"抗性|resistance", line, re.I):
        return True
    return not re.search(
        r"敌人|敌方|目标|召唤|友军|队友|图腾|穿透|无视|暴露|曝露|抗性上限|最大.{0,6}抗性|每.{0,10}抗性|"
        r"enem(?:y|ies)|minions?|allies|totems?|penetrat|ignore|exposure|maximum|per .+resistance",
        line,
        re.I,
    )


def totals(stats):
    values = []
    for element in ELEMENTS:
        key = element + "Resist"
        total = stats.get(key + "Total")
        if total is None and stats.get(key) is not None and stats.get(key + "OverCap") is not None:
            total = float(stats[key]) + float(stats[key + "OverCap"])
        values.append(total)
    return values


def validate(raw):
    if not isinstance(raw, dict) or not raw.keys() <= set(KEYS):
        raise ValueError("请按火、冰、电、混沌填写未封顶总抗")
    values = {}
    for k, v in raw.items():
        value = str(v).strip().rstrip("%％")
        if not re.fullmatch(r"[+-]?[0-9]{1,4}", value):
            raise ValueError("总抗请填写游戏面板的整数百分比")
        values[k] = int(value)
    return values
