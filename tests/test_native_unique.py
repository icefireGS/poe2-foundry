from unittest import TestCase
from p2f_native_unique import native
from p2f_purchase_panel import add_option


class NativeUnique(TestCase):
    def test_wrong_weapon_base(self):
        b = dict(options={}, entry=dict(name="阿兹里的蔑视", rarity="Unique", base_type="叉尖战矛"))
        add_option({}, b, dict(listing_id="one", price_ex=1, live_item_name="阿兹里的蔑视",
                               live_base_type="烁金头冠"), {})
        self.assertFalse(b["options"])

    def test_mirror(self):
        item = dict(live_item_name="卡兰德之触", live_base_type="戒指", mods=["映射另一枚戒指"])
        self.assertEqual(native(item, "右戒")[0], "Kalandra's Touch")
        self.assertIsNone(native(item, "腰带"))
        self.assertIsNone(native(dict(item, mods=[]), "右戒"))

    def test_duplicate_legacies_and_unknown_mod(self):
        item = dict(live_item_name="法师之血", live_base_type="万用腰带",
                    mods=["具有 2 个咒符位", "20% 的药剂回复量立即生效", "钻石 继承", "钻石 继承",
                          "硫磺 继承", "蓝玉 继承", "你每拥有一个重复的法师遗产，所有法师遗产效果提高 29%"])
        lines = native(item, "腰带")[2]
        self.assertEqual(lines.count("Legacy of Diamond"), 2)
        self.assertIn("29%", lines[-1])
        item["mods"][3] = "未知 继承"
        self.assertIsNone(native(item, "腰带"))

    def test_hunter_rolls(self):
        item = dict(live_item_name="猎首", live_base_type="重革腰带",
                    mods=["具有 1 个咒符栏", "晕眩阈值提高 27%", "+46 生命上限", "+16 力量", "+14 敏捷",
                          "当你击败稀有怪物时，获得它的词缀，持续 60 秒"])
        self.assertIn("+46 to maximum Life", native(item, "腰带")[2])
