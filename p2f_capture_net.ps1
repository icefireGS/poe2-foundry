param(
  [int]$Seconds = 60,
  [string]$Label = "poe2",
  [string]$OutDir = (Join-Path $PSScriptRoot "captures")
)

# 只读网络抓包：用 Windows 自带 pktmon 记录本机流量，导出 pcapng + 文本摘要。
# 不注入游戏、不改游戏文件、不绕过反作弊；仅用于分析自己的客户端流量。

$ErrorActionPreference = "Stop"
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
  [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $isAdmin) {
  Write-Host "需要管理员权限运行 pktmon，请右键 PowerShell『以管理员身份运行』后重试。" -ForegroundColor Red
  exit 1
}
if ($Seconds -lt 3) { $Seconds = 3 }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$base = Join-Path $OutDir "net_${Label}_${stamp}"
$etl = "$base.etl"
$pcap = "$base.pcapng"
$txt = "$base.txt"

Write-Host "准备抓包 ${Seconds}s -> $etl"
try { & pktmon stop 2>$null | Out-Null } catch {}
try { & pktmon filter remove 2>$null | Out-Null } catch {}
Start-Sleep -Milliseconds 500

& pktmon start --capture --comp all --pkt-size 0 --file-size 512 --file-name $etl --log-mode circular | Out-Host
if ($LASTEXITCODE -ne 0) {
  Write-Host "pktmon 启动失败（退出码 $LASTEXITCODE）。" -ForegroundColor Red
  exit 1
}
$started = Get-Date
Write-Host "抓包中... 现在去游戏里打开仓库各页签和市集交易页（切换/刷新几次）；$Seconds 秒后自动停止。"
for ($i = $Seconds; $i -gt 0; $i--) {
  if ($i -eq $Seconds -or $i % 10 -eq 0) { Write-Host "剩余 ${i}s" }
  Start-Sleep -Seconds 1
}
& pktmon stop | Out-Host
Start-Sleep -Milliseconds 500

if (Test-Path $etl) {
  Write-Host "转换 pcapng..."
  & pktmon etl2pcap $etl --out $pcap | Out-Host
  Write-Host "转换文本摘要..."
  & pktmon etl2txt $etl --out $txt --brief | Out-Host
  $etlMB = [math]::Round((Get-Item $etl).Length / 1MB, 2)
  Write-Host "完成：耗时 $([math]::Round(((Get-Date) - $started).TotalSeconds, 1))s，ETL ${etlMB}MB"
  Write-Host "PCAPNG: $pcap"
  if (Test-Path $txt) { Write-Host "文本摘要: $txt" }
} else {
  Write-Host "未找到抓包文件：$etl" -ForegroundColor Red
  exit 1
}
