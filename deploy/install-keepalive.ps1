# Registers a five-minute keep-alive for the desk, so the instance on Render
# does not fall asleep while this computer is on.
#
#   powershell -ExecutionPolicy Bypass -File deploy\install-keepalive.ps1
#
# No script file is involved — antivirus software deletes .vbs files on sight —
# and curl.exe does the work, so no window ever opens on screen. It runs as the
# machine account when that is allowed, otherwise as you.
#
# To take it away again:
#   Unregister-ScheduledTask -TaskName "Mane desk keep-alive" -Confirm:$false

$url  = "https://manedeveloper.onrender.com/health"
$curl = Join-Path $env:SystemRoot "System32\curl.exe"
$note = "Pings the Mane Developers desk every five minutes so it stays awake."

$action   = New-ScheduledTaskAction -Execute $curl `
                -Argument ('-s -o NUL --max-time 30 ' + $url)
$trigger  = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
                -RepetitionInterval (New-TimeSpan -Minutes 5)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -Hidden `
                -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
                -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 2)
$machine  = New-ScheduledTaskPrincipal -UserId "SYSTEM" `
                -LogonType ServiceAccount -RunLevel Highest

try {
    Register-ScheduledTask -TaskName "Mane desk keep-alive" -Action $action `
        -Trigger $trigger -Settings $settings -Principal $machine `
        -Description $note -Force -ErrorAction Stop | Out-Null
    "registered to run as the machine account (no window at all)"
} catch {
    Register-ScheduledTask -TaskName "Mane desk keep-alive" -Action $action `
        -Trigger $trigger -Settings $settings -Description $note -Force | Out-Null
    "registered for the signed-in user"
}

# run it once now, then report what happened
Start-ScheduledTask -TaskName "Mane desk keep-alive"
Start-Sleep -Seconds 10
Get-ScheduledTaskInfo -TaskName "Mane desk keep-alive" |
    Select-Object TaskName, LastRunTime, LastTaskResult, NextRunTime | Format-List
