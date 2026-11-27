# 生成自签名代码签名证书（仅本机/内网使用）
# 用法：powershell -ExecutionPolicy Bypass -File tools\make_codesign_cert.ps1
# 产物：codesign\DHU-Ops-CodeSign.pfx（含私钥，勿外发）、.cer（给客户导入信任）
param(
    [string]$Subject = 'CN=DHU-Ops Code Signing, O=DHU, C=CN',
    [string]$Password = 'dhu-ops-sign-2026'
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$OutDir = Join-Path $Root 'codesign'
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

$pfx = Join-Path $OutDir 'DHU-Ops-CodeSign.pfx'
$cer = Join-Path $OutDir 'DHU-Ops-CodeSign.cer'

$cert = New-SelfSignedCertificate `
    -Type CodeSigningCert `
    -Subject $Subject `
    -CertStoreLocation 'Cert:\CurrentUser\My' `
    -KeyExportPolicy Exportable `
    -KeyUsage DigitalSignature `
    -NotAfter (Get-Date).AddYears(10)

$pwd = ConvertTo-SecureString -String $Password -Force -AsPlainText
Export-PfxCertificate -Cert $cert -FilePath $pfx -Password $pwd | Out-Null
Export-Certificate -Cert $cert -FilePath $cer | Out-Null
[System.IO.File]::WriteAllText((Join-Path $OutDir 'password.txt'), $Password, (New-Object System.Text.UTF8Encoding($false)))
Remove-Item ("Cert:\CurrentUser\My\" + $cert.Thumbprint) -Force

Write-Host ('[证书] 已生成：' + $pfx)
Write-Host ('[证书] 公钥证书：' + $cer)
Write-Host ('[证书] 指纹：' + $cert.Thumbprint)
Write-Host '[提示] 分发安装包时把 .cer 一并给客户，安装到「受信任的根证书颁发机构」后签名才会显示为可信。'
