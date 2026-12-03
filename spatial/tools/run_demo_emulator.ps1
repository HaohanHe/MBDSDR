# 清场 → 起 PICO 模拟器 → 等 boot → 装 APK → 启动沉浸天球 → 拉截图/logcat。
# 崩溃时保留模拟器日志，便于复现，不靠反复重启糊过去。
param(
    [string]$Avd = 'Pico_6_2',
    [int]$BootTimeoutSec = 240,
    [string]$Apk = 'D:\pobi\MBDSDR\spatial\app\build\outputs\apk\debug\app-debug.apk'
)
$ErrorActionPreference = 'Continue'

$EmuRoot = 'C:\Users\北的矿\.pico\6.2\emulator'
$Adb = Join-Path $EmuRoot 'system-images\platform-tools\adb.exe'
$AvdRoot = 'C:\Users\北的矿\.pico\avd'
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$RunDir = "D:\pobi\MBDSDR\spatial\build-harness\$Stamp"
New-Item -ItemType Directory -Force -Path $RunDir | Out-Null

function Save-Evidence {
    # 上一次模拟器崩溃/退出的证据：QEMU guest 日志 + PICO CLI 日志，原样拷贝。
    $qemu = Get-ChildItem 'C:\tmp\AndroidEmulator\qemu-log' -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($qemu) { Copy-Item $qemu.FullName (Join-Path $RunDir "prev-$($qemu.Name)") -Force }
    Get-ChildItem 'C:\Users\北的矿\.pico\logs' -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 2 |
        ForEach-Object { Copy-Item $_.FullName (Join-Path $RunDir "prev-$($_.Name)") -Force }
}

Save-Evidence

Write-Host '[1/6] 清理残留模拟器进程与 adb 状态'
Get-Process emulator, qemu-system-x86_64, emulator-eventTracker -ErrorAction SilentlyContinue |
    Stop-Process -Force -ErrorAction SilentlyContinue
& $Adb kill-server 2>&1 | Out-Null
Remove-Item (Join-Path $AvdRoot "$Avd.avd\multiinstance.lock") -Force -ErrorAction SilentlyContinue

$env:ANDROID_HOME = Join-Path $EmuRoot 'system-images'
$env:ANDROID_SDK_ROOT = $env:ANDROID_HOME
$env:ANDROID_AVD_HOME = $AvdRoot

Write-Host "[2/6] 启动 AVD $Avd（日志：$RunDir）"
$out = Join-Path $RunDir 'emulator.out.log'
$err = Join-Path $RunDir 'emulator.err.log'
$proc = Start-Process -FilePath (Join-Path $EmuRoot 'emulator.exe') `
    -ArgumentList @('-avd', $Avd, '-gpu', 'angle_indirect', '-no-snapshot',
                    '-no-audio', '-no-boot-anim') `
    -WorkingDirectory $EmuRoot -RedirectStandardOutput $out -RedirectStandardError $err -PassThru
Write-Host "PID=$($proc.Id)"

Write-Host "[3/6] 等待 sys.boot_completed=1（最多 $BootTimeoutSec s）"
& $Adb start-server 2>&1 | Out-Null
$deadline = (Get-Date).AddSeconds($BootTimeoutSec)
$booted = $false
while ((Get-Date) -lt $deadline) {
    $v = (& $Adb -s emulator-5554 shell getprop sys.boot_completed 2>$null | Out-String).Trim()
    if ($v -eq '1') { $booted = $true; break }
    if ($proc.HasExited) { break }
    Start-Sleep -Seconds 3
}

if (-not $booted) {
    $exitCode = if ($proc.HasExited) { $proc.ExitCode } else { 'still-running' }
    Write-Host "未启动：boot_completed!=1，进程状态=$exitCode"
    Write-Host "证据：$RunDir\emulator.err.log（含 QEMU/WHPX/gfxstream 报错）"
    Get-Content $err -Tail 25 -ErrorAction SilentlyContinue
    if (-not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
    exit 2
}

Write-Host '[4/6] 安装 APK'
if (-not (Test-Path $Apk)) { throw "APK 不存在：$Apk" }
& $Adb install -r $Apk
& $Adb logcat -c

Write-Host '[5/6] 启动唯一入口（activity-alias → ImmersiveActivity，Mixed 透视天球）'
& $Adb shell am start -a android.intent.action.MAIN -c android.intent.category.LAUNCHER `
    -n com.mbdsdr.spatial/.SkyDemoLauncher

Start-Sleep -Seconds 6
Write-Host '[6/6] 截图并拉 logcat'
& $Adb shell screencap -p /sdcard/mbdsdr.png 2>&1 | Out-Null
& $Adb pull /sdcard/mbdsdr.png (Join-Path $RunDir 'mbdsdr.png') 2>&1 | Out-Null
& $Adb logcat -d -v time > (Join-Path $RunDir 'logcat.txt')
$hits = Select-String -Path (Join-Path $RunDir 'logcat.txt') `
    -Pattern 'FATAL EXCEPTION|ANR in|gfxstream|ResetStatus|SIGABRT|com\.mbdsdr\.spatial.*(crash|died)' `
    -ErrorAction SilentlyContinue
if ($hits) { $hits | Select-Object -First 20 } else { Write-Host 'logcat 未见 crash/ANR/gfxstream 关键字' }
Write-Host "完成：$RunDir"
