# P2F 插件版部署与使用指南

本项目从 [11wonder/poe2-foundry](https://github.com/11wonder/poe2-foundry) Fork 而来。本指南适用于 [icefireGS/poe2-foundry 的 custom 分支](https://github.com/icefireGS/poe2-foundry/tree/custom)。仓库默认分支是 `main`。需要交互采购、武器比价、BD 方案或专家扩展时，请下载 `custom` 并用 `start_full.bat` 启动。

## 下载与准备

准备 Windows x64 和 64 位 Python 3.12，安装时启用 pip 并将 Python 加入 PATH。在 PowerShell 中执行 `python --version` 和 `python -m pip --version` 检查安装。首次安装采购依赖需要联网。

- **直接下载**　获取 [custom 分支 ZIP](https://github.com/icefireGS/poe2-foundry/archive/refs/heads/custom.zip)，完整解压到可写目录，打开包含 `p2f_start.py` 的文件夹。
- **长期使用**　安装 Git 后，在准备存放项目的目录打开 PowerShell，执行以下命令，方便以后更新。

```powershell
git clone --branch custom --single-branch https://github.com/icefireGS/poe2-foundry.git
cd poe2-foundry
```

已有仓库可用 `git remote get-url origin` 和 `git status -sb` 核对来源与分支。若来源不同或有未保存的改动，建议另选空目录克隆，保留原目录。

## 首次启动

Windows x64 推荐安装 Python 3.12 和 pip，解压到可写目录后双击 `start_full.bat`。首次启动会按 `requirements-purchase.txt` 安装缺少的 PuLP 到项目内的 `.purchase_lib`。已安装匹配版本时无需重复下载。请保留命令行窗口，停止服务可按 Ctrl+C。

只使用标准库图鉴可运行 `python web_ui.py` 或双击 `start.bat`。此入口不加载采购插件。

命令行也可在项目根目录执行以下命令。使用插件时至少需要 Python 3.10。

```powershell
python p2f_start.py --install --check
python p2f_start.py
```

自检会启动临时本地服务并访问首页、BD 静态文件和采购接口，运行一次 CBC 求解，随后退出。自检不验证市集登录、模型调用或真实 PoB 计算。其他平台可以尝试相同 Python 入口，当前 PoB 桥接使用 Windows x64 DLL。

看到“通过 · Web、BD 静态资源、采购接口、CBC”即表示基础部署成功。新环境可能同时显示 PoB2 缺失、P2V 未接入和市集未配置。按下表选择要启用的功能。

启动后访问 [本机页面](http://127.0.0.1:8765)。端口被占用时以终端打印的地址为准。浏览器扩展固定连接 P2F 的 8765 端口，使用扩展时应先关闭占用该端口的旧实例。关闭网页后服务仍会运行，在启动窗口按 Ctrl+C 才会停止。

如果希望使用虚拟环境，在项目根目录改用以下命令。以后启动只需最后一行。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe p2f_start.py --install --check
.\.venv\Scripts\python.exe p2f_start.py
```

## 按需接入

| 想使用的功能 | 还要准备什么 | 如何验证 |
| --- | --- | --- |
| 离线图鉴、本地采购求解 | 无 | 运行自检 |
| 独立武器比价 | 国服市集配置 | 查询一种武器，检查挂单或接口提示 |
| AI 专家 | 模型服务和密钥 | 在聊天页发送一条测试问题 |
| 角色 DPS、EHP 实算 | PoB2 和可解析的角色资料 | 导入后检查主技能、武器组及实算状态 |
| 自用库存、流派画像等联动 | P2V 和相应数据 | 自检确认接入，再核对实际库存或画像 |


- AI 在网页设置中心选择模型和服务商，填写自己的 API Key。
- PoB 实算需要解压好的 [PoB2 Windows x64](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/releases) 运行目录，包含 `lua51.dll`、`HeadlessWrapper.lua`、`Data/Gems.lua`。默认寻找项目同级的 `pob2`。
- P2V 默认寻找同级的 `poe2-vault`。自用库存、国际服流派画像、市场材料行情和部分评分依赖它的代码或本地数据。没有 P2V 时可使用独立的采购求解器。缺少市场数据时汇率可能使用默认估计，按实时价格采购前应核对汇率。
- 旧鉴宝工具默认寻找同级的 `poe2-cn-appraiser`。它只作为部分配置和数据的备选来源。
- 浏览器扩展在扩展管理中选择加载已解压的 `p2f-browser-ext` 目录。

自定义路径使用进程环境变量。相对路径按 P2F 根目录解析。以下设置只作用于本次 PowerShell 会话，使用自己的可信安装目录。

```powershell
$env:POB2_DIR = "D:\Games\PoB2"
$env:P2V_ROOT = "D:\Tools\poe2-vault"
$env:APPRAISER_ROOT = "D:\Tools\poe2-cn-appraiser"
python p2f_start.py --check
python p2f_start.py
```

### 独立市集配置

可在项目下新建 `.purchase_data/trade.json`。此文件优先于 P2V 和旧鉴宝配置。没有此文件时，依次读取两个工具的 `config.json`。使用自己的赛季和有效登录信息，示例中留空的 Cookie 不能查询挂单。

```json
{"poe_cn":{"league":"填写游戏内的赛季名称","cookie":""}}
```

请勿分享 `.purchase_data`、`.env`、角色快照、日志或浏览器登录凭据。若仅需离线浏览，可不配置市集。

### 浏览器扩展

在 Chrome 打开 `chrome://extensions`，或在 Edge 打开 `edge://extensions`。启用开发者模式，点击「加载已解压的扩展程序」，选择项目里的 `p2f-browser-ext` 文件夹。确认 P2F 在 8765 端口运行，再打开扩展设置采购范围。

扩展同步市集 Cookie 需要本机 P2V 服务运行在 8766 端口。若已配置独立的 `.purchase_data/trade.json`，P2F 会优先读取它。同步后仍提示登录失效时，先核对该文件中的赛季与登录信息。只使用 P2F 时可直接维护这个文件。

## 从 WeGame 一键生成 BD 方案

先在设置中心配置模型。导入只需公开的国服角色分享链接或分享码。以下入口都把分享角色作为目标，保留本人的角色档案。

- **P2F 网页**　打开「BD 方案 → 导入 WeGame」，粘贴分享链接或分享码，点击「导入分析并生成方案」。默认新建对话并调用多专家。可填写预算，采购范围沿用 P2F 的设置。
- **对比报告**　在「对比报告 → 国服分享」填入链接，可直接点「导入并出方案」。选择「我的角色」作为基准时会勾选对比，需有已绑定的本人档案。
- **浏览器扩展**　打开 WeGame 分享页，扩展会自动识别链接。也可从其他页面在扩展中粘贴分享链接。按需选择采购范围、预算和方向，点击「导入 WeGame 目标并生成方案」。取消「自动发送分析」可先编辑要求。更新扩展后请在浏览器扩展管理页重新加载。

在「目标 BD」查看导入快照，在「专家方案」查看模型返回的结构化方案。启用「对比我的角色」会使用本人已保存的快照。需要更新本人档案时，在扩展中勾选「这是我的角色，更新本人档案」。请勿将别人的分享链接直接发到用于同步本人角色的聊天入口。

## 从角色导入到采购完成

1. **区分自己和目标角色**　在聊天中明确说明“这是我自己的国服角色”，附上自己的 WeGame 分享链接。其他人的链接放入右侧「BD 方案」的「对比报告」，选择国服分享或忍者网目标进行比较。先核对等级、主技能和武器组，缺少实算结果时请检查 PoB2 和导入内容。
2. **设置采购范围**　勾选允许更换的部位和武器组。勾选后仍可保留原装或留空。未选部位按现有装备参与计算。填写总预算、整套最低需求和优化方向。
3. **提交采购需求**　例如“预算 8D，只考虑项链和胸甲，满足已填的精魂、抗性、生命和技能等级要求，优先最低成本”。在采购卡片核对方案、符文和价格，打开挂单后在游戏内交易。
4. **逐件确认**　交易后手动标记已购买。挂单失效则点「没买到」重新计算。系统无法自动识别游戏内成交。若保留已购或原装后无解，先核对建议更换的物品与损失，再决定是否接受。
5. **完成构筑**　购齐后确认装备与珠宝，使用 PoB 优化天赋，在「BD 方案」核对最终方案与目标差异。比较 DPS 前确认双方技能和计算条件一致。

## 跨部位比价

采购范围中填写第一武器组换装后的整套最低值，技能填装备加成。最低成本优先压低满足条件的支出，性价比比较新增评分与新增花费。第一轮按部位搜索，第二轮根据已有可行组合和价格补搜缺口。全局门槛的扩展查询最多十组，22 秒后停止发起新的扩展查询，已开始的请求、限速等待和原有补查可能更久。价格结论限于已取得的候选。PoB 不可用时应留意估算标记和待确认提示。

## 武器比价

在聊天输入框上方点「武器比价」，选择武器类别、角色需求等级上限、DPS 口径，按需填写中文底材、最低 DPS 和预算。查询不需要导入角色，不改动当前订单。以 50 级匕首为例，若要超过 280.88 物理 DPS，将最低值填为 280.89。角色能否穿戴还取决于力量、敏捷和智慧。

独立查询使用市集挂单的当前面板，逐项计算物理、元素、混沌伤害均值与攻击速度的乘积。总 DPS 包含三类伤害。暴击、技能和未来品质不计入面板。使用本地汇率换算，不同货币比价受汇率时效影响。预算支持 E 或 D，工具参数 budget_e 和 budget_d 二选一。整套采购采用单件上限与剩余预算的较小值。先取跨币种最低价，若一页可取全则停止。否则以预算的 10%、40%、100% 划分档位，各档按指定 DPS 降序查询，拥挤时加查仅标 E 的挂单。每次最多五组，每组十件，按挂单 ID 去重。无预算时按面板和低价取样。只展示达标样本中单位价格 DPS 最高的一件。

单件查询工具为 `compare_market_weapons`。整套采购可在稀有主手的 `items[].weapon` 中传入以下参数，求解时同时考虑预算和穿戴约束。为避免漏掉能补足属性或抗性的武器，整套采购保留全部达标候选。存在可比 PoB 档案时，对第一武器组的入围方案最多比较四套，按所选方向核对同一技能的输出和生存。最低成本与性价比沿用各自的目标函数。

```json
{"category":"匕首","metric":"pdps","minimum":280.89,"level":50,"budget_d":8}
```

## 更新与排错

**定制版只从 [icefireGS/poe2-foundry 的 custom 分支](https://github.com/icefireGS/poe2-foundry/tree/custom) 自动更新。** 已安装旧版的用户需先按下方手动步骤更新一次，之后按安装方式处理。

- **Git 安装**　使用 `start_full.bat`、`python p2f_start.py` 或 `p2f_win_launcher.py` 启动新服务时，启动器先检查并尝试快进到远端 custom。更新成功后自动重新加载启动器。自检 `--check` 跳过更新。运行中的网页不会安装或重启服务。
- **保护本地修改**　若分支或仓库不匹配、有已跟踪文件改动、历史分叉或文件冲突，启动器跳过更新。网络不可用时可继续使用本地版本。不会自动暂存或强制重置本地修改。
- **关闭自动更新**　在 PowerShell 执行 `$env:P2F_AUTO_UPDATE = "0"` 后从同一窗口启动。执行 `Remove-Item Env:P2F_AUTO_UPDATE` 可恢复默认行为。
- **ZIP 安装**　缺少 Git 历史，请使用设置页的「下载定制版 ZIP」按下方步骤更新。
- **上游监控**　打开页面或在「设置中心 → 数据与版本更新」点击「检查版本」，可查看定制版提交、上游 main 提交和最新 Release。上游变更由维护者评估后合入，网页不接受安装请求。

### 手动更新

停止服务，先备份本地配置与角色数据。按实际存在的文件保留 `.purchase_data/`、`.env`、`my_cn_character.json`、角色快照和 `output/runtime_settings.json` 等私有数据。备份请放在仓库外。

Git 安装时先执行 `git status -sb`，确认位于 `custom` 且没有待处理的本地修改，再执行以下命令。使用虚拟环境时将 `python` 换成该环境的解释器。

```powershell
git pull --ff-only origin custom
python p2f_start.py --install --check
python p2f_start.py
```

ZIP 安装时将新版解压到新目录，迁移个人配置与数据，重新执行首次启动步骤。更新后强制刷新网页，并在扩展管理页重新加载扩展。更换目录后需从新路径加载扩展。

| 现象 | 排查步骤 |
| --- | --- |
| 没有采购或 BD 方案入口 | 核对 custom 分支、启动脚本、终端显示的网址，关闭旧实例后重新启动 |
| 依赖安装失败 | 用同一个 Python 检查 pip、网络和项目目录写权限，重试 `--install --check` |
| PoB2 无法实算 | 检查 Python 与 PoB2 均为 64 位，确认运行文件直接位于指定目录，在设置环境变量的窗口启动 |
| 查不到挂单 | 先检查登录、赛季、限速和接口错误，再放宽筛选条件。请求失败时无法判断市场有无货源 |

## 维护者如何检查上游更新

日常用户只需更新 Fork。维护者可在 `custom` 分支运行以下命令查看原仓库的新增提交。全新克隆时通常只有 `origin`，若尚无 `upstream`，先执行一次 `git remote add upstream https://github.com/11wonder/poe2-foundry.git`。

```powershell
git remote -v
git fetch upstream main
git log --oneline HEAD..upstream/main
git diff --stat HEAD...upstream/main
```

这些命令只获取和比较变更。需要同步时，单独合并并验证定制功能，随后推送到 Fork 的 `origin/custom`。保留原仓库署名与许可。
