# P2F 插件版启动指南

## 首次启动

Windows x64 推荐安装 Python 3.12 和 pip，解压到可写目录后双击 `start_full.bat`。首次启动会按 `requirements-purchase.txt` 安装缺少的 PuLP 到项目内的 `.purchase_lib`。已安装匹配版本时无需重复下载。请保留命令行窗口，停止服务可按 Ctrl+C。

只使用标准库图鉴可运行 `python web_ui.py` 或双击 `start.bat`。此入口不加载采购插件。

命令行也可在项目根目录执行以下命令。使用插件时至少需要 Python 3.10。

```powershell
python p2f_start.py --install --check
python p2f_start.py
```

自检会启动临时本地服务并访问首页、BD 静态文件和采购接口，运行一次 CBC 求解，随后退出。自检不验证市集登录、模型调用或真实 PoB 计算。其他平台可以尝试相同 Python 入口，当前 PoB 桥接使用 Windows x64 DLL。

## 按需接入

- AI 在网页设置中心选择模型和服务商，填写自己的 API Key。
- PoB 实算需要解压好的 PoB2 Windows x64 运行目录，包含 `lua51.dll`、`HeadlessWrapper.lua`、`Data`。默认寻找项目同级的 `pob2`。
- P2V 默认寻找同级的 `poe2-vault`。自用库存、国际服流派画像、市场材料行情和部分评分依赖它的代码或本地数据。没有 P2V 时可使用独立的采购求解器。缺少市场数据时汇率可能使用默认估计，按实时价格采购前应核对汇率。
- 旧鉴宝工具默认寻找同级的 `poe2-cn-appraiser`。它只作为部分配置和数据的备选来源。
- 浏览器扩展在扩展管理中选择加载已解压的 `p2f-browser-ext` 目录。

自定义路径使用进程环境变量。相对路径按 P2F 根目录解析。以下设置只作用于本次 PowerShell 会话，使用自己的可信安装目录。

```powershell
$env:POB2_DIR = "D:\Games\PoB2"
$env:P2V_ROOT = "D:\Tools\poe2-vault"
python p2f_start.py --check
python p2f_start.py
```

### 独立市集配置

可在项目下新建 `.purchase_data/trade.json`。此文件优先于 P2V 和旧鉴宝配置。没有此文件时，依次读取两个工具的 `config.json`。使用自己的赛季和有效登录信息，示例中留空的 Cookie 不能查询挂单。

```json
{"poe_cn":{"league":"填写游戏内的赛季名称","cookie":""}}
```

请勿分享 `.purchase_data`、`.env`、角色快照、日志或浏览器登录凭据。若仅需离线浏览，可不配置市集。

## 跨部位比价

采购范围中填写第一武器组换装后的整套最低值，技能填装备加成。最低成本优先压低满足条件的支出，性价比比较新增评分与新增花费。第一轮按部位搜索，第二轮根据已有可行组合和价格补搜缺口。全局门槛的扩展查询最多十组，22 秒后停止发起新的扩展查询，已开始的请求、限速等待和原有补查可能更久。价格结论限于已取得的候选。PoB 不可用时应留意估算标记和待确认提示。
