# 为构建产物添加 Authenticode 数字签名（自签名证书）
# 用法：powershell -ExecutionPolicy Bypass -File tools\sign_exes.ps1 -Files a.exe,b.exe
# 证书默认读取 codesign\DHU-Ops-CodeSign.pfx，口令读取 codesign\password.txt
param(
    [Parameter(Mandatory = $true)]
    [string[]]$Files,
    [string]$Pfx = '',
    [string]$Password = '',
    [string]$TimestampServer = 'http://timestamp.digicert.com'
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
if (-not $Pfx) { $Pfx = Join-Path $Root 'codesign\DHU-Ops-CodeSign.pfx' }
if (-not $Password) {
    $pf = Join-Path $Root 'codesign\password.txt'
    if (Test-Path $pf) { $Password = (Get-Content $pf -Raw -Encoding UTF8).Trim() }
}

if (-not (Test-Path $Pfx)) {
    Write-Host ('[签名] 未找到证书 ' + $Pfx + '，跳过签名（可先运行 tools\make_codesign_cert.ps1）')
    exit 0
}

$sec = ConvertTo-SecureString -String $Password -Force -AsPlainText
$cert = Import-PfxCertificate -FilePath $Pfx -CertStoreLocation 'Cert:\CurrentUser\My' -Password $sec
$thumb = $cert.Thumbprint
Write-Host ('[签名] 使用证书：' + $cert.Subject + ' / ' + $thumb)

$fail = 0
foreach ($f in $Files) {
    if (-not (Test-Path $f)) { Write-Host ('[签名] 跳过不存在的文件：' + $f); continue }
    $ok = $false
    try {
        Set-AuthenticodeSignature -FilePath $f -Certificate $cert -HashAlgorithm SHA256 -TimestampServer $TimestampServer | Out-Null
        $ok = $true
    } catch {
        try {
            Set-AuthenticodeSignature -FilePath $f -Certificate $cert -HashAlgorithm SHA256 | Out-Null
            $ok = $true
        } catch {
            Write-Host ('[签名] 失败：' + $f + ' -> ' + $_.Exception.Message)
        }
    }
    if ($ok) {
        $sig = Get-AuthenticodeSignature -FilePath $f
        Write-Host ('[签名] 完成：' + (Split-Path -Leaf $f) + ' / ' + $sig.Status)
    } else {
        $fail++
    }
}

try { Remove-Item ('Cert:\CurrentUser\My\' + $thumb) -Force -ErrorAction SilentlyContinue } catch {}
if ($fail -gt 0) { exit 1 }
exit 0
