# 东华大学多媒体教室运维系统 · 增量升级脚本（随增量包分发）
# 用法：双击「一键升级.bat」；或 一键升级.bat D:\安装目录
param(
    [Parameter(Position = 0)]
    [string]$InstallDir = 'C:\dhu-ops'
)

$ErrorActionPreference = 'Continue'
$PkgDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ExeName = 'dhu-ops-server.exe'
$LauncherName = 'DHU-Ops-Launcher.exe'
$TaskName = 'DHU-Ops-Server'
$RunKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$RunValue = 'DHU-Ops-Launcher'

function Read-Ver([string]$path) {
    try {
        $j = Get-Content $path -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($j.version) { return [string]$j.version }
    } catch {}
    return ''
}

function Test-Health([int]$port) {
    for ($i = 0; $i -lt 25; $i++) {
        Start-Sleep -Seconds 1
        try {
            $r = Invoke-WebRequest ('http://127.0.0.1:' + $port + '/api/health') -UseBasicParsing -TimeoutSec 2
            if ($r.StatusCode -eq 200) { return $true }
        } catch {}
    }
    return $false
}

Write-Host '============================================'
Write-Host '  东华大学多媒体教室运维系统 · 增量升级'
Write-Host '============================================'

$newExe = Join-Path $PkgDir $ExeName
$newVerFile = Join-Path $PkgDir 'version.json'
if (-not (Test-Path $newExe)) {
    Write-Host ('[错误] 升级包内缺少 ' + $ExeName + '，请确认压缩包完整解压。')
    exit 1
}

if (-not (Test-Path (Join-Path $InstallDir $ExeName))) {
    Write-Host ('[提示] 在 ' + $InstallDir + ' 未找到已安装的系统。')
    $InstallDir = Read-Host '请输入安装目录（直接回车取消）'
    if (-not $InstallDir) { Write-Host '已取消。'; exit 1 }
}
if (-not (Test-Path (Join-Path $InstallDir $ExeName))) {
    Write-Host '[错误] 安装目录无效，已取消。'
    exit 1
}

$newVer = Read-Ver $newVerFile
$curVer = Read-Ver (Join-Path $InstallDir 'version.json')
if (-not $curVer) { $curVer = 'unknown' }
if ($newVer -and $curVer -eq $newVer) {
    Write-Host ('[提示] 当前已是 v' + $curVer + '，无需升级。')
    exit 0
}

Write-Host ('安装目录：' + $InstallDir)
Write-Host ('版本变化：v' + $curVer + '  ->  v' + $newVer)
$ans = Read-Host '确认升级？输入 Y 回车继续，其他任意键取消'
if ($ans.Trim().ToUpper() -ne 'Y' -and $ans.Trim().ToUpper() -ne 'YES') { Write-Host '已取消。'; exit 0 }

# 备份当前版本，便于失败回滚
$VersionsRoot = Join-Path $InstallDir 'versions'
$bakDir = Join-Path $VersionsRoot $curVer
New-Item -ItemType Directory -Force -Path $bakDir | Out-Null
Copy-Item (Join-Path $InstallDir $ExeName) (Join-Path $bakDir $ExeName) -Force
if (Test-Path (Join-Path $InstallDir 'version.json')) {
    Copy-Item (Join-Path $InstallDir 'version.json') (Join-Path $bakDir 'version.json') -Force
}
Write-Host ('已备份当前版本到 versions\' + $curVer)

Write-Host '停止服务...'
& schtasks /end /tn $TaskName 2>$null | Out-Null
Get-Process -Name 'dhu-ops-server' -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2

Write-Host '替换程序...'
Copy-Item $newExe (Join-Path $InstallDir $ExeName) -Force
if (Test-Path $newVerFile) { Copy-Item $newVerFile (Join-Path $InstallDir 'version.json') -Force }

$port = 8420
try {
    $p = (Get-Content (Join-Path $InstallDir 'port.txt') -Raw).Trim()
    if ($p) { $port = [int]$p }
} catch {}

Write-Host '启动服务...'
$autoStart = $false
try {
    $v = (Get-ItemProperty -Path $RunKey -Name $RunValue -ErrorAction Stop).$RunValue
    if ($v) { $autoStart = $true }
} catch {}
$launcher = Join-Path $InstallDir $LauncherName
if ($autoStart -and (Test-Path $launcher)) {
    Start-Process -FilePath $launcher -ArgumentList '--tray' -WorkingDirectory $InstallDir
} else {
    Start-Process -FilePath (Join-Path $InstallDir $ExeName) -WorkingDirectory $InstallDir
}

if (Test-Health $port) {
    Write-Host ''
    Write-Host ('[成功] 已升级到 v' + $newVer + '，服务运行正常：http://127.0.0.1:' + $port)
    exit 0
}

Write-Host ''
Write-Host '[警告] 新版本服务未通过健康检查，正在自动回滚...'
Get-Process -Name 'dhu-ops-server' -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2
Copy-Item (Join-Path $bakDir $ExeName) (Join-Path $InstallDir $ExeName) -Force
if (Test-Path (Join-Path $bakDir 'version.json')) {
    Copy-Item (Join-Path $bakDir 'version.json') (Join-Path $InstallDir 'version.json') -Force
}
if ($autoStart -and (Test-Path $launcher)) {
    Start-Process -FilePath $launcher -ArgumentList '--tray' -WorkingDirectory $InstallDir
} else {
    Start-Process -FilePath (Join-Path $InstallDir $ExeName) -WorkingDirectory $InstallDir
}
if (Test-Health $port) {
    Write-Host ('[已回滚] 已恢复 v' + $curVer + '，服务运行正常。请把日志发给厂商排查。')
} else {
    Write-Host '[错误] 回滚后服务仍未启动，请查看安装目录 logs\server.log 并联系厂商。'
}
exit 1
