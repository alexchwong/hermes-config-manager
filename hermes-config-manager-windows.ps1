# Windows-side WSL integration for the local desktop workflow.
[CmdletBinding(SupportsShouldProcess, ConfirmImpact='Medium', DefaultParameterSetName='Setup')]
param(
    [Parameter(ParameterSetName='Setup', Mandatory)][switch]$Setup,
    [Parameter(ParameterSetName='Run', Mandatory)][switch]$Run,
    [Parameter(ParameterSetName='Uninstall', Mandatory)][switch]$Uninstall,
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')][string]$Distro
)
$ErrorActionPreference = 'Stop'
$wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
$config = Join-Path $env:USERPROFILE '.wslconfig'
$state = Join-Path $env:LOCALAPPDATA 'hermes-config-manager'
$record = Join-Path $state "wsl-$Distro.json"
$backup = Join-Path $state "wsl-$Distro.original"
$startup = [Environment]::GetFolderPath('Startup')
$link = Join-Path $startup "HermesConfigManager-$Distro.lnk"
$utf8 = [Text.UTF8Encoding]::new($false, $true)
$desktopKey = Join-Path $env:USERPROFILE '.ssh\id_ed25519_hermes'

function Merge-Mirrored([string]$content) {
    $newline = if ($content.Contains("`r`n")) { "`r`n" } else { "`n" }
    $lines = [Collections.Generic.List[string]]::new()
    foreach ($line in ($content -split '\r?\n')) { $lines.Add($line) }
    $start = -1
    $end = $lines.Count
    $entry = -1
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match '^\s*\[([^\]]+)\]\s*(?:[;#].*)?$') {
            if ($Matches[1].Trim() -ieq 'wsl2') {
                if ($start -ge 0) { throw 'Duplicate [wsl2] section.' }
                $start = $i
            } elseif ($start -ge 0 -and $end -eq $lines.Count) {
                $end = $i
            }
        } elseif ($start -ge 0 -and $end -eq $lines.Count -and $lines[$i] -match '^\s*networkingMode\s*=') {
            if ($entry -ge 0) { throw 'Duplicate networkingMode key.' }
            $entry = $i
        }
    }
    if ($entry -ge 0) {
        $lines[$entry] = [regex]::Replace($lines[$entry], '^(\s*networkingMode\s*=\s*)[^;#]*?(\s*(?:[;#].*)?)$', '${1}mirrored${2}', 'IgnoreCase')
    } elseif ($start -ge 0) {
        $lines.Insert($end, 'networkingMode=mirrored')
    } else {
        if ($lines.Count -gt 0 -and $lines[$lines.Count - 1] -ne '') { $lines.Add('') }
        $lines.Add('[wsl2]')
        $lines.Add('networkingMode=mirrored')
        $lines.Add('')
    }
    return ($lines -join $newline)
}

function Get-Digest([string]$file) {
    if (Test-Path -LiteralPath $file) { return (Get-FileHash -Algorithm SHA256 -LiteralPath $file).Hash }
    return $null
}

function Invoke-WslPython([string]$source, [string[]]$arguments = @()) {
    $program = [Convert]::ToBase64String($utf8.GetBytes($source))
    & $wsl -d $Distro --exec python3 -c 'import base64,sys;sys.argv.pop(0);exec(base64.b64decode(sys.argv[0]))' $program @arguments
}

function Send-Status([string]$configured) {
    $status = @{ schema = 1; distro = $Distro; configuredMode = $configured
                 recordedAt = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
                 observedMode = $null }
    $encoded = [Convert]::ToBase64String($utf8.GetBytes(($status | ConvertTo-Json -Compress)))
    $writer = 'import base64,os,pathlib,stat,sys,tempfile; p=pathlib.Path(os.environ.get("XDG_STATE_HOME") or pathlib.Path.home()/".local/state")/"hermes-config-manager"; p.mkdir(mode=0o700,parents=True,exist_ok=True); s=p.lstat(); assert stat.S_ISDIR(s.st_mode) and s.st_uid==os.getuid() and stat.S_IMODE(s.st_mode)==0o700; f=tempfile.NamedTemporaryFile(dir=p,delete=False); f.write(base64.b64decode(sys.argv[1])); f.close(); os.replace(f.name,p/"windows-status.json")'
    Invoke-WslPython $writer @($encoded)
    if ($LASTEXITCODE -ne 0) { throw 'The distro refused the private status file.' }
}

function Ensure-DesktopKey {
    $publicKey = "$desktopKey.pub"
    if ([bool](Test-Path -LiteralPath $desktopKey) -ne [bool](Test-Path -LiteralPath $publicKey)) {
        throw 'The Desktop key pair is incomplete. Resolve it before setup.'
    }
    if (-not (Test-Path -LiteralPath $desktopKey)) {
        if (-not $PSCmdlet.ShouldProcess($desktopKey, 'Generate the local Windows Desktop Ed25519 key pair')) {
            if ($WhatIfPreference) { [void]$PSCmdlet.ShouldProcess('Windows clipboard', 'Copy the Desktop public key') }
            return
        }
        $keygen = Get-Command ssh-keygen.exe -ErrorAction Stop
        New-Item -ItemType Directory -Path (Split-Path -Parent $desktopKey) -Force | Out-Null
        & $keygen.Source -q -t ed25519 -f $desktopKey
        if ($LASTEXITCODE -ne 0) { throw 'Ed25519 key creation failed.' }
    }
    $public = Get-Content -LiteralPath $publicKey -Raw
    if ($public -notmatch '^ssh-ed25519\s+[A-Za-z0-9+/=]+(?:\s+[^\r\n]+)?\s*$') {
        throw 'The public key file is not a single Ed25519 key.'
    }
    if ($PSCmdlet.ShouldProcess('Windows clipboard', 'Copy the Desktop public key')) {
        Set-Clipboard -Value $public.Trim()
        Write-Output "Copied the public key. Paste it into the Windows Desktop connection section. Private key path: $desktopKey"
    }
}

if ($Setup) {
    $windows = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
    if ($windows.InstallationType -ne 'Client' -or [int]$windows.CurrentBuildNumber -lt 22621) {
        throw 'Mirrored networking requires Windows 11 version 22H2 or later.'
    }
    if (-not (Test-Path -LiteralPath $wsl -PathType Leaf)) {
        throw 'WSL is unavailable. Install WSL and an Ubuntu 24.04 or later distro before setup.'
    }
    if (Test-Path -LiteralPath $record) {
        $saved = Get-Content -LiteralPath $record -Raw | ConvertFrom-Json
        if ((Get-Digest $config) -ne $saved.installedHash) { throw '.wslconfig changed since setup. Review it before continuing.' }
        if ($PSCmdlet.ShouldProcess($Distro, 'Refresh WSL status')) { Send-Status 'mirrored' }
        Ensure-DesktopKey
        Write-Output 'WSL setup is already recorded for this distro.'
        return
    }
    if (Test-Path -LiteralPath $link) { throw 'The Startup shortcut already exists outside this installation record.' }
    $original = if (Test-Path -LiteralPath $config) { [IO.File]::ReadAllText($config, $utf8) } else { '' }
    $replacement = Merge-Mirrored $original
    if (-not $PSCmdlet.ShouldProcess("$config, $link, $record and the status file in $Distro",
                                    'Back up configuration, set mirrored networking, register WSL startup and record status')) {
        if ($WhatIfPreference) { Ensure-DesktopKey }
        return
    }
    New-Item -ItemType Directory -Path $state -Force | Out-Null
    $hadOriginal = Test-Path -LiteralPath $config
    if ($hadOriginal) { Copy-Item -LiteralPath $config -Destination $backup }
    [IO.File]::WriteAllText($config, $replacement, $utf8)
    @{ installedHash = (Get-Digest $config); original = $hadOriginal } |
        ConvertTo-Json | Set-Content -Encoding UTF8 -LiteralPath $record
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($link)
    $shortcut.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
    $shortcut.Arguments = "-NoProfile -WindowStyle Hidden -File `"$PSCommandPath`" -Run -Distro $Distro"
    $shortcut.Save()
    Send-Status 'mirrored'
    Ensure-DesktopKey
    Write-Output 'Restart WSL from Windows to apply mirrored networking. The recorded mode is configured state.'
} elseif ($Run) {
    if (-not (Test-Path -LiteralPath $record)) { throw 'Complete WSL setup before starting this distro.' }
    $saved = Get-Content -LiteralPath $record -Raw | ConvertFrom-Json
    $mode = if ((Get-Digest $config) -eq $saved.installedHash) { 'mirrored' } else { 'unknown' }
    Send-Status $mode
    $keep = @'
import fcntl
import os
import pathlib
import time
path = pathlib.Path(os.environ.get("XDG_STATE_HOME") or pathlib.Path.home() / ".local/state") / "hermes-config-manager"
with (path / "windows-lifetime.lock").open("a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    while (path / "windows-status.json").is_file():
        time.sleep(3)
'@
    Invoke-WslPython $keep
    if ($LASTEXITCODE -ne 0) { throw 'The WSL keep-running process could not start.' }
} elseif ($Uninstall) {
    if (-not (Test-Path -LiteralPath $record)) { return }
    $saved = Get-Content -LiteralPath $record -Raw | ConvertFrom-Json
    if ((Get-Digest $config) -ne $saved.installedHash) { throw '.wslconfig changed since setup. Selectively restore it before removing this record.' }
    if (-not $PSCmdlet.ShouldProcess("$config and $link", 'Restore the original WSL configuration and remove the managed Startup shortcut')) { return }
    $clear = 'import os,pathlib; p=pathlib.Path(os.environ.get("XDG_STATE_HOME") or pathlib.Path.home()/".local/state")/"hermes-config-manager"; (p/"windows-status.json").unlink(missing_ok=True)'
    Invoke-WslPython $clear
    if ($LASTEXITCODE -ne 0) { throw 'The distro refused cleanup. The setup record was preserved.' }
    if ($saved.original) {
        Copy-Item -LiteralPath $backup -Destination $config -Force
    } else {
        Remove-Item -LiteralPath $config
    }
    if (Test-Path -LiteralPath $link) { Remove-Item -LiteralPath $link }
    Remove-Item -LiteralPath $record
    Write-Output 'Restart WSL from Windows to apply the restored configuration.'
}
