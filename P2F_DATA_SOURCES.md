# P2F 国服构筑数据源

2026-12-18 核查。流派分布用于选样，逐角色档案用于 PoB 和采购验收。两类记录分开保存。

## 国服热度查询

在 P2F 对话里要求「查国服天梯武器大师的剔骨人数」。专家可调用现有工具 `lookup_build_profiles`，参数为 `{"cn_ladder":true,"ascendancy":"武器大师","skill":"剔骨"}`。两项名称都可省略，使用中文全名精确匹配。只查升华会列出该升华所有已识别技能，都省略时每个升华最多展示三个技能。

[52BD 天梯热图](https://52bd.com/poe2/ladder)公开网页内的国服普通天梯统计与页面上的实算构筑列表分别更新。本次为瓦尔克拉斯征服者，1,000 名角色有 674 名能按上报伤害匹配到最高的可识别技能。武器大师 88 人，识别技能 63 人，其中剔骨 38 人。不能将 38 人都归为物理剑。未识别的玩家仍在升华总数中。引用时标明赛季和采集日期。

按需从固定页面读取，不上传角色资料。P2F 在 `.purchase_data/cn-ladder.json` 缓存汇总，12 小时后下次查询刷新。刷新失败时标记 refresh_failed，使用旧数据须说明日期。页面结构改变、区服不符或人数不一致时拒绝更新。榜单不参与采购硬约束、词缀打分或角色样本计数。

## 角色档案和验证

- [WeGame 天梯](https://www.wegame.com.cn/helper/poe2/#/rank)公开角色可按升华和等级区间查找。让专家调用 `find_wegame_builds`，例如 `{"ascendancy":"Amazon","skill_id":"ice_shot","min_level":65,"max_level":75}`。升华必填，技能可省略，等级默认 65–75。当前固定为瓦尔克拉斯征服者普通赛季。换季需重新核对赛季 ID 和名称。
- 单次最多读取 12 页并返回 5 条公开分享。只查公开榜单的有限区间，技能列表包含触发技能。需要在分享详情和 PoB 复核实际等级、主技能、武器组及持续技能开关。查询不会绑定到我的角色。
- [WebPoB](https://github.com/zhnpeng/WebPoB)说明持续技能开关可能缺失。[三份脱敏样本](https://github.com/zhnpeng/WebPoB/blob/main/fixtures/wegame/poe2-1_0-real-bundles.json)用模拟响应回放，91、87、95 级均解析出装备、技能及天赋，缺少 GetRoleKeyData。不能用空值代替 0，不能按真实独立账号验收。
- [52BD 构筑大厅](https://52bd.com/poe2/build-hall)用于查找分阶段攻略。榜单附带的站内攻略不能视作该玩家的实穿资料。忍者网仍保留跨服参考和历史低等级档案。

## 国服采购回放

2026-12-18 选取 11 对不同账号的角色，当前角色 69–73 级，参考角色 94–97 级。同组要求同升华、同独立主技能、参考 DPS 和 EHP 均更高。覆盖 Amazon、Witchhunter、Shaman、Chronomancer 和五种主技能。每对测试 0.5、1、5、10、25 D 下的均衡、输出、生存方向。所有组复用一次按 70 级查询的七类非武器挂单，共 431 条去重记录。这会限制高于 70 级角色能看到的候选。回放用于比较求解表现，无法评估实时查价召回率或成交率。

- 22 个角色按国服面板校准后的总精魂全部一致。此处面板也参与任务奖励选择，不能据此推断其他来源精魂已准确。6 个当前角色和 2 个参考角色仍有模拟保留超额。分享数据不足以确认开关，未自动关闭技能。
- 165 个场景有 48 个通过可穿戴、预算、DPS 和 EHP 校验，涉及 5 对角色，其中 6 个场景仍有机制警告。117 个未解场景中 84 个来自模拟剩余精魂为负的当前角色。0.5–1 D 共 66 个场景，仅 12 个有升级。未解不等于市场无货。
- 国服样本单独审核，不计入忍者网验收。只在本地保存样本及报告。准备时输入两个公开分享和 PoB 英文技能名，账号经哈希后用于去重。用同一份脱敏挂单归档 `pool.json` 和对应的汇率文件 `verified/review/board.json` 回放。以下命令中的路径均为本地示例。

```powershell
python procurement_cn_benchmark.py .purchase_data/cn --prepare a "Ice Shot" $lowShare $highShare
python procurement_pair_benchmark.py .purchase_data/cn/verified/review .purchase_data/cn/verified/alo.xml .purchase_data/cn/verified/ahi.xml --supplemental --joint --replacement --archive .purchase_data/cn/pool.json
python procurement_cn_benchmark.py .purchase_data/cn .purchase_data/cn/results.csv
```

## P2V 后续备忘（本轮不实施）

研究按升华和技能热度选择卖货做装的候选品类。再用国服同类挂单验证词缀组合与制作成本，分别展示样本量、覆盖率和日期。天梯人数不能代替成交量或利润，攻略造价不能作为成交价。候选来源包括 [52BD 物价](https://52bd.com/poe2/economy) 和 [国服通货监控](https://poecurrency.top/)，接入前需验证游戏版本、区服、币种和数据时效。
