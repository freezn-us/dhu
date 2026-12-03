# DHU Ops - local regression runner
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\run_regression.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\run_regression.ps1 -WithUi
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\run_regression.ps1 -Full
# All tests use temp databases and temp ports; they never touch data\dhu_ops.db.
# -Full : 每日挂账确认 + 四需求 + B15 二次处理人下拉 + B16 统一分类 + B17 巡视楼栋 + B19 日志楼栋列 全量验收（7 基线 + 9 新增，含 7 个浏览器脚本）

param(
    [switch]$WithUi,
    [switch]$Full
)

$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$venvPy = Join-Path $root '.build-venv\Scripts\python.exe'
$python = if (Test-Path $venvPy) { $venvPy } else { 'python' }

Write-Host "Project : $root"
Write-Host "Python  : $python"
Write-Host ""

$tests = @(
    'tests\test_state_rev.py',
    'tests\test_state_perm.py',
    'tests\test_save_atomic.py',
    'tests\test_password_policy.py',
    'tests\test_report_patrol_link.py'
)
if ($Full) {
    $tests = @(
        'tests\test_state_rev.py',
        'tests\test_state_perm.py',
        'tests\test_save_atomic.py',
        'tests\test_password_policy.py',
        'tests\test_license_universal.py',
        'tests\test_daily_ack.py',
        'tests\test_daily_ack_ui.py',
        'tests\test_req4_owner.py',
        'tests\test_req4_parts.py',
        'tests\test_req4_ui.py',
        'tests\test_req4_parts_ui.py',
        'tests\test_req5_handler.py',
        'tests\test_req5_handler_ui.py',
        'tests\test_req6_logtype_ui.py',
        'tests\test_req7_patrol_building_ui.py',
        'tests\test_req8_building_ui.py',
        'tests\test_req9_fourfixes.py',
        'tests\test_req9_fourfixes_ui.py',
        'tests\test_req10_parts_detail_ui.py',
        'tests\test_req11_kb_pwd.py',
        'tests\test_req12_report_calibers.py',
        'tests\test_req13_log_all_edit.py',
        'tests\test_req14_ui_tweaks.py',
        'tests\test_req15_three_fixes.py',
        'tests\test_req16_launcher_gpu.py'
    )
}
if ($WithUi) { $tests += 'tests\ui_selftest.py' }

$failed = @()
foreach ($t in $tests) {
    Write-Host "=== $t ==="
    Push-Location $root
    & $python $t
    $code = $LASTEXITCODE
    Pop-Location
    if ($code -ne 0) {
        Write-Host "FAILED ($code): $t" -ForegroundColor Red
        $failed += $t
    } else {
        Write-Host "OK: $t" -ForegroundColor Green
    }
    Write-Host ""
}

if ($failed.Count -gt 0) {
    Write-Host "Regression FAILED: $($failed.Count)/$($tests.Count)" -ForegroundColor Red
    $failed | ForEach-Object { Write-Host "  - $_" }
    exit 1
}
Write-Host "Regression PASSED: $($tests.Count)/$($tests.Count)" -ForegroundColor Green
exit 0
