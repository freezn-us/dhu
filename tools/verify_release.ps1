# 东华大学多媒体教室运维系统 · 发布件校验
# 用法：
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\verify_release.ps1 -Version 2.4.3
# 说明：
#   - 只读校验，不修改任何发布件；仅在临时目录解包三个 exe 做哈希比对，结束后清理。
#   - 阻塞项（FAIL）任一不通过即返回退出码 1；提示项（WARN）不影响退出码。
#   - 自签名证书在本机未受信任时 Authenticode 状态为 UnknownError，属预期；
#     判定标准是「存在签名 + 签名主体正确 + 有可信时间戳」。
param(
    [Parameter(Mandatory = $true)][string]$Version,
    [switch]$KeepTemp
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$AppName = '东华大学多媒体教室运维系统'
$ver = $Version.Trim().TrimStart('v', 'V')
$RelDir = Join-Path $Root ('releases\v' + $ver)
$ZipRel = Join-Path (Join-Path $Root 'releases') ($AppName + '_v' + $ver + '_一键安装包.zip')
$ZipRoot = Join-Path $Root ($AppName + '_v' + $ver + '_一键安装包.zip')
$ZipLatest = Join-Path $Root ($AppName + '_一键安装包.zip')
$Exes = @('dhu-ops-server.exe', 'DHU-Ops-Launcher.exe', 'DHU-Ops-Setup.exe')
$CerRepo = Join-Path $Root 'codesign\DHU-Ops-CodeSign.cer'

$script:rows = @()

function Check {
    param([string]$Group, [string]$Name, [bool]$Ok, [string]$Detail = '', [bool]$Blocking = $true)
    $st = if ($Ok) { 'PASS' } elseif ($Blocking) { 'FAIL' } else { 'WARN' }
    $script:rows += [pscustomobject]@{ Group = $Group; Name = $Name; Status = $st; Detail = $Detail }
    $line = '[{0}] {1} {2}' -f $st, $Group, $Name
    if ($Detail) { $line += '  | ' + $Detail }
    Write-Host $line
}

function Get-EntryText {
    param($Entry, [int]$CodePage = 65001)
    $s = $Entry.Open()
    $ms = New-Object System.IO.MemoryStream
    $s.CopyTo($ms)
    $s.Close()
    $bytes = $ms.ToArray()
    $ms.Dispose()
    if ($CodePage -eq 65001) { return [System.Text.Encoding]::UTF8.GetString($bytes) }
    return [System.Text.Encoding]::GetEncoding($CodePage).GetString($bytes)
}

function Get-Sha256 {
    param([string]$Path)
    return (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash
}

function Get-MissingBytes {
    param([string]$Path, [string[]]$Needles)
    $bytes = [System.IO.File]::ReadAllBytes($Path)
    $latin = [System.Text.Encoding]::GetEncoding(28591).GetString($bytes)
    $miss = @()
    foreach ($n in $Needles) {
        if ($latin.IndexOf($n, [System.StringComparison]::Ordinal) -lt 0) { $miss += $n }
    }
    return $miss
}

# ---------- 前置：发布件必须存在 ----------
if (-not (Test-Path -LiteralPath $ZipRel)) {
    Write-Host ('[FAIL] 找不到发布包：' + $ZipRel)
    exit 1
}
if (-not (Test-Path -LiteralPath $RelDir)) {
    Write-Host ('[FAIL] 找不到归档目录：' + $RelDir)
    exit 1
}

Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [System.IO.Compression.ZipFile]::OpenRead($ZipRel)
$entries = @{}
foreach ($e in $zip.Entries) { $entries[($e.FullName -replace '\\', '/')] = $e }
$zipNames = @($entries.Keys)

function Get-Entry {
    param([string]$Name)
    return $entries[$AppName + '/' + $Name]
}

# ---------- A. 产物与命名 ----------
Check 'A1' 'releases 下存在版本化一键安装包' (Test-Path -LiteralPath $ZipRel) $ZipRel
Check 'A2' '项目根存在同名安装包' (Test-Path -LiteralPath $ZipRoot) $ZipRoot
Check 'A3' '兼容旧链接的「最新版」安装包已更新' (Test-Path -LiteralPath $ZipLatest) $ZipLatest
$hashRel = Get-Sha256 $ZipRel
$sameRoot = (Test-Path -LiteralPath $ZipRoot) -and ((Get-Sha256 $ZipRoot) -eq $hashRel)
$sameLatest = (Test-Path -LiteralPath $ZipLatest) -and ((Get-Sha256 $ZipLatest) -eq $hashRel)
Check 'A4' '三处安装包字节一致' ($sameRoot -and $sameLatest) ('SHA256 ' + $hashRel.Substring(0, 16) + '…')

# ---------- B. 归档目录 ----------
$missB1 = @($Exes | Where-Object { -not (Test-Path -LiteralPath (Join-Path $RelDir $_)) })
Check 'B1' '归档含三个 exe' ($missB1.Count -eq 0) ($missB1 -join ',')
$needB2 = @('version.json', 'license.json', 'release_license.json', 'rollback.ps1', 'assets-manifest.json')
$missB2 = @($needB2 | Where-Object { -not (Test-Path -LiteralPath (Join-Path $RelDir $_)) })
Check 'B2' '归档含版本/授权/回滚/清单文件' ($missB2.Count -eq 0) ($missB2 -join ',')
$cerNeed = Test-Path -LiteralPath $CerRepo
$cerOk = (-not $cerNeed) -or (Test-Path -LiteralPath (Join-Path $RelDir 'DHU-Ops-CodeSign.cer'))
Check 'B3' '归档随附代码签名证书' $cerOk ('仓库证书存在：' + $cerNeed)

# ---------- C. zip 内部结构 ----------
$missC1 = @($Exes | Where-Object { -not $entries.ContainsKey($AppName + '/' + $_) })
Check 'C1' '包内应用目录含三个 exe' ($missC1.Count -eq 0) ($missC1 -join ',')
$needC2 = @('version.json', 'license.json', 'rollback.ps1', '版本回滚.bat', '版本说明.txt')
$missC2 = @($needC2 | Where-Object { -not $entries.ContainsKey($AppName + '/' + $_) })
Check 'C2' '包内含版本/授权/回滚/说明文件' ($missC2.Count -eq 0) ($missC2 -join ',')
$batEntry = Get-Entry '版本回滚.bat'
$batText = if ($batEntry) { Get-EntryText $batEntry 936 } else { '' }
Check 'C3' '版本回滚.bat 为 GBK 且含提权逻辑' `
    ($batText -match 'chcp 936' -and $batText -match 'RunAs') ''
$badC4 = @($zipNames | Where-Object {
        $_ -match '\.(pem|key|p12|pfx|db|sqlite|sqlite3)$' -or $_ -match 'private' })
Check 'C4' '包内无私钥/证书/数据库文件' ($badC4.Count -eq 0) ($badC4 -join ',')

# ---------- D. 版本一致性 ----------
$verEntry = Get-Entry 'version.json'
$zipVer = if ($verEntry) { Get-EntryText $verEntry 65001 | ConvertFrom-Json } else { $null }
$archVer = Get-Content -LiteralPath (Join-Path $RelDir 'version.json') -Raw -Encoding UTF8 | ConvertFrom-Json
Check 'D1' '包内版本号与归档一致' `
    ($zipVer -and $zipVer.version -eq $ver -and $zipVer.buildTime -eq $archVer.buildTime) `
    ('version=' + $zipVer.version + ' buildTime=' + $zipVer.buildTime)
$noteEntry = Get-Entry '版本说明.txt'
$noteText = if ($noteEntry) { Get-EntryText $noteEntry 65001 } else { '' }
Check 'D2' '版本说明写明版本号' ($noteText -match ('版本号：v' + [regex]::Escape($ver))) ''
$idxPath = Join-Path $Root 'releases\releases.json'
$idx = @()
if (Test-Path -LiteralPath $idxPath) {
    $parsed = Get-Content -LiteralPath $idxPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $idx = @($parsed | Where-Object { $_ -and $_.PSObject.Properties['version'] })
}
$cur = @($idx | Where-Object { $_.version -eq $ver })
$pathsOk = $false
if ($cur.Count -eq 1) {
    $p1 = Join-Path $Root $cur[0].server
    $p2 = Join-Path $Root $cur[0].setup
    $p3 = $cur[0].zip
    $pathsOk = (Test-Path -LiteralPath $p1) -and (Test-Path -LiteralPath $p2) -and (Test-Path -LiteralPath $p3)
}
Check 'D3' 'releases.json 含本版条目且路径有效' ($cur.Count -eq 1 -and $pathsOk) ('条目数 ' + $idx.Count)
$others = @($idx | Where-Object { $_.version -ne $ver })
$kept = @($others | Where-Object {
        Test-Path -LiteralPath (Join-Path $Root ('releases\v' + $_.version)) })
$missD4 = @($kept | Where-Object {
        -not (Test-Path -LiteralPath (Join-Path $Root $_.server)) })
Check 'D4' '磁盘保留的历史归档服务端文件完好' `
    ($kept.Count -ge 1 -and $missD4.Count -eq 0) `
    ('历史条目 ' + $others.Count + ' 个，其中归档仍在 ' + $kept.Count + ' 个，缺文件 ' + $missD4.Count)
$verJs = Get-Content -LiteralPath (Join-Path $Root 'assets\version.js') -Raw -Encoding UTF8
$verJson = Get-Content -LiteralPath (Join-Path $Root 'assets\version.json') -Raw -Encoding UTF8
Check 'D5' '前端版本文件同步为本版' `
    ($verJs -match [regex]::Escape($ver) -and $verJson -match [regex]::Escape($ver)) ''

# ---------- E. exe 与数字签名 ----------
$sigBad = @()
$detailE1 = @()
foreach ($n in $Exes) {
    $p = Join-Path $RelDir $n
    if (-not (Test-Path -LiteralPath $p)) { $sigBad += ($n + ':缺失'); continue }
    $sig = Get-AuthenticodeSignature -LiteralPath $p
    $subj = if ($sig.SignerCertificate) { $sig.SignerCertificate.Subject } else { '' }
    $ts = if ($sig.TimeStamperCertificate) { $sig.TimeStamperCertificate.Subject } else { '' }
    $detailE1 += ($n + ' → ' + $sig.Status)
    if ($sig.Status -eq 'NotSigned' -or $subj -notmatch 'DHU-Ops Code Signing' -or -not $ts) {
        $sigBad += ($n + ':' + $sig.Status + '/' + $subj)
    }
}
Check 'E1' '三个 exe 均已签名且含可信时间戳' ($sigBad.Count -eq 0) ($detailE1 -join ' ; ')
$buildTime = [datetime]::Parse($archVer.buildTime)
$stale = @($Exes | Where-Object {
        (Test-Path -LiteralPath (Join-Path $RelDir $_)) -and
        ((Get-Item -LiteralPath (Join-Path $RelDir $_)).LastWriteTime -lt $buildTime) })
Check 'E2' 'exe 落盘时间不早于构建时间' ($stale.Count -eq 0) `
    ('buildTime=' + $archVer.buildTime + ' 过期文件：' + ($stale -join ','))

$tmp = Join-Path $env:TEMP ('dhu_verify_' + $ver)
if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force }
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$hashDiff = @()
foreach ($n in $Exes) {
    $e = Get-Entry $n
    if (-not $e) { $hashDiff += ($n + ':包内缺失'); continue }
    $out = Join-Path $tmp $n
    [System.IO.Compression.ZipFileExtensions]::ExtractToFile($e, $out, $true)
    $a = Get-Sha256 $out
    $b = Get-Sha256 (Join-Path $RelDir $n)
    if ($a -ne $b) { $hashDiff += $n }
}
Check 'E3' '包内 exe 与归档 exe 哈希一致' ($hashDiff.Count -eq 0) ($hashDiff -join ',')
$missE4 = Get-MissingBytes (Join-Path $RelDir 'dhu-ops-server.exe') `
    @('monthly_generate', 'monthly_doc', 'monthly_metrics', 'monthly_export', 'monthly_report')
Check 'E4' '服务端包含月报五个模块' ($missE4.Count -eq 0) ('缺失：' + ($missE4 -join ','))

# ---------- F. 功能与授权 ----------
$frontDir = Join-Path $Root 'build\assets'
if (Test-Path -LiteralPath (Join-Path $frontDir 'views-monthly.js')) {
    $vm = Get-Content -LiteralPath (Join-Path $frontDir 'views-monthly.js') -Raw -Encoding UTF8
    $st = Get-Content -LiteralPath (Join-Path $frontDir 'store.js') -Raw -Encoding UTF8
    $okF1 = ($vm -match '正式月报') -and ($vm -match 'pickAdjust') -and
             ($st -match 'monthlyGenerate') -and ($st -match 'monthlySetStatus') -and
             ($st -match 'monthlyExport')
    Check 'F1' '压缩后的前端含正式月报能力' $okF1 ''
} else {
    Check 'F1' '压缩后的前端含正式月报能力' $false 'build\assets 不存在（构建目录已清理）' $false
}
$lic = Get-Content -LiteralPath (Join-Path $RelDir 'license.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$licCfg = Get-Content -LiteralPath (Join-Path $RelDir 'release_license.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$expectExp = ([datetime]::Parse($lic.issued)).AddMonths(7).ToString('yyyy-MM-dd')
$okF2 = ($lic.machine -eq '*') -and ($lic.org -eq $licCfg.org) -and
        ($lic.edition -eq $licCfg.edition) -and ([int]$lic.max_users -eq [int]$licCfg.max_users) -and
        ($lic.expires -eq $expectExp)
Check 'F2' '通用授权参数与有效期正确' $okF2 `
    ('machine=' + $lic.machine + ' users=' + $lic.max_users + ' 到期=' + $lic.expires)
$manifestPath = Join-Path $RelDir 'assets-manifest.json'
if ((Test-Path -LiteralPath $manifestPath) -and (Test-Path -LiteralPath $frontDir)) {
    $man = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $manNames = @()
    if ($man -is [array]) { $manNames = @($man | ForEach-Object { $_.file }) }
    elseif ($man.PSObject.Properties['files']) { $manNames = @($man.files.PSObject.Properties.Name) }
    $actual = @()
    foreach ($f in Get-ChildItem -LiteralPath $frontDir -Recurse -File) {
        $actual += $f.FullName.Substring($frontDir.Length + 1).Replace('\', '/')
    }
    $missF3 = @($manNames | Where-Object { $actual -notcontains $_ })
    $badF3 = @()
    foreach ($n in $manNames) {
        $p = Join-Path $frontDir ($n -replace '/', '\')
        if (-not (Test-Path -LiteralPath $p)) { continue }
        $exp = $man.files.PSObject.Properties[$n].Value.sha256
        if ($exp -and ((Get-Sha256 $p) -ne $exp)) { $badF3 += $n }
    }
    Check 'F3' '前端清单与压缩产物一致（含哈希）' `
        ($missF3.Count -eq 0 -and $badF3.Count -eq 0) `
        ('清单 ' + $manNames.Count + ' 项，缺失 ' + $missF3.Count + '，哈希不符 ' + $badF3.Count)
} else {
    Check 'F3' '前端清单与压缩产物一致' $false '缺少 assets-manifest.json 或 build\assets' $false
}
$badF4 = @(Get-ChildItem -LiteralPath $RelDir -Recurse -File | Where-Object {
        $_.Extension -in '.db', '.sqlite', '.pem', '.key', '.p12', '.pfx' -or $_.Name -like '*private*' })
Check 'F4' '归档目录无数据库与私钥' ($badF4.Count -eq 0) ($badF4.Name -join ',')

# ---------- G. 回滚链路 ----------
$rbEntry = Get-Entry 'rollback.ps1'
$rbOk = $false
if ($rbEntry) {
    $rbTmp = Join-Path $tmp 'rollback.ps1'
    [System.IO.Compression.ZipFileExtensions]::ExtractToFile($rbEntry, $rbTmp, $true)
    $rbOk = (Get-Sha256 $rbTmp) -eq (Get-Sha256 (Join-Path $Root 'rollback.ps1'))
}
Check 'G1' '包内回滚脚本与仓库一致' ($rbOk -and $batEntry) ''
$prev = @($others | Sort-Object { [datetime]::Parse($_.buildTime) } -Descending)
$prevOk = $false
$prevName = ''
if ($prev.Count -ge 1) {
    $prevName = $prev[0].version
    $prevDir = Join-Path $Root ('releases\v' + $prevName)
    $miss = @($Exes | Where-Object { -not (Test-Path -LiteralPath (Join-Path $prevDir $_)) })
    $prevOk = ($miss.Count -eq 0)
}
Check 'G2' '上一版本三个 exe 完好可回滚' $prevOk ('上一版本 v' + $prevName)

# ---------- 收尾 ----------
$zip.Dispose()
if (-not $KeepTemp -and (Test-Path -LiteralPath $tmp)) { Remove-Item -LiteralPath $tmp -Recurse -Force }

$fail = @($script:rows | Where-Object { $_.Status -eq 'FAIL' })
$warn = @($script:rows | Where-Object { $_.Status -eq 'WARN' })
$pass = @($script:rows | Where-Object { $_.Status -eq 'PASS' })
Write-Host ''
Write-Host ('v' + $ver + ' 校验结果：通过 ' + $pass.Count + '，提示 ' + $warn.Count + '，失败 ' + $fail.Count)
if ($fail.Count -gt 0) {
    Write-Host '失败项：'
    foreach ($r in $fail) { Write-Host ('  - ' + $r.Group + ' ' + $r.Name + '  ' + $r.Detail) }
    exit 1
}
exit 0
