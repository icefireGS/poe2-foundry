# 提交与推送

在本仓库创建提交后，立即将当前工作分支推送到对应的远端分支。插件版开发分支为 `custom`，对应 `origin/custom`。

推送后用 `git rev-parse HEAD` 和 `git ls-remote origin refs/heads/custom` 核对提交哈希。其他分支使用其对应的远端和分支名。若推送失败，保留本地提交并说明原因，避免强制推送或覆盖他人改动。
