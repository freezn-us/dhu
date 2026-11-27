# 东华大学多媒体教室运维系统 · 增量升级包构建脚本
# 只重建服务端 exe 并打包升级件，不重新打包 Setup / Launcher，适合日常功能迭代。
# 用法：
#   .\build_update.ps1                      自动递增补丁号（2.1.0 -> 2.1.1）
#   .\build_update.ps1 -Version 2.2.0       指定版本号
#   .\build_update.ps1 -Notes "修复xxx"
param(
    [string]$Version = '',
    [string]$Notes = ''
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Dist = Join-Path $Root 'dist'
$Releases = Join-Path $Root 'releases'
$AppName = '东华大学多媒体教室运维系统'
$Product = '东华大学多媒体教室运维系统'
$Company = '东华大学信息中心'
$Copyright = '© 2026 东华大学信息中心 版权所有'

function Write-Utf8($path, $text) {
    [System.IO.File]::WriteAllText($path, $text, (New-Object System.Text.UTF8Encoding($false)))
}

# ---------- 1. 版本号 ----------
$vf = Join-Path $Root 'version.json'
$prev = ''
if (Test-Path $vf) {
    try { $prev = [string](Get-Content $vf -Raw -Encoding UTF8 | ConvertFrom-Json).version } catch {}
}
if ($Version) {
    $newVersion = $Version.Trim().TrimStart('v', 'V')
} elseif ($prev) {
    $core = ($prev -split '-')[0]
    $parts = @($core.Split('.'))
    while ($parts.Count -lt 3) { $parts += '0' }
    try { $patch = [int]$parts[2] + 1 } catch { $patch = 1 }
    $newVersion = $parts[0] + '.' + $parts[1] + '.' + $patch
} else {
    $newVersion = '1.0.0'
}
if (-not $newVersion) { throw '无法确定版本号' }

$buildTime = (Get-Date).ToString('yyyy-MM-ddTHH:mm:sszzz')
if (-not $Notes) { $Notes = '常规功能更新' }

$PyExe = Join-Path $Root '.build-venv\Scripts\python.exe'
if (-not (Test-Path $PyExe)) { $PyExe = 'python' }

Write-Host '============================================'
Write-Host ('  增量升级包构建 v' + $newVersion)
Write-Host '============================================'

# ---------- 2. 写入版本文件 ----------
$verJson = [ordered]@{ version = $newVersion; buildTime = $buildTime; notes = $Notes } | ConvertTo-Json
Write-Utf8 $vf $verJson
Write-Utf8 (Join-Path $Root 'assets\version.json') $verJson
Write-Utf8 (Join-Path $Root 'assets\version.js') ("/* 由 build_update.ps1 自动生成，请勿手工修改 */`r`nwindow.APP_VERSION = '" + $newVersion + "';`r`n")

# ---------- 3. 前端压缩与版本资源 ----------
Write-Host '[1/4] 压缩前端资源并生成版本资源 ...'
$FrontDir = Join-Path $Root 'build\assets'
$VerResDir = Join-Path $Root 'build\version'
& $PyExe (Join-Path $Root 'tools\minify_assets.py') --src (Join-Path $Root 'assets') --out $FrontDir `
    --version $newVersion --copyright $Copyright --product $Product
if ($LASTEXITCODE -ne 0) { throw '前端压缩失败' }
& $PyExe (Join-Path $Root 'tools\make_version_info.py') --version $newVersion --out $VerResDir `
    --company $Company --product $Product --copyright $Copyright
if ($LASTEXITCODE -ne 0) { throw '生成版本资源失败' }

# ---------- 4. 仅打包服务端 ----------
$Icon = Join-Path $Root 'assets\dhu-ops.ico'
Write-Host '[2/4] 打包服务端 dhu-ops-server.exe ...'
Push-Location $Root
try {
    Remove-Item (Join-Path $Dist 'dhu-ops-server.spec') -ErrorAction SilentlyContinue
    $ErrorActionPreference = 'Continue'
    & $PyExe -m PyInstaller --noconfirm --clean --onefile --noconsole --name dhu-ops-server `
        --icon $Icon `
        --version-file (Join-Path $VerResDir 'server.txt') `
        --distpath $Dist --workpath (Join-Path $env:TEMP 'dhu_build_server') --specpath $Dist `
        --additional-hooks-dir "$Root\tools\pyi_hooks" `
        --add-data "$Root\index.html;." --add-data "$FrontDir;assets" --add-data "$Root\vendor;vendor" `
        --add-data "$Root\build\license\license.json;." `
        --exclude-module numpy --exclude-module scipy --exclude-module pandas --exclude-module matplotlib `
        --exclude-module tkinter --exclude-module IPython --exclude-module pytest `
        "$Root\server.py" 2>&1 | ForEach-Object { Write-Host $_ }
    $ErrorActionPreference = 'Stop'
    if ($LASTEXITCODE -ne 0) { throw '服务端打包失败' }

    $SignScript = Join-Path $Root 'tools\sign_exes.ps1'
    if (Test-Path $SignScript) {
        Write-Host '[3/4] 数字签名 ...'
        $ErrorActionPreference = 'Continue'
        & $SignScript -Files @((Join-Path $Dist 'dhu-ops-server.exe'))
        $ErrorActionPreference = 'Stop'
    }
} finally {
    Pop-Location
}

# ---------- 5. 组装增量包 ----------
Write-Host '[4/4] 组装增量升级包 ...'
$relDir = Join-Path $Releases ('v' + $newVersion + '-update')
if (Test-Path $relDir) { Remove-Item $relDir -Recurse -Force }
New-Item -ItemType Directory -Force -Path $relDir | Out-Null

Copy-Item (Join-Path $Dist 'dhu-ops-server.exe') (Join-Path $relDir 'dhu-ops-server.exe') -Force
Copy-Item $vf (Join-Path $relDir 'version.json') -Force
Copy-Item (Join-Path $Root 'upgrade.ps1') (Join-Path $relDir 'upgrade.ps1') -Force
Copy-Item (Join-Path $Root 'rollback.ps1') (Join-Path $relDir 'rollback.ps1') -Force
$Cer = Join-Path $Root 'codesign\DHU-Ops-CodeSign.cer'
if (Test-Path $Cer) { Copy-Item $Cer (Join-Path $relDir 'DHU-Ops-CodeSign.cer') -Force }

$bat = @'
@echo off
chcp 936 >nul
setlocal EnableExtensions
net session >nul 2>&1
if %errorlevel% neq 0 (
  echo 正在请求管理员权限...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0upgrade.ps1" %*
echo.
pause
'@
[System.IO.File]::WriteAllText((Join-Path $relDir '一键升级.bat'), ($bat -replace "`r?`n", "`r`n"), [System.Text.Encoding]::GetEncoding(936))

$zip = Join-Path $Releases ($AppName + '_v' + $newVersion + '_增量升级包.zip')
if (Test-Path $zip) { Remove-Item $zip -Force }
Compress-Archive -Path (Join-Path $relDir '*') -DestinationPath $zip -Force

Write-Host ''
Write-Host ('[完成] v' + $newVersion + ' 增量升级包已生成')
Write-Host ('  目录：' + $relDir)
Write-Host ('  压缩包：' + $zip)
Write-Host '  现场用法：解压后右键「一键升级.bat」以管理员身份运行，脚本会自动停服、备份、替换、重启，失败自动回滚。'
