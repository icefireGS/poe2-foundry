> 本仓库是 [11wonder/poe2-foundry](https://github.com/11wonder/poe2-foundry) 的 Fork。定制功能在 [icefireGS/poe2-foundry 的 custom 分支](https://github.com/icefireGS/poe2-foundry/tree/custom) 维护。
>
> **插件版** 请先阅读 [P2F 部署与使用指南](PORTABLE.md)，下载本仓库的 `custom` 分支。Windows 使用 `start_full.bat` 加载交互采购、BD 和专家扩展。基础版启动方式见下文。

<p align="center">
  <img src="assets/poe2-foundry-readme-banner.jpg" alt="PoE2 Foundry (P2F) Banner" width="100%" />
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.9%2B-C29B61?style=flat-square&logo=python&logoColor=ECEEF2&labelColor=16181C" alt="Python 3.9+" height="22" />&nbsp;
  <img src="https://img.shields.io/badge/Dependencies-Zero%20Third--Party-5AB3AC?style=flat-square&labelColor=16181C" alt="Zero Dependencies" height="22" />&nbsp;
  <img src="https://img.shields.io/badge/Architecture-Domain%20Agent%20Harness-C29B61?style=flat-square&labelColor=16181C" alt="Domain Agent Harness" height="22" />&nbsp;
  <img src="https://img.shields.io/badge/Data-poe2db.tw%20CN-8B92A0?style=flat-square&labelColor=16181C" alt="poe2db.tw CN" height="22" />&nbsp;
  <img src="https://img.shields.io/badge/License-MIT-78B886?style=flat-square&labelColor=16181C" alt="MIT License" height="22" />
</p>

<p align="center">
  <strong>P2F（PoE2 Foundry）</strong> 是一个面向《流放之路 2》的 <strong>本地优先（Local-First）领域 Agent Harness 与全量离线图鉴工作台</strong>。<br/>
  基础版由 Python 标准库驱动，插件版采购使用 PuLP；将全量装备词缀、暗金、技能等级表、天赋树图算法与多专家 AI 协作融为一体。
</p>

---

## 界面预览

<table>
  <tr>
    <td width="50%" align="center">
      <img src="assets/screenshots/demo-multi-expert-unique.jpg" alt="多专家深度构筑与技能暗金联动" width="100%" /><br/>
      <sub><b>多专家并发构筑 + 图鉴实时联动</b>：4 位领域专家并发查库汇总，回复自动提取暗金/技能标签并锚定右侧详情卡</sub>
    </td>
    <td width="50%" align="center">
      <img src="assets/screenshots/demo-passive-planner.jpg" alt="交互式天赋规划器" width="100%" /><br/>
      <sub><b>交互式天赋规划器</b>：4,600+ 节点点击加点/退点，123 天赋点 + 8 升华点，右侧实时汇总已激活的属性与词条，支持涂油标记</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="assets/screenshots/demo-skill-detail.png" alt="技能 1-40 级数值与推荐辅助" width="100%" /><br/>
      <sub><b>全量技能库 & 1–40 级数值表</b>：覆盖 1,119 颗技能/辅助宝石，内置推荐辅助（T1–T5）与 Supported By 反向关联</sub>
    </td>
    <td width="50%" align="center">
      <img src="assets/screenshots/demo-settings-center.png" alt="Harness 参数设置中心" width="100%" /><br/>
      <sub><b>Harness 参数设置中心</b>：18 项返回上限、最大步数、上下文窗口、温度与首步强制查库均可在 UI 内实时热调</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="assets/screenshots/settings-custom-provider.jpg" alt="自定义服务商与任意模型配置" width="100%" /><br/>
      <sub><b>自定义服务商 & 任意模型</b>：一键接入第三方中转站 / Ollama / Kimi 等 OpenAI 兼容接口，支持测试连接自动拉取模型列表，API Key 按服务商独立隔离</sub>
    </td>
    <td width="50%" align="center">
      <img src="assets/screenshots/settings-update-shortcut.png" alt="在线自动更新与桌面快捷启动" width="100%" /><br/>
      <sub><b>在线热更新 & 桌面快捷方式</b>：自动检测新版并保留个人配置；一键在 macOS / Windows / Linux 桌面生成带 P2F 图标的启动快捷方式</sub>
    </td>
  </tr>
</table>

---

## 核心特性

- **为什么不做普通 RAG，而是做 Agent Harness？**
  - PoE2 构筑涉及严格的**全库召回**（不能漏掉《献祭之心》《盾墙》等关键机制件）、**精确数值排序**（40 级技能倍率排行）、**图论最短路**（BFS 天赋算点）与**权重概率计算**。
  - P2F 将全量结构化 JSONL 驻留内存，把模型不擅长的检索、排序、算点与概率全部接管为**确定性 Python 工具**，并通过 `require_tool_first`（首步强制查库）从根源压制幻觉。
- **双模式 AI 协作引擎（模型无关）**
  - **经典单 Agent**：单轮快速精确查库、机制答疑、算点与词缀权重计算。
  - **多专家深度构筑**：4 位专家（`机制专家` / `技能与连线专家` / `装备与做装专家` / `天赋树专家`）并发查库，最后由主控汇总为完整 BD 方案；支持配置任意 OpenAI 兼容接口（DeepSeek / 通义千问 / 硅基流动 / OpenAI / 中转站 / 本地 Ollama 等），支持「＋ 自定义服务商」与**手动输入任意模型名**，也可选填独立 Fast Model 加速子专家查库。
- **内置自动检测更新 & 弹窗通告 & 一键原地热更新（无需 Git，下载压缩包也能持续升级）**
  - 每次打开网页后台自动对比 GitHub 最新 Release；发现新版时**自动弹出更新通告窗**展示版本对比与完整更新日志，提供 **「立即更新」** 与 **「稍后更新」**（左下角同步保留 `发现新版 vX.Y.Z · 一键更新` 入口）。
  - 点击 **「立即更新」** 或 **「一键更新并重启」** 后，纯 Python 自动下载最新整合包（直连失败自动切换国内加速镜像兜底），安全覆盖代码与最新赛季离线图鉴后自动热重启并刷新网页。
  - **严格保护个人数据**：对话历史与 API Key 保存在浏览器本地，同时默认绝不覆盖用户的 `.env`、`output/runtime_settings.json`、`output/uniques/unique_tags.json` 与 `output/custom_logic.md`（官方新版逻辑另存为 `custom_logic.latest.md` 供对照）。
- **一键生成桌面快捷启动图标（无需每次找脚本或敲命令）**
  - 在 **设置中心 → 数据与在线更新** 点击 **「在桌面创建启动图标」**（或运行 `python3 shortcut.py`），自动识别 macOS / Windows / Linux 在桌面生成带 P2F 图标的快捷启动入口；之后直接双击桌面图标即可启动并打开工作台（若服务已在运行则直接拉起浏览器）。
- **三栏联动工作台（Obsidian Foundry 暗黑铸铁视觉）**
  - **左栏**：多会话持久化管理（支持自定义重命名、切换与删除）+ Harness 三标签页设置中心（含 18 项返回上限/步数/上下文窗口热调与在线更新面板）。
  - **中栏**：AI 对话、实时耗时计时器、可折叠工具调用轨迹、一键中断请求、简洁/详细模式切换。
  - **右栏**：9 大图鉴模块采用 **4 格可滑动精简导航槽**（暗金 / 词缀 / 底材 / 工艺 / 技能 / 天赋树 / 升华 / 涂油 / 逻辑）；AI 回复中提及的**暗金、技能、底材与天赋路线**自动高亮为可点击超链接并一键联动跳转。
  - **技能页全量铺开 + 关键词标签筛选（参考 poe2db 技能页）**：1,119 颗技能/宝石一次全量渲染（按帧分批追加，不再截前 80 个）；顶部提供标签云，标签取自宝石自身词条（`效果区域 / 持续时间 / 火焰 / 投射物 / 召唤生物 …`，并清洗掉 `类别:` 前缀与 `等级:` 噪声），多选为 **AND** 语义（同时命中才算数），标签旁显示全库出现次数，常按次数降序先露 40 个、其余可展开；与关键词、宝石大类、颜色属性三组筛选叠加生效，支持一键「重置筛选」，切标签/输关键词即时出结果。
  - **天赋规划器（参考 poe2db 的 passive-skill-tree）**：点击节点自动 BFS 补路径加点、再点退点并连带移除后续节点；天赋点 123 / 升华点 8 分开计数；节点用 poe2db 图集（本地 `skills.webp` + `frame.webp`）按 Art 路径裁切绘制，连线按轨道画弧；右侧常驻「已激活加成」面板，把已加点（含涂油）的属性与词条按同类合并实时汇总；支持职业与升华切换、搜索过滤、悬浮词条、构筑 JSON 导入导出与 `#build=` 分享链接、涂油专属节点标记；AI 算出的路线可「一键加点」。
- **可热更新的领域逻辑与参数**
  - 在「逻辑」标签页直接编辑 `output/custom_logic.md`（机制优先级、避坑规则），保存后下一轮对话立即注入 System Prompt。
  - 在「设置中心」直接调节 18 项运行时参数（持久化至 `output/runtime_settings.json`），无需重启服务。其中「模型与 API」页新增 **上下文窗口（context_window）/ 单次最大输出（max_output_tokens）/ 请求超时（request_timeout_sec）**（截图：`assets/screenshots/settings-model-context.png`）：窗口决定每轮带多少历史与工具结果，超了就从最早的对话开始裁（并在 System Prompt 里注明已省略），而不是把超长请求硬塞给服务商换一个 400。

---

## 系统架构

```mermaid
flowchart LR
    U[三栏工作台 Web UI] --> M{协作模式}
    M -->|经典单 Agent| S[单 Agent 工具循环]
    M -->|多专家深度构筑| E[4 专家并发查库]
    E --> SYN[主控汇总器]

    S --> T[确定性 Python 工具层]
    E --> T

    subgraph T[确定性工具与护栏]
      direction TB
      T1[search_mechanism 全库机制联查]
      T2[search_uniques / mods / bases / vaal / crafting]
      T3[rank_skills_by_level 1-40级排行]
      T4[shortest_passive_path BFS 最短路]
      T5[calc_mod_probability 权重概率]
    end

    T --> DB[(本地全量离线库 JSONL/JSON)]
    S --> LINK[自动提取暗金/技能/底材/天赋锚点]
    SYN --> LINK
    LINK --> U
```

---

## 内置离线知识库总览

所有数据均抓取自 `poe2db.tw/cn/` 并结构化存储于 `output/` 目录：

| 数据模块 | 记录规模 | 核心内容 |
| :--- | :--- | :--- |
| **装备词缀库** | `23,402` 条（81 个全量分类） | 前缀/后缀/腐化/渎灵/鲜血印记/增幅器、物等、权重、标签、覆盖全装备/珠宝/遗物/石板/引路石 |
| **全量装备底材库** | `1,827` 件（35 部位 / `649` 图标） | 基础物理 DPS、护甲/闪避/护盾/符文结界/精魂/暴击/攻速/格挡排序与固有词缀 |
| **瓦尔宝珠腐化附魔** | `337` 条（31 个装备与珠宝部位） | 同部位普通/魔法/稀有/暗金通用瓦尔腐化池，底材页一键折叠速查 |
| **常规工艺物品库** | `55` 件（含 `55` 枚本地图标） | 提升稀有度通货、强化/移除词缀通货、亵渎骨头与 `27` 种核心做装预兆 |
| **暗金装备库** | `509` 件（含 `509` 张高清图） | 游戏内完整悬浮卡、Cultivated 变异词缀池、苍白王谕 97 条亲和词缀池、自定义标签系统 |
| **技能与辅助库** | `1,171` 颗（含 `1,171` 枚图标） | 主动/辅助/精魂/装备自带技能、`1–40` 级数值表、推荐辅助、Supported By、312 个古灵异品质 |
| **天赋星图** | `5,422` 可见节点 / `6,604` 条边 | 真实 `(x, y)` 坐标与分组轨道、6 职业组 / 26 个升华起点、23 个涂油专属节点、本地图标与边框图集、加点规划器与 BFS 算点（数据源：poe2db 1.0，中文由编年史正体中文版对照译制（繁转简，6 条错译人工订正）） |
| **升华职业库** | `27` 个升华 / `480` 个节点 | 升华立绘、按起点 BFS 深度排列的完整前置依赖链 |
| **液化情感与涂油** | `27` 种情感 / `957` 条配方 | 完整 3 瓶组合配方，标注 `18` 个涂油专属核心天赋 |
| **官方机制词典** | `770` 条机制词条 | 装备/技能卡片内悬停即查官方机制定义（含亲和词缀） |

---

## 快速启动

### Windows 插件版

```powershell
git clone --branch custom --single-branch https://github.com/icefireGS/poe2-foundry.git
cd poe2-foundry
python p2f_start.py --install --check
python p2f_start.py
```

推荐 Python 3.12 x64。市集登录、PoB2、P2V、浏览器扩展和更新步骤见[部署与使用指南](PORTABLE.md)。

### 上游基础版

> 📖 第一次使用？先看 **[图文教程 TUTORIAL.md](TUTORIAL.md)**（也可直接打开自包含网页版 `TUTORIAL.html`）：安装、接入模型、九大图鉴、天赋算点全流程，均配界面截图。

### 1. 基础版环境要求
- **Python 3.9+**（零第三方依赖，不需要 `pip install` 任何包）

### 2. 上游基础版启动
```bash
git clone https://github.com/11wonder/poe2-foundry.git
cd poe2-foundry

# 方式 A（推荐）：直接双击启动脚本，自动弹出浏览器访问 http://127.0.0.1:8765
#   - macOS：双击 start.command
#   - Windows：双击 start.bat

# 方式 B：命令行启动（加 --no-browser 可禁止自动弹窗）
python3 web_ui.py

# 方式 C：在桌面生成 P2F 启动图标（也可在网页「设置中心 → 数据与在线更新」一键生成）
python3 shortcut.py
```

> 默认端口 `8765`；若被别的程序占用，会自动顺延到下一个空闲端口（最多尝试 20 个），并在终端打印实际访问地址。也可显式指定：`PORT=9000 python3 web_ui.py`。

> 可选：复制 `.env.example` 为 `.env` 填入 API Key；也可以启动后直接在页面左下角 **设置中心** 配置 `Base URL`、`Model` 与 `API Key`（仅保存于本地浏览器）。
>
> **自定义模型 & 多服务商隔离**：主模型和 Fast Model 均支持**直接手动输入任意模型名**（或点击「拉取接口可用模型」自动获取）。DeepSeek / 通义千问 / 硅基流动 / OpenAI 各自独立保存自己的 Key，切换服务商会自动切换对应的 Key；如需接入第三方中转站、Kimi、Ollama 等其他服务，点 **＋ 自定义服务商** 填写名称、Base URL、默认模型与 Key 并测试连接即可。

> **提示**：如果你使用带深度思考的推理模型（如 `deepseek-v4-pro` / `deepseek-reasoner`），P2F 已默认解除小 `max_tokens` 截断限制，并通过提示词控制简洁/详细输出，避免推理链占满额度导致空回复。

---

## 运行测试

插件版测试需要安装 `requirements-purchase.txt`。依赖 P2V 或 PoB 真实文件的集成测试需要对应环境。

```bash
# 插件版使用 Python 3.10+
python3 -m pip install -r requirements-purchase.txt
python3 -m unittest discover -s tests -t .

# 或使用 pytest
python3 -m pytest tests -q
```

测试锁定的是**数据结构不变量**（键是否齐全、天赋图引用是否可解析、主树是否连通、图标是否落地）与**确定性工具的行为**（检索、排序、BFS 算点、权重概率），不锁死会随赛季变动的具体数值——因此重新抓取数据后不会误报，而真正坏掉的数据会立刻报出来。

---

## 贡献指南

欢迎通过 Fork + Pull Request 参与共建：

- **按功能切分分支**：开发新功能或修复建议单独开分支，保持 `main` 随时可运行。
- **提交前跑通测试**：`python3 -m unittest discover -s tests -t .`。
- **离线数据校验**：若通过 `scrape_poe2db_*.py` 刷新了 `output/` 数据，请运行 `python3 data_health.py` 完成结构自检。

---

## 数据抓取与版本更新

当《流放之路 2》发布新赛季或数值补丁时，可按需重新运行对应的零依赖爬虫脚本刷新本地离线库：

```bash
python3 scrape_poe2db_mods.py          # 刷新 43 类装备词缀（17,323+）
python3 scrape_poe2db_bases.py         # 刷新 35 类装备底材（1,827+）
python3 scrape_poe2db_vaal_enchants.py # 刷新 31 部位瓦尔宝珠腐化附魔（337）
python3 scrape_poe2db_crafting.py      # 刷新 55 件常规工艺与做装预兆
python3 scrape_poe2db_uniques.py       # 刷新暗金列表与图片
python3 scrape_poe2db_details.py       # 刷新暗金游戏内完整详情卡
python3 scrape_poe2db_gems.py          # 刷新全量技能/辅助宝石与图标
python3 scrape_poe2db_gem_details.py   # 刷新 1-40 级数值表与推荐辅助
python3 scrape_poe2db_keywords.py      # 刷新官方机制词典
python3 scrape_poe2db_tree.py          # 刷新天赋树节点、坐标、边图、分组轨道与图标图集
python3 scrape_poe2db_ascendancies.py  # 刷新 27 个升华职业与节点依赖
python3 scrape_poe2db_emotions.py      # 刷新液化情感与涂油配方
```

### 天赋树（新赛季 / 1.0 上线）

天赋树数据版本**不写死**：脚本会先打开 poe2db 的天赋树页面，从它的画布脚本里读出当前 `poe2version`，再按这个版本抓数据与图集。所以 1.0 上线后通常只要重跑：

```bash
python3 scrape_poe2db_tree.py            # 自动探测版本 → 重抓 data_cn.json + 图标/边框图集 → 重建图与索引
python3 scrape_poe2db_tree.py --force    # 本地有旧缓存但想强制重下（比如官方热修）
python3 scrape_poe2db_tree.py --version 1.0 --force   # 探测失败/想指定版本时
```

重跑后会自动刷新 `poe2_passive_graph.json`、`poe2_passives.jsonl`、`poe2_passive_atlas.json` 与 `assets/`；重启 `web_ui.py` 即可生效（图只构建一次并缓存在内存里）。

**哪些是数据驱动、哪些可能要动一行代码**：

- 点数（123/8）、职业与升华列表、升华起点、节点坐标/轨道/图标、涂油配方——全部来自数据，不用改代码。
- 节点样式按「节点类型 + isNotable/isKeystone/isJewelSocket/isBlighted」映射，在 `web_ui.html` 的 `treeKind()` 里；如果 1.0 新增了全新节点类型（比如新的特殊机制节点），它会先按小天赋样式显示，补一行映射即可。
- 图集文件名（`skills.webp` / `frame.webp`）如果官方改名，改脚本顶部的 `ASSETS` 常量。

### 抓完自检

刷新数据后跑一遍结构自检，避免把半截数据带进仓库：

```bash
python3 data_health.py            # 人类可读报告；有 error 时退出码 1
python3 data_health.py --quiet    # 只输出结论（适合塞进脚本/CI）
python3 data_health.py --json     # 机器可读
python3 data_health.py --no-assets  # 跳过图片落地检查（只想查 JSON 时更快）
```

它校验的是**结构与引用完整性**：词缀字段是否齐全、天赋图邻居是否可解析、主树是否连通、机制别名索引是否自洽、涂油是否标准 3 瓶、引用的图标是否真的落在磁盘上。规模异常、少量孤点这类「数据源本身就不完美」的情况只报 warn，不会把自检判死。

退出码：`0` 无 error ｜ `1` 有 error ｜ `2` 数据文件读不出来。

---

## 目录结构

```text
poe2-foundry/
├── web_ui.py                 # 本地 HTTP 服务、静态资源与 API 路由
├── web_ui.html               # 三栏工作台前端（Obsidian Foundry 视觉体系）
├── agent_demo.py             # 本地知识库加载、确定性工具集与单 Agent 循环
├── multi_agent.py            # 4 专家并发协作引擎与主控汇总器
├── data_health.py            # 离线库结构自检（抓完数据跑一遍）
├── updater.py                # 零依赖 GitHub Releases 自动检测与一键热更新模块
├── VERSION                   # 本地当前版本号标识（供自动检测更新对比）
├── DESIGN.md                 # Obsidian Foundry 前端设计系统规范
├── CHANGELOG.md              # 版本更新日志
├── scrape_poe2db_*.py        # 面向 poe2db.tw/cn 的离线数据抓取脚本集
├── tests/                    # 回归测试（unittest，pytest 兼容）
├── assets/                   # 品牌横幅、P2F 浮雕图标与界面截图
└── output/                   # 结构化本地离线数据库、自定义逻辑与运行时参数
```

---

## 更新日志与开源协议

- 完整版本变更记录请参阅 [CHANGELOG.md](CHANGELOG.md)。
- 代码部分采用 [MIT License](LICENSE) 开源。
- **数据声明**：所有《流放之路 2》游戏文本、数值与美术资源版权归 **Grinding Gear Games** 所有，离线中文数据整理自 **[poe2db.tw](https://poe2db.tw/cn/)**，本项目仅用于个人学习与构筑研究，请勿用于商业用途。
