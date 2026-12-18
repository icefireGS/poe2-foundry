"""Strict live-listing adapters for native PoB unique item mechanics."""
import re

LEGACY = dict(zip("紫晶 玄武岩 灰岩 钻石 黄金 坚岩 青玉 水银 红玉 蓝玉 白银 黑锑 硫磺 黄玉".split(),
                  "Amethyst Basalt Bismuth Diamond Gold Granite Jade Quicksilver Ruby Sapphire Silver Stibnite Sulphur Topaz".split(),
                  strict=True))


def native(o, slot):
    """Return (name, base, mod lines) only for a complete, recognized roll."""
    name, base = o.get("live_item_name"), o.get("live_base_type")
    if name not in ("猎首", "卡兰德之触", "法师之血"):
        return None
    mods = o.get("mods") or []
    if name == "卡兰德之触":
        if slot in ("左戒", "右戒") and base == "戒指" and mods == ["映射另一枚戒指"]:
            return "Kalandra's Touch", "Ring", ["Reflects opposite Ring", "Mirrored"]
        return None
    if slot != "腰带" or not mods or not all(isinstance(m, str) for m in mods):
        return None
    charms = re.fullmatch(r"具有 ([1-3]) 个咒符[栏位]", mods[0])
    if not charms:
        return None
    lines = [f"Has {charms[1]} Charm Slot"]
    if name == "猎首" and base == "重革腰带" and len(mods) == 6:
        if mods[-1] != "当你击败稀有怪物时，获得它的词缀，持续 60 秒":
            return None
        for m, pattern, template in zip(mods[1:-1], (
            r"晕眩阈值提高 (\d+)%", r"\+(\d+) 生命上限", r"\+(\d+) 力量", r"\+(\d+) 敏捷"
        ), ("{}% increased Stun Threshold", "+{} to maximum Life", "+{} to Strength", "+{} to Dexterity"), strict=True):
            roll = re.fullmatch(pattern, m)
            if not roll:
                return None
            lines.append(template.format(roll[1]))
        lines.append("When you kill a Rare monster, you gain its Modifiers for 60 seconds")
        return "Headhunter", "Heavy Belt", lines
    if name == "法师之血" and base == "万用腰带" and len(mods) == 7:
        effect = re.fullmatch(r"你每拥有一个重复的法师遗产，所有法师遗产效果提高 (\d+)%", mods[-1])
        if not effect or mods[1] != "20% 的药剂回复量立即生效":
            return None
        lines.append("20% of Flask Recovery applied Instantly")
        for m in mods[2:6]:
            legacy = LEGACY.get(m.removesuffix(" 继承"))
            if not legacy or not m.endswith(" 继承"):
                return None
            lines.append("Legacy of " + legacy)
        lines.append(f"All Mage's Legacies have {effect[1]}% increased effect per duplicate Mage's Legacy you have")
        return "Mageblood", "Utility Belt", lines
    return None
