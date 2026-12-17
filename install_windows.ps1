<#
.SYNOPSIS
    Silent Windows installer for Muse Discord Rich Presence.

.DESCRIPTION
    Installs pypresence & psutil, ensures ~/.muse-rpc.json has your Discord
    Application ID, and registers muse_rpc.py to run silently in the background
    at login via pythonw.exe (no cmd.exe or PowerShell window).
    Uses a Scheduled Task when running as Administrator, or a Startup folder
    shortcut (.lnk) when running non-elevated.

.PARAMETER ClientId
    Optional custom Discord Application ID. Leave blank to use the built-in
    public "Muse AI" Discord RPC application (zero Developer Portal setup).

.PARAMETER Uninstall
    Stops running muse_rpc.py instances and removes the Scheduled Task / Startup shortcut.
#>
param(
    [string]$ClientId = "",
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$TaskName = "MuseDiscordRPC"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ScriptPath = Join-Path $RepoDir "muse_rpc.py"
$StartupDir = [Environment]::GetFolderPath("Startup")
$ShortcutPath = Join-Path $StartupDir "$TaskName.lnk"
$ConfigPath = Join-Path $HOME ".muse-rpc.json"

function Stop-ExistingMuseRpc {
    Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe' OR Name = 'python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine -match "muse_rpc\.py|muse_activity\.py" } |
        ForEach-Object {
            Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        }
}

if ($Uninstall) {
    Stop-ExistingMuseRpc
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    if (Test-Path $ShortcutPath) {
        Remove-Item $ShortcutPath -Force
    }
    Write-Host "Uninstalled $TaskName and stopped running background process."
    exit 0
}

$PythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $PythonCmd) {
    throw "Python 3.9+ not found on PATH. Install Python from https://www.python.org/downloads/ first."
}
$PythonExe = $PythonCmd.Source
$PythonDir = Split-Path -Parent $PythonExe
$PythonwExe = Join-Path $PythonDir "pythonw.exe"
if (-not (Test-Path $PythonwExe)) {
    $PythonwCmd = Get-Command pythonw -ErrorAction SilentlyContinue
    if ($PythonwCmd) {
        $PythonwExe = $PythonwCmd.Source
    } else {
        throw "pythonw.exe not found next to $PythonExe."
    }
}

Write-Host "Installing Python dependencies (pypresence, psutil)..."
& $PythonExe -m pip install --quiet --upgrade pypresence psutil

$Config = @{}
if (Test-Path $ConfigPath) {
    try {
        $Parsed = Get-Content $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach ($Prop in $Parsed.PSObject.Properties) {
            $Config[$Prop.Name] = $Prop.Value
        }
    } catch {
        Write-Warning "Could not parse existing $ConfigPath; creating a fresh config."
    }
}

if (-not $ClientId) {
    $ClientId = $env:DISCORD_MUSE_CLIENT_ID
}
if ($ClientId -and $ClientId -ne "YOUR_APPLICATION_ID_HERE") {
    $Config["client_id"] = $ClientId
    $JsonOut = $Config | ConvertTo-Json -Depth 5
    [System.IO.File]::WriteAllText($ConfigPath, $JsonOut + "`n", [System.Text.UTF8Encoding]::new($false))
    Write-Host "Saved custom client_id to $ConfigPath"
} else {
    Write-Host "Using built-in 'Muse AI' Discord Application ID (no Developer Portal setup needed)."
}

Stop-ExistingMuseRpc

$IsAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)

$RegisteredTask = $false
if ($IsAdmin) {
    try {
        $Action = New-ScheduledTaskAction -Execute $PythonwExe -Argument "`"$ScriptPath`"" -WorkingDirectory $RepoDir
        $Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
        $Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
        Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null
        if (Test-Path $ShortcutPath) {
            Remove-Item $ShortcutPath -Force -ErrorAction SilentlyContinue
        }
        Start-ScheduledTask -TaskName $TaskName
        $RegisteredTask = $true
        Write-Host "Registered and started Scheduled Task '$TaskName' via pythonw.exe."
    } catch {
        Write-Warning "Scheduled Task registration failed ($($_.Exception.Message)); falling back to Startup shortcut."
    }
}

if (-not $RegisteredTask) {
    $WshShell = New-Object -ComObject WScript.Shell
    $Shortcut = $WshShell.CreateShortcut($ShortcutPath)
    $Shortcut.TargetPath = $PythonwExe
    $Shortcut.Arguments = "`"$ScriptPath`""
    $Shortcut.WorkingDirectory = $RepoDir
    $Shortcut.WindowStyle = 7
    $Shortcut.Description = "Muse AI Discord Rich Presence"
    $Shortcut.Save()
    Start-Process -FilePath $PythonwExe -ArgumentList "`"$ScriptPath`"" -WorkingDirectory $RepoDir
    Write-Host "Created Startup shortcut '$ShortcutPath' and launched muse_rpc.py silently via pythonw.exe."
}
