# sync_upstream.ps1 - 从官方上游 11wonder/poe2-foundry 拉取最新 1.0 数据与功能并合入下游 custom 分支
$ErrorActionPreference = "Stop"
$git = "C:\Program Files\Git\cmd\git.exe"
if (-not (Test-Path $git)) { $git = "git" }
Set-Location $PSScriptRoot

# 自动继承 Windows 系统代理（如有）
$reg = Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings' -ErrorAction SilentlyContinue
if ($reg -and $reg.ProxyEnable -eq 1 -and $reg.ProxyServer) {
    $ps = if ($reg.ProxyServer -match "^https?://") { $reg.ProxyServer } else { "http://$($reg.ProxyServer)" }
    $env:HTTP_PROXY = $ps; $env:HTTPS_PROXY = $ps
}

Write-Host "[1/3] 正在从官方上游 (upstream) 拉取最新更新..." -ForegroundColor Cyan
& $git fetch upstream main
Write-Host "[2/3] 更新本地镜像 main 分支..." -ForegroundColor Cyan
& $git branch -f main upstream/main
Write-Host "[3/3] 合并官方更新到下游 custom 分支..." -ForegroundColor Cyan
& $git checkout custom
& $git merge upstream/main -m "Merge upstream official poe2-foundry updates"
Write-Host "`n[完成] 上游更新已安全合并到 custom 分支！重启 P2F 即可生效。" -ForegroundColor Green
