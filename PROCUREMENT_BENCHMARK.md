# 采购可靠性基准

## 忍者网角色实测

通过已验证的常用 Chrome 窗口读取 [Conquerors of Wraeclast 榜单](https://poe.ninja/poe2/builds/conquerorsofwraeclast) 和各角色页面展示的完整 PoB 导入码。选取榜单三个热门升华，页面当时显示武器大师 22%、夏乌拉侍僧 13%、Infiltrator 10%。每种升华取一个角色，不能据此推断整个流派的通过率。

每套按下节同一口径强制替换全部可映射稀有装备，使用 334 E/D 快照，1D、5D、25D 各五种目标。首轮只查基础候选，补查保留首轮挂单，并按部位合法词缀池补充两条元素抗性各至少 30，以及一条元素抗性至少 25 搭配一条属性至少 23。此实验只在回放脚本中启用。

| 角色档案 | 部位 | 首轮有解 | 补查有解 | 补查 PoB 通过 | 主要问题 |
| --- | ---: | ---: | ---: | ---: | --- |
| [冰霜射击](https://poe.ninja/poe2/builds/conquerorsofwraeclast/character/heygyus-0416/ResurrectEndlessFlame) | 8 | 0/15 | 15/15 | 0/15 | 敏捷少 6 至 9 |
| [毒气箭](https://poe.ninja/poe2/builds/conquerorsofwraeclast/character/Indauwu-2096/Ninjanorbert) | 6 | 0/15 | 15/15 | 15/15 | 全部 DPS、EHP 同降 |
| [剔骨](https://poe.ninja/poe2/builds/conquerorsofwraeclast/character/1ott3ry-2965/erdo) | 10 | 0/15 | 15/15 | 0/15 | 智慧少 3 至 11，5D 均衡实算 DPS 为零 |

本地 PoB 在原档就显示属性缺口，冰霜射击差 5 力量、3 敏捷、5 智慧，毒气箭差 36 智慧，剔骨差 23 智慧。需要核对本地计算与角色快照口径，不能直接断言游戏中无法穿戴。冰霜射击 5D 均衡求解器估算敏捷 165，实算 157，需求 163。毒气箭 5D 均衡花费 1029.2E，DPS 下降 36.8%，EHP 下降 56.5%。三套均未证明值得整套换装。下一步优先追踪原档与换装后的属性差异，并在相同挂单上测试部分保留。

```powershell
$files = @("ice.xml", "gas.xml", "eviscerate.xml")
python procurement_full_benchmark.py output/ninja_bench/board @files --live
python procurement_full_benchmark.py output/ninja_bench/board @files
python procurement_full_benchmark.py output/ninja_bench/board @files --coverage --live
python procurement_full_benchmark.py output/ninja_bench/board @files --coverage
```

## 早期多流派全身回放

Chrome 直接访问 poe.ninja 的榜单、角色和 PoB 分享页时遇到人机验证。这一轮用浏览器执行插件的页面提取函数，从公开 pobb.in 页面取得完整 PoB 数据。下列样本用于覆盖不同武器与职业，不代表忍者网热门程度。

| 原始档案 | 稀有部位数 | 首轮通过 | 5D 均衡相对现穿 DPS / EHP |
| --- | ---: | ---: | --- |
| [电弧](https://pobb.in/nGug7atu4q4r) | 11 | 15/15 | −88.5% / −24.1% |
| [盾冲](https://pobb.in/qRnstm9XwKZI) | 10 | 15/15 | −92.2% / −79.5% |
| [火焰风暴](https://pobb.in/uHH823WAUQ61) | 10 | 15/15 | −83.1% / −60.9% |
| [闪电箭](https://pobb.in/w4Olvz-UyIdu) | 9 | 0/15 | 未找到解 |

按活动装备组替换可映射的全部稀有装备，固定其余物品、天赋和技能。国服快照按 334 E/D 换算，每件上限 5D，首轮每种查询取第一页，空页尝试基础查询。总预算 1D、5D、25D 分别测试最低价、均衡、输出、防御、性价比。复用相同挂单，重复方案只算一次 PoB。通过要求无超支、无重复挂单、无延期、同一主技能的正 DPS 和 EHP、三维满足需求、三元素抗性达到 75%。60 组是配置数，不能视作独立样本。

首轮 45 组通过，全部同时损失 DPS 和 EHP。电弧与盾冲原装备通过门槛，另将两者的实算结果交给最终保留判断，四种非最低价目标共 24 组均保留原装。这里只单测最终选择，未测试部分保留的所有排列。火焰风暴原档少 3 敏捷，不作为合规保留对照。

闪电箭原档力量少 2、智慧少 3，三抗缺口 72、98、98 个百分点。补力量、智慧后仍无解，再补高闪避防具，15 组中 10 组有解，4 组通过。1D 全部无解，5D 和 25D 的最低价及性价比选中同一套 687.6E 方案，DPS −8.8%、EHP +209.5%。其余 6 组实算火抗不足 12 至 28 个百分点，两组还缺冰抗。5D 均衡虽提高 6.3% DPS，火抗仅 47%。此处记录求解器首选，未将后续复核回退计作成功。补查是本次实验选项。

另有 5 套手套及左戒低高档对照，含一套既有忍者网档案。每套低档 8 次、高档 16 次查询，高档均覆盖本次低档挂单。只有剔骨与毒气箭有可比较的正 DPS。主技能不匹配或零输出不能用于收益结论。剔骨旧样本的局部需求降低修复后，实算智慧 71、需求 68。

回放需要本地 PoB2、国服配置、同赛季订单汇率与符文价格。原始 XML 和市场缓存不提交。新行情使用新目录。脚本不采购、不修改订单，不覆盖专家对话、全部武器组、涂油或界面交互。

```powershell
$files = @("nGug7atu4q4r.xml", "qRnstm9XwKZI.xml", "uHH823WAUQ61.xml", "w4Olvz-UyIdu.xml")
python procurement_full_benchmark.py output/ninja_bench/full @files --live
python procurement_full_benchmark.py output/ninja_bench/full @files
python procurement_full_benchmark.py output/ninja_bench/full w4Olvz-UyIdu.xml --refill --live
python procurement_full_benchmark.py output/ninja_bench/full w4Olvz-UyIdu.xml --refill
```

## 双部位测试怎样复跑

在定制仓库根目录运行，使用已配置的 PoB2、国服市集和同赛季订单汇率。准备两个或更多 PoB2 XML，每份文件名须唯一，目标需装备稀有手套、左戒。新一轮采样应换目录，避免误用旧行情。

```powershell
python procurement_benchmark.py output/ninja_bench/run01 build1.xml build2.xml --live --evaluate --swaps
python procurement_benchmark.py output/ninja_bench/run01 --evaluate --swaps
python -m unittest discover -s tests -t .
```

- 只有第一条命令读取市集。相同角色、词缀权重、过滤条件和汇率复用同一查询页，不同查询会有采集时间差。第二条从已保存结果重算。要复查路由生成，可再传原 XML，省略 `--live`，缺页即报错。
- `*.result` 保存该角色两档的路线和候选，`audit.report` 保存逐例诊断。价格字段 `actual`、`minimum`、`cost` 均以 0.1 E 为单位。目录含原始角色快照和市场数据，仅保存在本机。
- 测试不下单、不写采购进度。使用规则权重、原始 XML 和本地 PoB，跳过在线 AI 专家、浏览器插件、人工确认及最终天赋树。不能从通过数推断这些环节也已通过。

## 验收与下一轮扩展

| 层次 | 判定 |
|---|---|
| 输入可信度 | 核对级别、升华、武器组和输出技能。程序只自动核对返回技能是否属于选中组，仍需人工复核触发、召唤、持续伤害和轮转。异常数据保留在分母内。 |
| 搜索 | 对可识别的非副武器组稀有件检查生成路线是否满足前后缀、互斥、正权重及词缀池。实盘只查手套与左戒，单页按原接口最多 10 条。统计两档去重后的预算、等级合格候选。 |
| 求解 | 必买两件，其他部位固定折算为基础属性。力敏智各 180/110/75，三元素抗性各 75/55/35，三组分别测试 1E、1D、5D。另测已付款锁定第一件、第二件缺货重算。禁止镶嵌和加工。独立枚举候选笛卡尔积，核对最低价格、属性自给排除、等级、预算、锁定、排除、无解。参考实现共享物品解析结果，无法发现两边相同的解析错误。 |
| 收益 | 仅对主技能通过的样本，平衡方向从标准化场景取最多四套不同组合，再放回原 XML 实算，检查属性、三抗和 DPS/EHP。该反例测试用于判断初筛能否直接采纳，未执行完整订单二次优化。 |
| 扩展 | 再按同一时间窗采集双武器、项链涂油、特殊珠宝与全身联购，覆盖全部五种采购目标、免费打孔与腐化孔、保留现穿、插件请求与归档。复跑多时段，统计端到端耗时中位数及 P95、超时、真实可穿率和同预算净收益。对超预算、误放行、重复购买、锁定失效要求零例。 |

## 历史基线（修复前）2026-12-18 国服实盘与回放

被测版本 `35d2a57`。本地 P2V 的 12 月 16 日 [MetaBot](https://metabot.gg/en/path-of-exile-2/) 缓存报告 124,151 人。取其中五个热门升华的公开案例，热度按升华统计，不能代表具体技能的使用率。忍者网实时页面触发访问验证，武器大师使用本地忍者网导入后的计算 XML，其余使用公开作者的 pobb.in 导出。攻略同时列出 ninja 链接也不代表两份快照完全一致。

| 样本与来源 | 低档合格 | 高档合格 | 高档遗漏的低档挂单 | PoB 返回主技能 |
|---|---:|---:|---:|---|
| [武器大师，96 级](https://poe.ninja/poe2/builds/conquerorsofwraeclast/character/Zgni%C5%82yKorniszon-5187/WirMieczaP) | 70 | 133 | 0 | Eviscerate，通过 |
| [渗透者攻略，95 级](https://pobarchives.com/build/aX7XMCgM) · [XML 来源](https://pobb.in/Jm_JJwUFgj-y) | 52 | 84 | 0 | Gas Arrow，通过，XML 升华字段为 None |
| [夏乌拉侍僧，87 级](https://pobarchives.com/build/hNDmfVqP) · [XML 来源](https://pobb.in/5Y-Yh6pGXVv3) | 65 | 115 | 14 | Dagger Stab，未通过 |
| [刺客，62 级](https://pobarchives.com/build/UhEzeaDL) · [XML 来源](https://pobb.in/gqkWQIck47ve) | 59 | 92 | 10 | Thorns，未通过 |
| [狱炎师召唤，90 级](https://pobarchives.com/build/tXYfMz66) · [XML 来源](https://pobb.in/0Bueq3v6j3rU) | 66 | 96 | 20 | Raise Shield，未通过 |

- 42 个非副武器组稀有装备位生成低档 563 条、高档 977 条路线，均通过本地合法性检查。不同路线可包含相同词条。没有独立校验游戏数据库的完整性。
- 两档分别完成 48、122 次查价前有效组合试算。40、80 次逻辑查询共采集 88 页，1D 按缓存 334E 折算，搜索上限 5D。汇总合格数 312、520 是逐角色逐部位去重后相加。遗漏统计按全部候选 ID 求差。高档总数增加 66.7%，三个样本未覆盖低档全部挂单。
- 100 个用例中 51 个有解、49 个无解，求解结果与独立穷举完全一致。50 组对照中 42 组价格或无解状态相同、5 组高档更便宜、3 组仅高档有解。缺货重算按各档各自首选锁定，并非固定同一挂单。小预算只测试 5D 池内的预算约束，未重新按小预算抓取。
- 固定三维 180、抗性 75 时，两份主技能匹配的样本各档各取四套候选。16 次回填原角色均出现属性或元素抗性缺口。该压力测试刻意使用与实际角色不同的初筛基线，说明不能把初筛候选直接发布。不能据此判断生产订单会放行这些组合。

### 使用原角色面板的复核

另取原 XML 卸下手套和左戒后的未封顶抗性、三维与剩余装备技能需求，冻结其余部位及天赋，仍强制购买两件，预算 5D，使用平衡目标。该组不补符文、不调天赋、不允许保留现穿，目的在于隔离装备贡献。

- 武器大师卸装后力敏智为 149/61/47，需求 147/80/45，火冰电为 116/60/52。低档初筛 2 套、高档 4 套。原样回填后 5 套满足三维与三抗，6 套 DPS 均低于原装。高档首选 378E，DPS −10.12%，EHP −3.50%。允许保留时应将现穿加入竞争。
- 高档第二套 335E，黄玉戒指提供 24 智慧，最终 71。冷酷手套原始需求 80，国服挂单已显示 68，采购生成的 PoB 物品文本缺少“属性需求降低 15%”。在测试副本的 Grim Gloves 上只加入 `15% reduced Attribute Requirements`，PoB 的 ReqInt 从 80 降到 68。局部需求词缀应跟随物品进入 PoB，不能对市集已折减的 68 再减一次。此项仍是待修复的误拒风险。
- 毒气箭样本原档智慧 111，需求 147。卸装后敏捷另缺 30，火冰电为 46/67/7，两档均未找到满足固定约束的组合。不能把此结果解读成全市场缺货。

### 结论

已验证的是受控候选池内的最低成本求解。全链路尚未达到可以放行的证据标准。先解决主技能组核验和局部需求丢失，再让高档保留低档的探索路线或合并去重候选，最后复跑多时段全身对照。这里只报告测试结果，未修改生产采购逻辑。
