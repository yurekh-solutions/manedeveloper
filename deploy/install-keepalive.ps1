# Registers a five-minute keep-alive for the desk, so the instance on Render
# does not fall asleep while this computer is on.
#
#   powershell -ExecutionPolicy Bypass -File deploy\install-keepalive.ps1
#
# To take it away again:
#   Unregister-ScheduledTask -TaskName "Mane desk keep-alive" -Confirm:$false

$here   = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $here "keepalive.vbs"

$action   = New-ScheduledTaskAction -Execute "wscript.exe" -Argument ('//B "{0}"' -f $script)
$trigger  = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
                -RepetitionInterval (New-TimeSpan -Minutes 5)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
                -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
                -ExecutionTimeLimit (New-TimeSpan -Minutes 2)

Register-ScheduledTask -TaskName "Mane desk keep-alive" -Action $action `
    -Trigger $trigger -Settings $settings -Description `
    "Pings the Mane Developers desk every five minutes so it stays awake." -Force

Get-ScheduledTask -TaskName "Mane desk keep-alive" | Select-Object TaskName, State
