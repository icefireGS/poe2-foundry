# P2F 下游定制版 · 开发交接文档

> 更新：2026-12-16 ｜ 仓库：`icefireGS/poe2-foundry`（分支 `custom`，已合并上游 `11wonder/poe2-foundry` v0.2.1）｜ 最近修复提交：`bbb2051`
> 上游自带的 `HANDOFF.md` 是官方版交接，本文件只描述**下游定制部分**，两者互不覆盖。

---

## 1. 项目全貌

两个本地 Agent 工作台，纯 Python 3.12 标准库，无第三方依赖：

| 项目 | 端口 | 路径 | 仓库 |
|---|---|---|---|
| **P2F · PoE2 Foundry**（构筑分析 / 采购 / 天赋树） | `8765` | `C:\Users\11969\.gemini\antigravity\scratch\poe2-foundry` | `icefireGS/poe2-foundry`（fork，分支 `custom`） |
| **P2V · PoE2 Vault 瓦尔克拉斯鉴宝阁**（行情 / 做装 / 利润账本） | `8766` | `C:\Users\11969\.gemini\antigravity\scratch\poe2-vault` | `icefireGS/poe2-vault`（公开，分支 `main`） |

- 目标服务器：国服 `瓦尔克拉斯征服者`（PoE2 1.0），账号 `冰焰GS#3093`，角色 `IcefireJDZ`（万兵之主，Lv.62）。
- P2F 与 P2V 共用：`poe2-vault\market_intelligence.json`（行情/材料价）、`config.json`（国服 Cookie，**不入库**）。

### 1.1 硬性约束（改代码前必读）
1. **不改上游文件**：`web_ui.html` / `multi_agent.py` / `agent_demo.py` / `web_ui.py` 等保持与上游一致，所有增强放在 `p2f_*.py` 与 `p2f-browser-ext/`，通过 `p2f_run_with_plugins.py` 零侵入挂载（monkey-patch）。这样才能无冲突合并上游。
2. **零密钥入库**：以下文件已在 `.gitignore`，禁止提交：`config.json`、`.env`、`my_cn_character.json/.md`、`last_shopping_list.md`、`last_chat_audit.json`、`chat_audit_log.jsonl`、`last_build_weight_profile.json`、`output/runtime_settings.json`。
3. **网络**：国服域名（`poe.game.qq.com`、`poecurrency.top`、`127.0.0.1`）一律 `ProxyHandler({})` 直连；GitHub 走 `http://127.0.0.1:7890`。
4. Python：`C:\Users\11969\AppData\Local\Programs\Python\Python312\python.exe`，运行前设 `PYTHONUTF8=1`。

### 1.2 启动方式（重要踩坑）
- **不要**用 Antigravity 后台任务或 `Start-Process` 起服务：Antigravity 退出 / 命令结束就会被回收。
- 正确做法：通过桌面快捷方式 `explorer.exe "C:\Users\11969\Desktop\PoE2 Foundry.lnk"`（P2V 同理 `PoE2 Vault 鉴宝阁.lnk`），进程完全独立常驻。
- 重启 P2F：先按端口 `8765` 找到 PID `Stop-Process`，再触发快捷方式；改代码后**必须重启**才生效，浏览器 `Ctrl+F5`。

---

## 2. 代码地图（下游新增模块）

| 文件 | 行数 | 职责 |
|---|---|---|
| `p2f_run_with_plugins.py` | — | 入口，挂载全部插件（采购专家 / 权重专家 / 导入器 / 路由） |
| `p2f_procurement_expert.py` | ~3.5k | **核心**：国服实盘查价 → T 阶评分 → 候选池 → PoB2 批量实算 → 全局 MCKP DP → 符文规划 → 报告 + 三阶段流水线 |
| `p2f_shopping_list.py` | ~1.9k | PoB 装备提取、Trade2 查询构造、词缀 ID 映射、穿戴约束求解（等级/三维/抗性/符文/天赋）、汇率 |
| `p2f_weight_architect.py` | ~0.9k | 第 6 专家「BD 权重拆解」：45 维权重蓝图（LLM + 规则兜底），按 PoB 指纹缓存 |
| `p2f_pob_calc.py` | ~1.0k | 本地 PoB2 无头引擎（lua51.dll + HeadlessWrapper），单次 What-If 与**单 VM 批量 What-If**、PoB2 增量更新 |
| `p2f_build_importer.py` | ~3.4k | poe.ninja / PoB 码 / 扩展导入、AI 天赋树规划（`plan_passive_tree_for_budget`）、天赋树同步 API 与前端注入脚本 |
| `p2f_wegame_importer.py` | — | 国服 WeGame 角色分享接口解析（装备/技能/天赋/`skill_overrides`） |
| `p2f_win_launcher.py` | — | 桌面快捷方式启动器 |
| `p2f-browser-ext/` | — | 浏览器扩展 v1.2.0（可选预算栏，一键触发 3 阶段流水线） |

P2V 侧：`currency_rates.py`（国服 `poecurrency.top` 汇率与 518+ 材料价，30 分钟 TTL，P2F 共用）、`craft_engine.py`、`season_analyzer.py`、`profit_ledger.py`、`trade_engine.py`、`scoring_engine.py` 等，详见其 `DESIGN.md`。

---

## 3. 核心流程

### 3.1 多专家三阶段流水线
```
阶段1（并发）机制 + 技能 + 装备 + 天赋树  →  阶段2 ⚖️权重拆解专家（读阶段1报告，重构并落盘权重蓝图）
                                          →  阶段3 🛒采购专家（读最新蓝图，国服实盘 + DP）  →  主控汇总
```
- 路由：**只在用户提示文本里**匹配「预算/采购/换哪件/清单」等关键词才唤醒采购专家（会先剥离扩展自动追加的页脚，否则会误触发）。追问技能/天赋/调权重只派对应单个专家，不重跑全流程。

### 3.2 采购专家 `run_optimize_budget_purchase`
1. **提取目标装备**：`sl._extract_items_from_latest_build()`。覆盖 10 个主套部位 + 最多 5 个珠宝槽（含武器宝石孔）+ 武器组 2/3（`is_weapon_swap=True`，优先级 `P2副武器组`，不计入主套抗性/三维账）。随机词缀暗金珠宝（泉井之心等）降为 `P2后期精修`。
2. **构造 Trade2 查询**：`sl._build_trade2_query`。词缀 ID 来自国服 `data/stats` 映射；稀有装按预算档限词缀数（开荒/中配 3 条，珠宝 2 条）；`+技能等级` 不按过渡期比例缩水；角色 ≤65 级时数值门槛 ×0.55。
3. **每部位构建多价位候选池**（`0 号候选 = 现穿 0E`）：
   - 基础查询 → 0 挂单自动放宽 → 超过预算 65% 自动逐级减词缀（降级过渡）；
   - **按部位的多词缀组合补采**：国服原生 `count ≥ 2/3`（戒指/项链/手套/武器/箭袋/法器/防具/鞋/腰带各有词缀池）；
   - **👑 顶配极品**：预算 ≥3D 且主力输出位候选最高价 <25% 预算时，用价格区间 `[25%, 90%预算]` 探针；
   - **同款暗金升级**：已拥有的暗金也去拉高 Roll/多孔/腐化升级档；
   - 评分用**真实 T 阶 + 区间 Roll 百分位**（`_tier_roll_multiplier`：T1 1.38× … T7+ 0.14×），防御词缀温和收敛。
4. **PoB2 单 VM 批量实算**（≤50 候选，约 5–7 秒）得到每件的 `ΔDPS% / ΔEHP%`，中文词缀经 `_cn_mods_to_pob_lines` 转英文自定义词缀注入。
5. **全局 MCKP DP**（`_solve_mckp_dp`，最多 400 个预算桶）：
   - 目标：`Σ [1.15·ln(1+ΔDPS) + 0.85·ln(1+ΔEHP)]`（等价于最大化乘性总收益），叠加满抗缺口、移速/咒符位功能、穿戴门槛惩罚；
   - 单件价格 = 挂单价 + 缺孔工匠石费；预留符文/开孔预算（≤15%）；
   - DP 后做**三抗均衡局部置换**，减少单维抗性溢出；
   - 无 PoB 实算的候选（如随机暗金珠宝）压到同量纲的低分，防止抢预算；`<Lv20` 技能宝石权重压到极低。
6. **符文/灵核规划**（`p2f_shopping_list` + `_plan_bonus_socketables`）：数值取自 PoB2 `Data/ModRunes.lua`（普通三抗符文 +14%、完美 +22%、塔卡提灵核 +13% 混抗；武器孔奇塔夸雷特灵核 +40% 攻击元素伤；防具空孔佳华尼灵核 +5% 生命 / 身躯符文 +60 生命等），价格取 P2V 实时盘口。
7. **PoB2 全局重算**：入选装备 + 符文/灵核合并注入，输出换装前后的综合 DPS / TotalEHP / Life。
8. **报告**：表格含 `🎯 精准直达`（卖家账号 + 精确标价过滤，实测命中 1 条）+ `同类` 兜底链接；独立「保留现穿/暂缓」汇总；腐化/已插镶嵌物标注；PoB2 总览；穿戴达标核算。
   - **长链接防吞/防改坏（2026-12-15）**：`?q=` 长 URL 经模型二次复制时会被多写一个 `}`，导致 JSON 失效。`_attach_shopping_table_if_stripped` 现会用 `last_shopping_list.md` 里工具生成的权威链接原地修复回答，缺链时补挂「市集直达链接」段；`/api/ext_shopping_links` + 前端桥接还会在页面刷新时修复 localStorage 中最新一条历史购物清单消息。
   - **实盘名称与跨槽位去重（2026-12-15）**：`_score_live_listing` 记录实际挂单的 `listing_id` / `live_display_name`；普通、组合、顶配、高T、过渡等所有实盘候选都改用**实际底材 + 稀有名**（如 `珠玉戒指「颅祭 灵指」`），不再套用目标配装里的理想名称（如 `棱镜戒指…`）；报告表后附注说明。`_solve_mckp_dp` 末尾按 `listing_id` 去重，保留先出现槽位，冲突槽位改选同预算内未占用最高收益候选或保留现穿（修复左右戒重复买同一 `slunt#4683` 挂单）。抗性摘要改为逐项显示（如 `电抗+40%`），不再用易误解的 `40%总抗`。采购专家/主控/单 Agent prompt 同步加入「实盘名称以实际挂单为准、与目标不符须说明」规则。
   - **最大生命/魔力/护盾解析（2026-12-15）**：最大池词缀必须带「最大生命/生命上限/最大魔力/魔力上限/最大能量护盾/能量护盾上限」语义，禁止把「攻击每击中一名敌人获得 4 点生命」「每击败一名敌人获得 16 点生命/17 点魔力」等回复/击杀词缀算进最大生命/魔力；`_score_live_listing` 单独识别并显示 `击中回N命` / `击杀回N命`，`_score_worn_item`、`_parse_offense_mods`、`_cn_mods_to_pob_lines` 同步收紧，避免 PoB2 把击中回血注入成 `+4 to maximum Life`。
   - **符文羁绊（Bonded）过滤（2026-12-15）**：符文在护甲上的羁绊（如高级冰川符文提供 `+20 生命上限 / +20 魔力上限`）仅在萨满升华**「圣贤智慧」Wisdom of the Maji**（天赋节点 `42253`）等显式效果下生效；WeGame/PoB 原始数据会带出未激活羁绊词缀。现 `p2f_wegame_importer`、`p2f_build_importer`、`p2f_shopping_list._load_my_character_full`、采购实盘 `_extract_mod_texts_and_rolls` 均按 `42253` 判断，未激活时剔除并记录 `ignored_bonded_mods`；档案/报告会注明「已忽略未生效符文羁绊」。PoB2 本体经实测不计算 Bonded 行（同 XML 加/去 Bonded 后 Life/EHP 完全一致），无需改 XML。
9. **已购自动抵扣与按现状重算（2026-12-15）**：
   - 入口参数：`budget_mode='total'`（默认）把 `budget` 当原总预算，自动对照当前穿戴与上一份清单/`last_purchase_state.json` 识别已购件并按上次清单价累计抵扣；`budget_mode='remaining'` 把 `budget` 当本次可用余额、不再重复扣减；`reset_purchases=true` 清空历史已购记录。
   - 已购件（当前仍穿戴）会在 MCKP 前锁定为「现穿 0 成本」，不再进购买表，并在报告头部显示 `总预算 / 已购抵扣 / 本次可用预算`，另附「🧾 已购装备自动抵扣」段；保留区标示 `✅ 已购买并穿戴`。
   - 状态文件 `last_purchase_state.json`（已 gitignore）：`tracked_items` = 当前待购项（下一轮按穿戴匹配），`purchased_items` = 累计已购（含标价/成交参考/穿戴状态）。首次无状态文件时会从 `last_shopping_list.md` 的买入行回填待购项，兼容旧版。
   - 修复 `_resolve_slot_info('右戒')` 之前被映射为左戒导致保留/现穿摘要取错装备；`p2f_shopping_list.SLOT_MAP` 已拆分左右戒。
   - WeGame 分享接口偶发只返回一枚戒指但面板属性仍按双戒计算；`p2f_wegame_importer._merge_missing_rings_from_cache` 会在角色名与核心面板完全一致时用旧档案补回缺失戒指（本次右戒 `魔暴 螺旋` 即由 23:04 快照补回并锁定）。
   - 权重规则引擎 `p2f_weight_architect` 的召唤判定改为只看构筑名/目标装备/技能组，避免前序报告里的「召唤物伤 0×」把欧罗火近战误判成召唤流；本 BD 已重建为 `fire_melee`。
10. **全量重算 + 主备选合并表（2026-12-16）**：默认 `refresh_mode='full'`，**每次算购物单/重算都重新全量查询市集**，重算只更新预算与已购状态（自动抵扣/锁定；`fast` 仅保留为显式可选，不是默认流程）。**报告已把主选与同部位 2–3 件备选合并为一张表**：`推荐` 列标 `✅ 主选 #n (P0/P1/P2)`、`备选`、`备选·保留现穿`、`🛡️ 保留现穿`、`✅ 已购买并穿戴`；同部位按综合评分降序，表格按主选购买顺序分组，原独立「同部位推荐」「保留现穿」段已移除，避免重复。工具 schema、采购专家、主控汇总、单 Agent prompt 均要求完整保留合并表、主选标记和全部链接。
   - **PoB Δ 基线修复（主武器虚高 +101.5%）**：`_score_worn_item` 返回的 keep 候选之前缺少 `mods`，PoB 批量评估读不到现穿基准，候选词缀被叠加到目标 PoB 同槽装备上（同款高 Roll 主手被当成多一整把武器）。现 keep 携带现穿词缀，PoB 批量场景包含 keep 并计算候选相对现穿的净 Δ；实测同款高 Roll 欧罗从 +101.5% 变为 **+5.5% DPS**，只作为备选，主手保留现穿，不再进主选。
   - **已购识别加固**：`_match_plan_item_to_gear` 现要求**部位匹配**（左/右戒、珠宝、主手、武器组、护甲等）+ **词缀签名重叠 ≥90%**，同款不同 Roll 不再被误认；`last_purchase_state.json` 只跟踪本轮**主选+同部位备选**（带 `mods`/`listing_id`，共 29 件），不再累积旧清单；修复了主手高 Roll 被误判已购、珠宝「翡翠」误配右戒「魔暴 螺旋」、腰带重复抵扣等问题。当前实际抵扣：右戒 174E + 腰带 8E = **182E**，可用 1068E。
   - **预算安全**：符文/开孔预留从 `min(15%, 初始缺口估算)` 提高到 `max(15%, 初始缺口估算)` 且不超过 20%，修复换装后抗性缺口扩大导致装备花完预算、符文费超预算的问题。当前 7D 全量报告（00:14）：总预算 1250E，已购 182E，可用 1068E，实花 1041E，余 26E；主选 8 件、保留 8 部位。
11. **天赋树主树预算修正（2026-12-16 00:22，修复「按 AI 方案点树少 3 点」）**：此前 `eff_budget` 直接取当前树「能匹配到本地图的非升华节点数」=82；但当前树里 **3 个双手武器伤害小点（29997/30636/57292）是武器组被动**，被误算成主树点。实际 Lv.62 常规主树点 = 等级 61 + 战役任务 24 − 万兵之主「多重大师」6 点转换 = **79**（武器组 26 点/组另算；另有 16 个未匹配 ID 也是武器组被动）。现新增 `_estimate_general_main_budget`：按等级/任务/多重大师转换计算常规主树上限并与当前匹配数取小；prompt 明确「武器组被动不计入主树预算」，tool schema 与默认预算同步。已重算 79 点方案：`budget=79`、`spent_main=78`、余 1 点、升华 8/8，`node_ids=90`（78 主树 + 12 升华/免费专精），覆盖 `last_ai_tree_plan.json`；旧 82 点方案（94 节点）已备份为测试临时文件并清理。当前购物单的天赋联动说明同步改为「90 节点：主树 78/79、升华 8/8；武器组被动另计」。
12. **珠宝孔目标过滤（2026-12-16 00:27，修复「哪来 4 个珠宝孔」）**：`_extract_items_from_latest_build` 之前直接取目标满级 PoB 的 4 个珠宝槽（天赋孔 2491/19598/24912 + 武器 `Weapon 1 Jewel Socket 1`）。但当前角色和 AI 79 点方案都只点了 **19598 / 24912** 两个天赋珠宝孔，加上暗金武器 `欧罗的贡品` 的 **Bejewelled（[基底]镶嵌宝石）1 个武器珠宝孔**，实际可用是 **3 个**；目标树的 2491 未点，属于「以后点了才需要买」的孔位。现按 `当前角色树 ∪ last_ai_tree_plan` 的珠宝节点 + 目标武器 Bejewelled 过滤目标珠宝槽；报告珠宝组从 4 个变 3 个（武器宝石孔 / 19598 / 24912），并在报告头部注明珠宝孔范围。重算报告（00:27）：总预算 1250E，已购 182E，可用 1068E，实花 993E，余 74E；主选 9 件、保留 6 部位。
13. **主树预算补满 + 防止 AI 误报点数（2026-12-16 00:38）**：`run_plan_passive_tree_for_budget` 在目标大点/珠宝槽填完后若仍有余点，新增 6b 阶段用目标树普通小点顺路补满（测试 budget=79/spent_main=79/余0），并补充 prompt：**必须引用工具返回的 `budget_points / spent_main_points / remaining_main_points`，不得用当前树/武器组点数二次加减**。当前落盘 79 点方案原为 `budget 79 / spent_main 76`（余3）；已补 3 个目标小点 `攻击速度 / 最大盛怒 / 击中时获得盛怒`，现为 **主树 79/79、升华 8/8、91 节点、余0、30 个属性点**；购物单的天赋说明同步为 91 点。AI 文本里若出现 **74**，不是工具结果（工具当时是 79/76，74 属于 AI 总结误算/旧中间方案）；后续以工具落盘与 `/api/ext_tree_sync` 为准。
14. **天赋树稳定性与「非理论最优」说明（2026-12-16 00:45）**：`plan_passive_tree_for_budget` 是**目标满级树优先级 + 路径 + 预算补满**的规划器，**不是 PoB 树 DPS/EHP 穷举求解器**（PoB 实算目前用于装备/技能换装，不用于树节点搜索）；同一角色每次 AI 给的 `priority_targets` 不同、目标 BD 变化，树就会不同（本轮出现过 82/94、79/78、79/76 等版本）。现 prompt 新增：**用户未明确说「重算/更新天赋树/洗点/换树」或等级/预算变化时，直接沿用现有 `last_ai_tree_plan`，不再每次消息重画**；明确重建时要求沿用现有核心大点，不随意换 `priority_targets`。规划器补 6c「全图就近小点」兜底，确保预算用满；当前落盘为 79/79、91 节点、升华 8/8。如需真正按 PoB DPS/EHP 最优选树，需另接树节点候选的 PoB 搜索（尚未实现，已在回复中向用户说明）。
15. **天赋树同输入不确定 Bug 修复（2026-12-16 00:55）**：用户反馈「目标 BD/状态没变但树每次不同」属实。复现：用完全相同输入连续跑 `run_plan_passive_tree_for_budget` 两次，一次补 `59915`、一次补 `6529`（都是 91 节点、budget 79），hash 不同；根因是 `target_pob_ids` / `alloc_set` 等 **set 无序迭代**，同分候选按集合顺序取首个，而字符串 hash 随进程变化。已修：`_resolve_node` 同分按 `nid` 稳定；`_shortest_path` 起点遍历 `sorted(alloc_set)`；主树 6/6b/6c 候选按 `(路径长度, cid/nid)` 比较；升华候选按 `(类型, nid)` 排序。修复后两个独立进程同输入输出同一 91 节点方案（hash `4557f619d251e4d6`、budget 79/spent 79）。另：树规划仍非 PoB DPS/EHP 穷举，AI `priority_targets` 变化仍会让大点不同；默认沿用规则已生效。
16. **网页点数少（77）修复（2026-12-16 01:00）**：`/api/passive_graph` 前端图过滤掉 435 个「专精」节点（5157 vs 5592）；AI 方案里若含 `52462 Armour Mastery(护甲专精)`，`syncImportedPassiveTree` 会跳过它，网页 HUD 少计 1 点；若页面还是旧的 78 点方案再跳过专精，就会显示 77。已修：规划器 `_shortest_path` 跳过 `专精` 节点、6b/6c 只补 `小天赋`，不再把专精放进主树；当前方案把 `52462` 换成普通小点 `38501 Attack Speed`，仍为 91 节点/主树 79/升华 12 节点，`/api/passive_graph` 校验 `missing=[]`、前端主树 79、升华 12。另确认服务已于 00:44:53 重启（`/api/ext_tree_sync` 当时已返回 79/79/91）；旧页面需强刷或点「✨ AI现阶段方案」重新拉取。
17. **网页重连自动同步 AI 树（2026-12-16 01:05）**：网页刷新/服务重启后，前端会从本地 `localStorage` 恢复旧树（78 点），不会自动拉新 AI 方案；这是用户看到「重启后还是 78」的原因。已修：`/api/ext_inbox` 首次请求时把 `last_ai_tree_plan.json` 重新 hydrate 到 `_EXT_TREE_PLAN_LATEST`（seq 用时间戳，保证覆盖旧 lastPlanSeq）；前端 `pollInbox` 收到 tree_plan 时，若本地主树点数 `< AI 方案 spent_main` 就自动 `syncImportedPassiveTree`（本地手动多点的不强行覆盖）。重启后打开/刷新页面应自动变 79/123；仍可在树工具栏点「✨ AI现阶段方案」强制同步。
18. **Blade Catcher(17029) 断连导致网页 78 修复（2026-12-16 01:10）**：把专精 `52462 Armour Mastery` 从方案移除后，`17029 Blade Catcher` 的邻居只剩 `45992 Armour`（本地图还有 52462 但前端不绘制）；前端 `treePruneOrphans` 只保留「从起点仅经已点节点可达」的分支，于是把 17029 剪掉，网页计数 78。此前用全图 BFS 检查可达性（允许经过未点的 45992）掩盖了该问题。已修当前方案：去掉补点 `52556/55746`，补 `45992/41657` 两个 Armour 小点把 17029 接回，仍为 91 节点/主树 79/升华 12；按前端图以「仅在已点节点内可达」校验 79/79 全部连通，91 节点全部存在。后续 `_shortest_path` 跳过专精，新方案路径不再依赖专精；连通性检查必须用「仅已点节点」BFS。
19. **购物链接同部位串行修复（2026-12-16 01:15）**：改成「每部位主选 + 2~3 备选」合并表后，链接修复仍按 `slot_key` 取最后一行：`by_key[slot_key] = row`（后端 `_repair_shopping_links_text` 与前端 `repairShoppingMarkdownRows` 都是），导致主选/备选链接被覆盖成同部位最后一行（头盔主选→备选、项链/鞋/胸/左戒/手套/右戒等 9 行错位）；用户点过去不是描述的那件。现改为：主选按 `#n`；备选按 `部位 + 装备名核心 + 价格` 精确匹配，匹配不上不改；`_parse_shopping_links` 增加 `item_core/price_key`，并同步前端 JS。实测用当前报告修复旧回答：19 行中 18 行对齐，唯一未对齐是左右戒都命中同一条「黄玉戒指兽语」挂单（同 URL，属于跨槽备选重复，不是串行）。旧错误链接需刷新页面，前端 `repairStoredShoppingLinks` 会用新逻辑修复最新助手消息；新回答由后端直接修复。
20. **实时角色快照工具（2026-12-17 12:35）**：新增 `p2f_live_snapshot.py`（及 `.bat` 启动器），直接向 WeGame 公开分享接口现场抓取当前国服角色：装备/技能/天赋/珠宝/面板/DPS。不是 P2V 扫仓缓存，也不是 P2F 缓存；每次运行都是实时拉取，WeGame 详细接口偶发 `WG_COMM_ERR_SEND`，工具对每个接口单独重试、整轮可重试。默认从 `my_cn_character.json` 读取 share_url，也可 `--share-url` / `P2F_SHARE_URL`；支持 `--watch N` 轮询、`--json`、`--always-save`、`--save-as-mine`（同步更新 P2F 缓存）、`--keep-share`（默认快照脱敏 share_url/share_code）。快照落盘 `character_snapshots/latest.json`、`latest.md` 和带时间戳历史 `character_*.json`（目录已 gitignore）；第二次起输出等级/面板/装备/技能/天赋/珠宝/DPS 差异。实测 2026-12-17 12:35：Lv.70、18 件装备、11 组技能、122 天赋点、游戏内 DPS 14671/9709/4257，已保存首份快照。仓库物品仍不在 WeGame 分享接口中，本工具不包含仓库。

### 3.3 穿戴约束与抗性（`_solve_build_constraints`）
- 能力需求：叠加瓦尔神器 −30%、多重大师 −20%、巨人之血 ×3（仅军用武器），逐件独立校验且**扣除该件自带三维**。
- **咒符位**：`PERMANENT_CHARM_SLOTS = 1`（PoE2 1.0 主线任务永久 +1）。腰带本体咒符位由 `_parse_charm_slots` 解析，角色实际总位 = 腰带本体 + 1；`_evaluate_charm_survival` 用总位做降级/护符数校验，购物清单、候选摘要和现穿摘要显示 `腰带N咒符位(总N+1)`（2026-12-15 修复把 `1+1=2` 误报成只有 1 位的问题）。
- **AI 天赋树联动**：`_compute_ai_tree_attr_adjustment` 对比 `last_ai_tree_plan.json` 与当前已点天赋，计入洗点后固定三维变化与 `[+5 任意能力]` 自由池。
- **终局抗性**：`_infer_remaining_endgame_res_penalty` 用「WeGame 面板抗性 − 主套装备抗性 − 天赋树抗性」反推面板基准，再与 1.0 终局基准（−60% 终局惩罚 + 15% 剧情永久抗性 = −45%）求差，得到还需预扣的全元素抗。

### 3.4 天赋树
- `plan_passive_tree_for_budget`：按预算限点规划；升华点若 LLM 少传目标会**自动补满到 `asc_budget`（8/8）**；免费子选项（Artefacts / Weapon Mastery / Warband）不计点。
- `attr_choices`：每个 `+5` 能力小点标注力量/敏捷/智慧。来源优先级：PoB2 XML `AttributeOverride` > 国服 `skill_overrides` > 按目标 BD 比例补齐（`_fill_attr_choices_for_plan`）。`get_saved_tree_sync_payload` 为 `ai_plan` / `target` / `mine` 三套树统一补齐，实测 `缺失 0`。
- 前端注入脚本用 `applyAttrChoicesOverlay` / `applyAscChoicesOverlay` 改写节点名与词条；`applyClassSwitchableOverridesForCurrentTree` 的 40ms 职业覆盖重置回调末尾必须重新叠加这两类覆盖，否则 `+5 力量/敏捷/智慧` 会被还原成 `Attribute(能力)` / `任何能力值+5`（2026-12-15 修复）。以后新增其他非职业节点覆盖时，也要在该回调末尾重放。

---

## 4. 已知问题 / 风险（请优先核实）

1. **⚠️ 终局抗性反推假设未经游戏内核实**：目前假设 WeGame 面板返回的是「不含章节惩罚的裸值」（本角色反推基准为 +15%，因此预扣 −60%）。若接口实际返回的是游戏内已扣惩罚后的真实值，则会**多扣**。建议用游戏内角色面板对照一次再信任该数值；必要时改回按「当前章节」手动传参。
2. **全 13 部位一次跑约 3 分钟**，瓶颈是国服 Trade2 限速（已做响应头主动退避 + 遵守 `Retry-After` 至 45 秒、3 次重试）。单部位重搜很快，可通过传入单件 `items` 实现。
3. **技能宝石权重规则目前基本不生效**：`_extract_items_from_latest_build` 并不会把技能宝石作为采购条目输出，`<Lv20` 降权只对手动传入 `rarity=gem` 的条目有效；宝石开孔费仅作为报告末尾的估算段，不进 DP。
4. **未分配天赋点拿不到**：WeGame `GetTalentTree` 只返回已点节点（`hashes/specialisations/skill_overrides/jewel_data/quest_stats`），无剩余点字段。目前预算按已点主树节点数；建议加「手填未分配点数」入口。
5. **符文规划是近似**：默认假设防具共 6 孔可用于补抗/生命；实际孔数以所买装备为准，未逐件核对。
6. **同款暗金升级档、副武器组**：已接入 DP，但副武器组只做候选比价，未做「切换后抗性/需求」的独立校验。
7. **PoB2 实算依赖词缀转英文**：`_cn_mods_to_pob_lines` 只覆盖常见词缀（点伤、技能等级、攻速、增伤、暴击、生命/护盾/魔力、护甲转元素、抗性、移速、三维），未覆盖的词缀不会进 PoB 实算，会退回启发式分。
8. **无自动化测试**：下游模块目前全靠实盘脚本人工验证；上游 `tests/` 只覆盖官方部分。
9. 天赋树 `unmatched_nodes = 16`（部分 1.0 新节点在本地图鉴缺失）。
10. 仓库里 `git` 会提示 LF→CRLF 警告，无功能影响。
11. **LLM 汇总表格文字仍可能被改写**：`🎯 精准直达` / `同类` URL 已由服务端用原始清单强制校正（历史消息也会在刷新时修复），但表格里的价格/描述文字仍以模型复述为准；最终核对以 `last_shopping_list.md` 为准。
12. **已购识别只覆盖“当前穿戴”**：买了但放背包/仓库、或未同步到 WeGame 的装备不会被自动识别；已购抵扣按上一份清单标价估算，实际成交价不同或买了清单外装备时需手工修正（`reset_purchases=true` 可重新开始，或告知我调整状态）。WeGame 偶发漏戒指时依赖旧档案补回，若你确实摘掉了某枚戒指且面板未变，也可能被误补；以游戏内实际穿戴为准。
13. **快速重算（仅显式 `refresh_mode='fast'` 选项，非默认流程）**：默认已改回全量查询；快速模式仅逐条验证上轮已选挂单是否仍在售并剔除已售件，但**不重新搜索替代件**，也不重跑 PoB/抗性/穿戴核算；`sold_items`/`unverified_items` 会列在表里。保留 `last_full_plan.md` 作为完整参考。

---

## 5. 常用运维命令

```powershell
# 环境
$env:PYTHONUTF8 = "1"
$py = "$env:LocalAppData\Programs\Python\Python312\python.exe"

# 采购链路冒烟（单部位 + 2D）
& $py -c "import p2f_shopping_list as sl, p2f_procurement_expert as pe; b,i=sl._extract_items_from_latest_build(); pe.run_optimize_budget_purchase(db=None,budget='2D',build_name=b,items=[x for x in i if x['slot'] in ('手套','左戒')],use_latest_build=False)"
# 结果写入 last_shopping_list.md

# PoB2 版本检查 / 增量更新
& $py p2f_pob_calc.py --check-update
& $py p2f_pob_calc.py --update

# 合并上游
git fetch upstream; git merge upstream/main   # 约束：不改上游文件即可无冲突
# 合并后若 output/runtime_settings.json 被上游删除，需从备份恢复（已 gitignore）

# 推送（走代理）
$env:HTTP_PROXY="http://127.0.0.1:7890"; $env:HTTPS_PROXY="http://127.0.0.1:7890"; git push origin custom
```

---

## 6. 建议的下一步（按价值排序）

0. **【已记待办·用户 2026-12-16 指定】天赋树按 PoB 实算优化**：当前 `plan_passive_tree_for_budget` 仍是目标优先级/路径/预算补满启发式，不是 PoB 树 DPS/EHP 穷举；用户要求后续再优化。详细范围、实现思路、验收与风险见 **`TODO_POB_TREE_OPT.md`**。当前方案先不动（主树 79/79、91 节点、升华 8/8）。砸碎/残忍替换同样待用户确认。
1. 游戏内核对「终局抗性」基准（风险 1），确认后固化为配置项或增加「手动指定当前章节/已扣惩罚」开关。
2. 在 P2F 提问处支持「我还有 N 点未分配天赋」并并入天赋预算。
3. 把技能宝石（Lv20+）真正作为采购条目输出并走 Trade2/汇率估价。
4. 为 `_cn_mods_to_pob_lines`、`_tier_roll_multiplier`、`_solve_mckp_dp`、`_infer_remaining_endgame_res_penalty` 补单元测试（固定输入快照）。
5. 采购提速：按部位并行排队但共享令牌桶限速，或缓存同一次会话内相同 payload 的结果。
6. 副武器组切换校验；符文孔数按实际所买装备核对。
