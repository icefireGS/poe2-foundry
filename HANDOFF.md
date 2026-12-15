# P2F 交接

- **项目**：PoE2 本地优先 Agent 与离线图鉴工作台（`11wonder/poe2-foundry`，MIT）。已发 `v0.2.1`（编年史 1.0 全量数据对齐：词缀 23,402/81 分类、暗金 509 含苍白王谕 97 亲和词缀、技能 1,171、底材 1,827，新增本地零依赖 `mcp_server.py`）。
- **模块**：`agent_demo.py`/`multi_agent.py`（内存查库、黑话归一化、上下文裁剪、4专家）；`mcp_server.py`（本地 stdio MCP Server）；`web_ui.py`/`web_ui.html`（`:8765`、天赋规划器、技能筛选、自定义服务商、更新弹窗）；`shortcut.py`（桌面图标）；`updater.py`（热更新）；`data_health.py`、`tests/`。
- **规范**：Python 3.9+ 零三方依赖；前端禁 Emoji/`#000000`/`Inter`；严禁联想 PoE1。
- **TODO**：`[P1]` SSE 流式；`[P1]` `SKILL.md` 加载；`[P2]` 工具缓存瘦身、PoB2 导入。
- **验证**：`python3 data_health.py --quiet` · `python3 -m unittest discover -s tests -t .` · `python3 -u web_ui.py --no-browser`
