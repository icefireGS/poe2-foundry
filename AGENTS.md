# Fork 维护与推送

本项目基于 `11wonder/poe2-foundry` 开发。上游 `upstream` 仅用于获取和比较原仓库更新。所有开发提交都推送到自己的 Fork `icefireGS/poe2-foundry`。推送前用 `git remote get-url --push origin` 核对目标。

日常开发使用 `custom` 分支。创建提交后立即执行 `git push origin HEAD:refs/heads/custom`，并用 `git rev-parse HEAD` 和 `git ls-remote origin refs/heads/custom` 核对提交哈希。若用户指定其他开发分支，使用 Fork 中对应的同名分支。推送失败时保留本地提交并说明原因，避免强推。

保留上游署名和许可。同步上游时先检查差异，保留 Fork 的定制功能，合并后运行测试。日常提交不改动 `main`，不向上游推送或自动创建 PR。

内置更新器仅查询上游发布信息。同步上游时保留直接安装禁用逻辑，运行 `python -m unittest tests.test_updater` 验证。上游改动经维护者评估后再合入 `custom`。
