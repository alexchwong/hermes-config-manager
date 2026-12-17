# Windows-side WSL integration for the local desktop workflow.
[CmdletBinding(SupportsShouldProcess, ConfirmImpact='Medium', DefaultParameterSetName='Setup')]
param(
    [Parameter(ParameterSetName='Setup', Mandatory)][switch]$Setup,
    [Parameter(ParameterSetName='Run', Mandatory)][switch]$Run,
    [Parameter(ParameterSetName='Uninstall', Mandatory)][switch]$Uninstall,
    [Parameter(ParameterSetName='InstallLlmster', Mandatory)][switch]$InstallLlmster,
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')][string]$Distro,
    [Parameter(ParameterSetName='Setup')][ValidateSet('windows-lmstudio','windows-llmster')][string]$ModelSource,
    [Parameter(ParameterSetName='Setup')][ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}$')][string]$Model,
    [Parameter(ParameterSetName='Setup')][ValidateRange(1,262144)][int]$Context = 2048,
    [Parameter(ParameterSetName='Setup')][ValidateSet('off','max')][string]$Gpu = 'off'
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
$modelRecord = Join-Path $state "model-$Distro.json"
$ownedModelRecord = Join-Path $state "model-listener-$Distro.json"
$lms = Join-Path $env:USERPROFILE '.lmstudio\bin\lms.exe'

function Read-ModelSettings {
    if (-not (Test-Path -LiteralPath $modelRecord)) { return $null }
    $selected = Get-Content -Raw -LiteralPath $modelRecord | ConvertFrom-Json
    if ($selected.source -notin @('windows-lmstudio', 'windows-llmster') -or
        $selected.model -notmatch '^[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}$' -or
        [int]$selected.context -lt 1 -or [int]$selected.context -gt 262144 -or
        $selected.gpu -notin @('off','max')) { throw 'Invalid Windows model settings.' }
    return $selected
}

function Get-ModelBindings {
    return @(Get-NetTCPConnection -State Listen -LocalPort 1234 -ErrorAction SilentlyContinue)
}

function Get-OwnedWindowsModel {
    if (-not (Test-Path -LiteralPath $ownedModelRecord -PathType Leaf)) { return $null }
    try {
        $ownerRecord = Get-Content -LiteralPath $ownedModelRecord -Raw | ConvertFrom-Json
        $bindings = @(Get-ModelBindings)
        if ($bindings.Count -ne 1 -or $bindings[0].LocalAddress -ne '127.0.0.1' -or
            $bindings[0].OwningProcess -ne [int]$ownerRecord.ProcessId) { return $null }
        $process = Get-Process -Id ([int]$ownerRecord.ProcessId) -ErrorAction Stop
        if ($process.StartTime.Ticks -ne [long]$ownerRecord.Started) { return $null }
        return $ownerRecord
    } catch { return $null }
}

function Stop-OwnedWindowsModel {
    if (-not (Get-OwnedWindowsModel)) { return }
    & $lms server stop | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'The managed Windows model server could not be stopped.' }
    if (Test-Path -LiteralPath $ownedModelRecord) { Remove-Item -LiteralPath $ownedModelRecord }
}

function Test-ModelEndpoint($selected) {
    $bindings = @(Get-ModelBindings)
    if ($bindings.Count -ne 1 -or $bindings[0].LocalAddress -ne '127.0.0.1') { return $false }
    try {
        $found = Invoke-RestMethod 'http://127.0.0.1:1234/v1/models' -TimeoutSec 3
        return @($found.data | Where-Object { $_.id -eq $selected.model }).Count -ge 1
    } catch { return $false }
}

function Start-WindowsModel($selected) {
    if (-not (Test-Path -LiteralPath $lms -PathType Leaf)) { throw 'Install the selected Windows source and its lms command first.' }
    if (Test-ModelEndpoint $selected) { return $null }
    if (@(Get-ModelBindings).Count) { throw 'Port 1234 is already used by another or unverified listener.' }
    if ($selected.source -eq 'windows-llmster') {
        & $lms daemon up | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'llmster could not start.' }
    }
    & $lms load $selected.model --identifier $selected.model --context-length $selected.context --gpu $selected.gpu --yes | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'The selected model could not load.' }
    & $lms server start --bind 127.0.0.1 --port 1234 | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'The model server could not bind to loopback.' }
    if (-not (Test-ModelEndpoint $selected)) {
        & $lms server stop | Out-Null
        throw 'The configured model and loopback listener could not be verified.'
    }
    $binding = @(Get-ModelBindings)[0]
    $process = Get-Process -Id $binding.OwningProcess -ErrorAction Stop
    @{ ProcessId = $process.Id; Started = $process.StartTime.Ticks } |
        ConvertTo-Json -Compress | Set-Content -LiteralPath $ownedModelRecord -Encoding UTF8
}

function Install-WindowsLlmster {
    if (Test-Path -LiteralPath $lms -PathType Leaf) {
        Write-Output "An lms command is already installed at $lms."
        return
    }
    $installerUrl = 'https://lmstudio.ai/install.ps1'
    if (-not $PSCmdlet.ShouldProcess($installerUrl, 'Download and run the official llmster installer as the current Windows user')) { return }
    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $bootstrap = @'
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
Invoke-RestMethod 'https://lmstudio.ai/install.ps1' | Invoke-Expression
'@
    & $powershell -NoProfile -NonInteractive -Command $bootstrap
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $lms -PathType Leaf)) {
        throw 'The official llmster installer did not complete or the vendor lms command could not be found.'
    }
    & $lms --help | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'The installed lms command did not respond.' }
    Write-Output 'The official llmster installer completed.'
}

function Save-WindowsModel {
    if (-not $ModelSource) { return }
    if (-not $Model) { throw 'Supply the chosen Windows model key with -Model.' }
    if ($ModelSource -eq 'windows-llmster' -and -not (Test-Path -LiteralPath $lms -PathType Leaf)) {
        Install-WindowsLlmster
    }
    if (-not $PSCmdlet.ShouldProcess($modelRecord, 'Record the Windows model, context and GPU setting for sign-in')) { return }
    if (-not (Test-Path -LiteralPath $lms -PathType Leaf)) { throw 'Install LM Studio and its lms command first.' }
    @{ source = $ModelSource; model = $Model; context = $Context; gpu = $Gpu } |
        ConvertTo-Json -Compress | Set-Content -Encoding UTF8 -LiteralPath $modelRecord
    if ($PSCmdlet.ShouldProcess("127.0.0.1:1234", 'Start the selected Windows source now')) {
        Start-WindowsModel (Read-ModelSettings) | Out-Null
    }
}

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
    $programs = Join-Path $env:LOCALAPPDATA 'Programs'
    $runtime = Join-Path $env:USERPROFILE '.lmstudio\llmster'
    $status.apps = @{
        studio = @("$programs\LM Studio\LM Studio.exe", "$env:ProgramFiles\LM Studio\LM Studio.exe" |
            Where-Object { Test-Path -LiteralPath $_ -PathType Leaf })
        windesktop = @("$programs\Hermes\Hermes.exe", "$programs\Hermes Desktop\Hermes Desktop.exe",
            "$env:ProgramFiles\Hermes\Hermes.exe" | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf })
        winllm = @(Get-ChildItem -Path "$runtime\llmster.exe","$runtime\*\llmster.exe","$runtime\*\*\llmster.exe" -File -ErrorAction SilentlyContinue |
            ForEach-Object { $_.FullName })
        helper = @($link | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf })
    }
    $activeModel = Read-ModelSettings
    if ($activeModel) {
        $bindings = @(Get-ModelBindings)
        $status.source = $activeModel.source
        $status.sourceBinding = if ($bindings.Count -eq 1 -and $bindings[0].LocalAddress -eq '127.0.0.1') {
            'loopback'
        } elseif ($bindings.Count) { 'unverified' } else { 'stopped' }
    }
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

if ($Setup -or $InstallLlmster) {
    $windows = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
    if ($windows.InstallationType -ne 'Client' -or [int]$windows.CurrentBuildNumber -lt 22621) {
        throw 'Hermes Config Manager requires Windows 11 version 22H2 or later.'
    }
}

if ($InstallLlmster) {
    Install-WindowsLlmster
} elseif ($Setup) {
    if (-not (Test-Path -LiteralPath $wsl -PathType Leaf)) {
        throw 'WSL is unavailable. Install WSL and an Ubuntu 24.04 or later distro before setup.'
    }
    if (Test-Path -LiteralPath $record) {
        $saved = Get-Content -LiteralPath $record -Raw | ConvertFrom-Json
        if ((Get-Digest $config) -ne $saved.installedHash) { throw '.wslconfig changed since setup. Review it before continuing.' }
        if ($PSCmdlet.ShouldProcess($Distro, 'Refresh WSL status')) { Send-Status 'mirrored' }
        Ensure-DesktopKey
        Save-WindowsModel
        Write-Output 'WSL setup is already recorded for this distro.'
        return
    }
    if (Test-Path -LiteralPath $link) { throw 'The Startup shortcut already exists outside this installation record.' }
    $original = if (Test-Path -LiteralPath $config) { [IO.File]::ReadAllText($config, $utf8) } else { '' }
    $replacement = Merge-Mirrored $original
    if (-not $PSCmdlet.ShouldProcess("$config, $link, $record and the status file in $Distro",
                                    'Back up configuration, set mirrored networking, register WSL startup and record status')) {
        if ($WhatIfPreference) { Ensure-DesktopKey; Save-WindowsModel }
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
    Save-WindowsModel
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
    $selected = Read-ModelSettings
    $encodedKeep = [Convert]::ToBase64String($utf8.GetBytes($keep))
    $keepJob = Start-Job -ArgumentList $wsl, $Distro, $encodedKeep -ScriptBlock {
        param($exe, $distroName, $program)
        & $exe -d $distroName --exec python3 -c 'import base64,sys;sys.argv.pop(0);exec(base64.b64decode(sys.argv[0]))' $program
    }
    try {
        if ($selected) { Start-WindowsModel $selected }
        $failures = 0
        while ($keepJob.State -in @('NotStarted','Running') -and (Test-Path -LiteralPath $record)) {
            Send-Status $mode
            Start-Sleep -Seconds 30
            if (-not $selected -or -not (Test-Path -LiteralPath $modelRecord) -or -not (Test-Path -LiteralPath $record)) { continue }
            if (Test-ModelEndpoint $selected) { $failures = 0 } else { $failures++ }
            if ($failures -ge 3) {
                $failures = 0
                try {
                    Stop-OwnedWindowsModel
                    if (-not @(Get-ModelBindings).Count) { Start-WindowsModel $selected }
                } catch { Write-Warning 'The Windows model watchdog could not re-establish the endpoint.' }
            }
        }
        if ((Test-Path -LiteralPath $record) -and $keepJob.State -in @('Completed','Failed','Stopped')) {
            throw 'The WSL keep-running process ended. Inspect Windows Subsystem for Linux before retrying.'
        }
    } finally {
        Remove-Job -Job $keepJob -Force
    }
} elseif ($Uninstall) {
    if (-not (Test-Path -LiteralPath $record)) { return }
    $saved = Get-Content -LiteralPath $record -Raw | ConvertFrom-Json
    if ((Get-Digest $config) -ne $saved.installedHash) { throw '.wslconfig changed since setup. Selectively restore it before removing this record.' }
    if (-not $PSCmdlet.ShouldProcess("$config and $link", 'Restore the original WSL configuration and remove the managed Startup shortcut')) { return }
    Stop-OwnedWindowsModel
    if (Test-Path -LiteralPath $modelRecord) { Remove-Item -LiteralPath $modelRecord }
    $clear = 'import os,pathlib; p=pathlib.Path(os.environ.get("XDG_STATE_HOME") or pathlib.Path.home()/".local/state")/"hermes-config-manager"; (p/"windows-status.json").unlink(missing_ok=True)'
    Invoke-WslPython $clear
    if ($LASTEXITCODE -ne 0) { throw 'The distro refused cleanup. The setup record was preserved.' }
    if ($saved.original) {
        Copy-Item -LiteralPath $backup -Destination $config -Force
    } else {
        Remove-Item -LiteralPath $config
    }
    if (Test-Path -LiteralPath $link) { Remove-Item -LiteralPath $link }
    if (Test-Path -LiteralPath $ownedModelRecord) { Remove-Item -LiteralPath $ownedModelRecord }
    Remove-Item -LiteralPath $record
    Invoke-WslPython $clear
    if ($LASTEXITCODE -ne 0) { throw 'Windows setup was removed. The distro refused the final status-file cleanup.' }
    Write-Output 'Restart WSL from Windows to apply the restored configuration.'
}
