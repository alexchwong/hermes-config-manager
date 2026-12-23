# Windows-side WSL integration for the local desktop workflow.
[CmdletBinding(SupportsShouldProcess, ConfirmImpact='Medium', DefaultParameterSetName='Setup')]
param(
    [Parameter(ParameterSetName='Setup', Mandatory)][switch]$Setup,
    [Parameter(ParameterSetName='Run', Mandatory)][switch]$Run,
    [Parameter(ParameterSetName='Open', Mandatory)][switch]$Open,
    [Parameter(ParameterSetName='Uninstall', Mandatory)][switch]$Uninstall,
    [Parameter(ParameterSetName='InstallLlmster', Mandatory)][switch]$InstallLlmster,
    [Parameter(ParameterSetName='ManagedModel', Mandatory)][switch]$ManagedModel,
    [Parameter(ParameterSetName='Setup', Mandatory)][Parameter(ParameterSetName='Run', Mandatory)][Parameter(ParameterSetName='Open', Mandatory)]
    [Parameter(ParameterSetName='Uninstall', Mandatory)][Parameter(ParameterSetName='InstallLlmster', Mandatory)]
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')][string]$Distro,
    [Parameter(ParameterSetName='Setup')][Parameter(ParameterSetName='ManagedModel', Mandatory)]
    [ValidateSet('windows-lmstudio','windows-llmster')][string]$ModelSource,
    [Parameter(ParameterSetName='Setup')][ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}$')][string]$Model,
    [Parameter(ParameterSetName='Setup')][ValidateRange(1,262144)][int]$Context = 2048,
    [Parameter(ParameterSetName='Setup')][ValidateSet('off','max')][string]$Gpu = 'off',
    [Parameter(ParameterSetName='ManagedModel', Mandatory)][ValidatePattern('^[a-fA-F0-9]{64}$')][string]$ModelDigest,
    [Parameter(ParameterSetName='ManagedModel')][ValidateRange(1024,65535)][int]$RelayPort = 12431
)
$ErrorActionPreference = 'Stop'
function Get-ModelBindings {
    return @(Get-NetTCPConnection -State Listen -LocalPort 1234 -ErrorAction SilentlyContinue)
}

function Get-ManagedModelDigest([string]$path) {
    $hash = [Security.Cryptography.SHA256]::Create()
    $binary = [IO.File]::OpenRead($path)
    try {
        return [BitConverter]::ToString($hash.ComputeHash($binary)).Replace('-', '').ToLowerInvariant()
    } finally {
        $binary.Dispose()
        $hash.Dispose()
    }
}

function Get-ManagedModelIdentity([string]$source, [string]$digest) {
    $listeners = @(Get-ModelBindings)
    if ($listeners.Count -ne 1 -or $listeners[0].LocalAddress -ne '127.0.0.1') {
        throw 'The Windows model must own the only listener on port 1234 and bind to IPv4 loopback. Check Get-NetTCPConnection -LocalPort 1234 -State Listen in PowerShell. Close competing servers and bind the selected server to 127.0.0.1:1234.'
    }
    $process = Get-Process -Id $listeners[0].OwningProcess
    $name = if ($source -eq 'windows-lmstudio') { 'LM Studio.exe' } else { 'llmster.exe' }
    if (-not $process.Path -or [IO.Path]::GetFileName($process.Path) -ine $name -or
        (Get-ManagedModelDigest $process.Path) -ine $digest) {
        throw 'The approved Windows model executable could not be verified. Verify the installed model application and the process owning port 1234 before pairing again.'
    }
    $native = Get-CimInstance Win32_Process -Filter "ProcessId = $($process.Id)"
    $owner = Invoke-CimMethod -InputObject $native -MethodName GetOwnerSid
    if ($owner.ReturnValue -ne 0 -or $owner.Sid -ne [Security.Principal.WindowsIdentity]::GetCurrent().User.Value) {
        throw 'The model must run under the current Windows login. Restart the server under your normal Windows account without elevation.'
    }
    return @{ source = $source; pid = $process.Id; started = [string]$process.StartTime.ToUniversalTime().Ticks; sha256 = $digest.ToLowerInvariant() }
}

function Connect-ManagedModel($identity) {
    $client = [Net.Sockets.TcpClient]::new([Net.Sockets.AddressFamily]::InterNetwork)
    try {
        $client.Connect([Net.IPAddress]::Loopback, 1234)
        $port = $client.Client.LocalEndPoint.Port
        $binding = @(Get-NetTCPConnection -LocalPort 1234 -RemotePort $port -State Established -ErrorAction SilentlyContinue)
        $listeners = @(Get-ModelBindings)
        $process = Get-Process -Id $identity.pid
        if ($binding.Count -ne 1 -or $binding[0].LocalAddress -ne '127.0.0.1' -or
            $binding[0].RemoteAddress -ne '127.0.0.1' -or $binding[0].OwningProcess -ne $identity.pid -or
            $listeners.Count -ne 1 -or $listeners[0].LocalAddress -ne '127.0.0.1' -or
            $listeners[0].OwningProcess -ne $identity.pid -or
            [string]$process.StartTime.ToUniversalTime().Ticks -cne $identity.started) {
            throw 'The connected Windows socket is outside the approved model process. Verify the installed model application and the process owning port 1234 before pairing again.'
        }
        return $client
    } catch {
        $client.Dispose()
        throw
    }
}

function Read-ModelPairing([IO.Stream]$stream) {
    $buffer = [Collections.Generic.List[byte]]::new()
    while ($buffer.Count -lt 80) {
        $value = $stream.ReadByte()
        if ($value -eq 10) { return [Text.Encoding]::ASCII.GetString($buffer.ToArray()) }
        if ($value -lt 32 -or $value -gt 126) { break }
        $buffer.Add([byte]$value)
    }
    throw 'Invalid model pairing request. Restart pairing in HCM and the Windows companion using a fresh code.'
}

function Start-ManagedModelRelay([string]$source, [string]$digest, [int]$port) {
    $identity = Get-ManagedModelIdentity $source $digest
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $port)
    $listener.Server.ExclusiveAddressUse = $true
    $active = [Collections.Generic.List[object]]::new()
    $cert = $null
    try {
        $listener.Start(12)
        $cert = New-SelfSignedCertificate -DnsName localhost -CertStoreLocation 'Cert:\CurrentUser\My' -NotAfter (Get-Date).AddDays(1) -KeyExportPolicy NonExportable
        $sha256 = [Security.Cryptography.SHA256]::Create()
        $random = [Security.Cryptography.RandomNumberGenerator]::Create()
        try {
            $fingerprint = [BitConverter]::ToString($sha256.ComputeHash($cert.RawData)).Replace('-', '').ToLowerInvariant()
            $bytes = [byte[]]::new(32)
            $random.GetBytes($bytes)
            $key = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
        } finally {
            $sha256.Dispose()
            $random.Dispose()
        }
        Write-Output "Windows model relay bound to 127.0.0.1:$port for $source."
        Write-Output "Pairing code: $fingerprint.$key"
        $hello = [Text.Encoding]::ASCII.GetBytes(($identity | ConvertTo-Json -Compress) + [char]10)
        while ($true) {
            for ($i = $active.Count - 1; $i -ge 0; $i--) {
                $session = $active[$i]
                if ($session.upload.IsCompleted -or $session.download.IsCompleted -or $session.deadline -le [DateTime]::UtcNow) {
                    $session.model.Dispose()
                    $session.client.Dispose()
                    $session.tls.Dispose()
                    $active.RemoveAt($i)
                }
            }
            if (-not $listener.Pending()) { Start-Sleep -Milliseconds 30; continue }
            $client = $listener.AcceptTcpClient()
            if ($active.Count -ge 12) { $client.Dispose(); continue }
            $model = $null
            $tls = $null
            try {
                $client.ReceiveTimeout = 4000
                $client.SendTimeout = 4000
                $tls = [Net.Security.SslStream]::new($client.GetStream())
                $tls.AuthenticateAsServer($cert, $false, [Security.Authentication.SslProtocols]::Tls12, $false)
                if ((Read-ModelPairing $tls) -cne "HCM Windows Model 1 $key") { throw 'Model pairing refused. Restart pairing in HCM and the Windows companion using a fresh code.' }
                $model = Connect-ManagedModel $identity
                $tls.Write($hello, 0, $hello.Length)
                $tls.Flush()
                $remote = $model.GetStream()
                $active.Add(@{client=$client; model=$model; tls=$tls; upload=$tls.CopyToAsync($remote)
                        download=$remote.CopyToAsync($tls); deadline=[DateTime]::UtcNow.AddMinutes(8)})
            } catch {
                if ($model) { $model.Dispose() }
                $client.Dispose()
                if ($tls) { $tls.Dispose() }
            }
        }
    } finally {
        $listener.Stop()
        foreach ($session in $active) {
            $session.model.Dispose()
            $session.client.Dispose()
            $session.tls.Dispose()
        }
        if ($cert) { Remove-Item -LiteralPath "Cert:\CurrentUser\My\$($cert.Thumbprint)" }
    }
}


if ($ManagedModel) {
    if ($PSCmdlet.ShouldProcess("127.0.0.1:$RelayPort", "Start the paired $ModelSource relay")) {
        Start-ManagedModelRelay $ModelSource $ModelDigest $RelayPort
    }
    return
}

$wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
$config = Join-Path $env:USERPROFILE '.wslconfig'
$state = Join-Path $env:LOCALAPPDATA 'hermes-config-manager'
$record = Join-Path $state "wsl-$Distro.json"
$backup = Join-Path $state "wsl-$Distro.original"
$startup = [Environment]::GetFolderPath('Startup')
$link = Join-Path $startup "HermesConfigManager-$Distro.lnk"
$menu = Join-Path ([Environment]::GetFolderPath('Programs')) "Hermes Container Manager ($Distro).lnk"
$utf8 = [Text.UTF8Encoding]::new($false, $true)
$desktopKey = Join-Path $env:USERPROFILE '.ssh\id_ed25519_hermes'
$modelRecord = Join-Path $state "model-$Distro.json"
$ownedModelRecord = Join-Path $state "model-listener-$Distro.json"
$lms = Join-Path $env:USERPROFILE '.lmstudio\bin\lms.exe'

function Test-OwnedMenuShortcut($shortcut, [string]$distroName) {
    return ($shortcut.Description -ceq "HCM menu entry for $distroName" -and
        [IO.Path]::GetFileName($shortcut.TargetPath) -ieq 'powershell.exe' -and
        $shortcut.Arguments -cmatch " -Open -Distro $([regex]::Escape($distroName))$")
}

function Register-MenuShortcut {
    $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($menu)
    if ((Test-Path -LiteralPath $menu) -and -not (Test-OwnedMenuShortcut $shortcut $Distro)) {
        Write-Warning "A different Start menu shortcut uses this name and was kept: $menu"
        return
    }
    if (-not $PSCmdlet.ShouldProcess($menu, 'Add Hermes Container Manager to the Start menu')) { return }
    $shortcut.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
    $shortcut.Arguments = "-NoProfile -File `"$PSCommandPath`" -Open -Distro $Distro"
    $shortcut.Description = "HCM menu entry for $Distro"
    $shortcut.Save()
}

function Remove-MenuShortcut {
    if (-not (Test-Path -LiteralPath $menu)) { return }
    if (Test-OwnedMenuShortcut ((New-Object -ComObject WScript.Shell).CreateShortcut($menu)) $Distro) {
        Remove-Item -LiteralPath $menu
    }
}

function Test-SessionAddress([string]$line) {
    return $line -cmatch '^http://127\.0\.0\.1:[0-9]{1,5}/#[A-Za-z0-9_-]{43}$'
}

function Open-ConfigManager {
    # The private address travels only through this pipe. Standard input ends with this
    # console, which stops the server inside WSL when the owner closes the window.
    $bootstrap = @'
import os
import sys
path = os.path.expanduser("~/.local/share/hermes-config-manager/hermes-config-manager")
if not os.path.isfile(path):
    sys.exit("Hermes Container Manager is not installed in this distribution. Extract its ZIP to ~/.local/share/hermes-config-manager and try again.")
os.execv(path, [path, "--windows-session"])
'@
    $program = [Convert]::ToBase64String($utf8.GetBytes($bootstrap.Replace("`r`n", "`n")))
    $start = [Diagnostics.ProcessStartInfo]::new($wsl)
    $start.Arguments = "-d $Distro --exec python3 -c `"import base64,sys;sys.argv.pop(0);exec(base64.b64decode(sys.argv[0]))`" $program"
    $start.UseShellExecute = $false
    $start.RedirectStandardInput = $true
    $start.RedirectStandardOutput = $true
    Write-Output "Opening Hermes Container Manager in $Distro..."
    $session = [Diagnostics.Process]::Start($start)
    try {
        $address = $session.StandardOutput.ReadLine()
        if (-not (Test-SessionAddress $address)) {
            throw 'Hermes Container Manager did not start. Read the message above. Check that Ubuntu starts with wsl --list --verbose, then try again.'
        }
        try { Start-Process $address }
        catch { Write-Warning "The browser did not open. Open this private address yourself: $address" }
        Write-Output 'Keep this window open. Closing it ends the session.'
        while ($null -ne $session.StandardOutput.ReadLine()) { }
        $session.WaitForExit()
    } finally {
        $session.StandardInput.Close()
        if (-not $session.WaitForExit(5000)) { $session.Kill() }
        $session.Dispose()
    }
}

function Read-ModelSettings {
    if (-not (Test-Path -LiteralPath $modelRecord)) { return $null }
    $selected = Get-Content -Raw -LiteralPath $modelRecord | ConvertFrom-Json
    if ($selected.source -notin @('windows-lmstudio', 'windows-llmster') -or
        $selected.model -notmatch '^[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}$' -or
        [int]$selected.context -lt 1 -or [int]$selected.context -gt 262144 -or
        $selected.gpu -notin @('off','max')) { throw 'Invalid Windows model settings. Review the model key, context and GPU settings in Models and save again.' }
    return $selected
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
    if ($LASTEXITCODE -ne 0) { throw 'The managed Windows model server could not be stopped. Stop the server through its own controls and verify port 1234 is free.' }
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
    if (@(Get-ModelBindings).Count) { throw 'Port 1234 is already used by another or unverified listener. Check Get-NetTCPConnection -LocalPort 1234 -State Listen in PowerShell. Close competing servers and bind the selected server to 127.0.0.1:1234.' }
    if ($selected.source -eq 'windows-llmster') {
        & $lms daemon up | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'llmster could not start. Open a new PowerShell window and test lms --version. Repair the vendor installation if unavailable.' }
    }
    & $lms load $selected.model --identifier $selected.model --context-length $selected.context --gpu $selected.gpu --yes | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'The selected model could not load. Verify the downloaded model key and available RAM or GPU memory. Try a smaller context.' }
    & $lms server start --bind 127.0.0.1 --port 1234 | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'The model server could not bind to loopback. Check Get-NetTCPConnection -LocalPort 1234 -State Listen in PowerShell. Close competing servers and bind the selected server to 127.0.0.1:1234.' }
    if (-not (Test-ModelEndpoint $selected)) {
        & $lms server stop | Out-Null
        throw 'The configured model and loopback listener could not be verified. Check the loaded model and local API at 127.0.0.1:1234 before repeating the test.'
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
Write-Output 'Downloading the official llmster installer...'
$installer = Invoke-RestMethod 'https://lmstudio.ai/install.ps1'
Write-Output 'Running the llmster installer...'
$installer | Invoke-Expression
'@
    & $powershell -NoProfile -NonInteractive -Command $bootstrap
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $lms -PathType Leaf)) {
        throw 'The official llmster installer did not complete or the vendor lms command could not be found. Open a new PowerShell window and test lms --version. Repair the vendor installation if unavailable.'
    }
    Write-Output 'Checking the installed lms command...'
    & $lms --help | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'The installed lms command did not respond. Open a new PowerShell window and test lms --version. Repair the vendor installation if unavailable.' }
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
                if ($start -ge 0) { throw 'Duplicate [wsl2] section. Back up .wslconfig and keep one [wsl2] section with a single networkingMode entry.' }
                $start = $i
            } elseif ($start -ge 0 -and $end -eq $lines.Count) {
                $end = $i
            }
        } elseif ($start -ge 0 -and $end -eq $lines.Count -and $lines[$i] -match '^\s*networkingMode\s*=') {
            if ($entry -ge 0) { throw 'Duplicate networkingMode key. Back up .wslconfig and keep one [wsl2] section with a single networkingMode entry.' }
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
    if (Get-Command Get-AppxPackage -ErrorAction SilentlyContinue) {
        $packages = @(Get-AppxPackage -Name NousResearch.HermesBundled -ErrorAction SilentlyContinue
                      Get-AppxPackage -Name NousResearchInc.HermesAgent -ErrorAction SilentlyContinue)
        $status.desktopPackages = @($packages | Where-Object {
            $_.Name -in @('NousResearch.HermesBundled', 'NousResearchInc.HermesAgent') -and
            $_.Status -eq 'Ok' -and $_.InstallLocation
        } | ForEach-Object {
            @{ name = $_.Name; version = $_.Version.ToString(); location = $_.InstallLocation
               architecture = $_.Architecture.ToString().ToLowerInvariant() }
        })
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
    if ($LASTEXITCODE -ne 0) { throw 'The distro refused the private status file. Start the selected Ubuntu distribution as the original owner and check access to private HCM settings.' }
}

function Ensure-DesktopKey {
    $publicKey = "$desktopKey.pub"
    if ([bool](Test-Path -LiteralPath $desktopKey) -ne [bool](Test-Path -LiteralPath $publicKey)) {
        throw 'The Desktop key pair is incomplete. Resolve it before setup. Preserve existing keys. Locate the matching pair or create a new pair and replace the old authorized key.'
    }
    if (-not (Test-Path -LiteralPath $desktopKey)) {
        if (-not $PSCmdlet.ShouldProcess($desktopKey, 'Generate the local Windows Desktop Ed25519 key pair')) {
            if ($WhatIfPreference) { [void]$PSCmdlet.ShouldProcess('Windows clipboard', 'Copy the Desktop public key') }
            return
        }
        $keygen = Get-Command ssh-keygen.exe -ErrorAction Stop
        New-Item -ItemType Directory -Path (Split-Path -Parent $desktopKey) -Force | Out-Null
        & $keygen.Source -q -t ed25519 -f $desktopKey
        if ($LASTEXITCODE -ne 0) { throw 'Ed25519 key creation failed. Check Windows OpenSSH Client, ssh-keygen.exe and destination permissions.' }
    }
    $public = Get-Content -LiteralPath $publicKey -Raw
    if ($public -notmatch '^ssh-ed25519\s+[A-Za-z0-9+/=]+(?:\s+[^\r\n]+)?\s*$') {
        throw 'The public key file is not a single Ed25519 key. Select the original .pub file with one line starting with ssh-ed25519. Never paste the private key.'
    }
    if ($PSCmdlet.ShouldProcess('Windows clipboard', 'Copy the Desktop public key')) {
        Set-Clipboard -Value $public.Trim()
        Write-Output "Copied the public key. Paste it into the Windows Desktop connection section. Private key path: $desktopKey"
    }
}

if ($Setup -or $InstallLlmster) {
    $windows = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
    if ($windows.InstallationType -ne 'Client' -or [int]$windows.CurrentBuildNumber -lt 22621) {
        throw 'Hermes Container Manager requires Windows 11 version 22H2 or later. Check winver and update Windows before setup.'
    }
}

if ($InstallLlmster) {
    Install-WindowsLlmster
    if ($PSCmdlet.ShouldProcess($Distro, 'Refresh Windows installation status')) {
        $mode = 'unknown'
        if (Test-Path -LiteralPath $record) {
            $saved = Get-Content -LiteralPath $record -Raw | ConvertFrom-Json
            if ((Get-Digest $config) -eq $saved.installedHash) { $mode = 'mirrored' }
        }
        Send-Status $mode
        Write-Output 'Return to HCM and rescan to check Windows llmster.'
    }
} elseif ($Setup) {
    if (-not (Test-Path -LiteralPath $wsl -PathType Leaf)) {
        throw 'WSL is unavailable. Install WSL and an Ubuntu 24.04 or later distro before setup.'
    }
    if (Test-Path -LiteralPath $record) {
        $saved = Get-Content -LiteralPath $record -Raw | ConvertFrom-Json
        if ((Get-Digest $config) -ne $saved.installedHash) { throw '.wslconfig changed since setup. Review it before continuing. Compare .wslconfig with the saved backup and preserve unrelated changes.' }
        if ($PSCmdlet.ShouldProcess($Distro, 'Refresh WSL status')) { Send-Status 'mirrored' }
        Register-MenuShortcut
        Ensure-DesktopKey
        Save-WindowsModel
        Write-Output 'WSL setup is already recorded for this distro.'
        return
    }
    if (Test-Path -LiteralPath $link) { throw 'The Startup shortcut already exists outside this installation record. Check the shortcut target and move it aside only if it belongs to a retired installation.' }
    $original = if (Test-Path -LiteralPath $config) { [IO.File]::ReadAllText($config, $utf8) } else { '' }
    $replacement = Merge-Mirrored $original
    if (-not $PSCmdlet.ShouldProcess("$config, $link, $record and the status file in $Distro",
                                    'Back up configuration, set mirrored networking, register WSL startup and record status')) {
        if ($WhatIfPreference) { Register-MenuShortcut; Ensure-DesktopKey; Save-WindowsModel }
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
    Register-MenuShortcut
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
            throw 'The WSL keep-running process ended. Inspect Windows Subsystem for Linux before retrying. Run wsl --list --verbose in PowerShell and verify Ubuntu stays running.'
        }
    } finally {
        Remove-Job -Job $keepJob -Force
    }
} elseif ($Open) {
    try {
        if (-not (Test-Path -LiteralPath $record)) { throw 'Complete WSL setup with -Setup before opening Hermes Container Manager from the Start menu.' }
        Open-ConfigManager
    } catch {
        Write-Warning $_.Exception.Message
        [void](Read-Host 'Press Enter to close this window')
        exit 1
    }
} elseif ($Uninstall) {
    if (-not (Test-Path -LiteralPath $record)) { return }
    $saved = Get-Content -LiteralPath $record -Raw | ConvertFrom-Json
    if ((Get-Digest $config) -ne $saved.installedHash) { throw '.wslconfig changed since setup. Selectively restore it before removing this record. Compare .wslconfig with the saved backup and preserve unrelated changes.' }
    if (-not $PSCmdlet.ShouldProcess("$config, $link and $menu", 'Restore the original WSL configuration and remove the managed Startup and Start menu shortcuts')) { return }
    Stop-OwnedWindowsModel
    if (Test-Path -LiteralPath $modelRecord) { Remove-Item -LiteralPath $modelRecord }
    $clear = 'import os,pathlib; p=pathlib.Path(os.environ.get("XDG_STATE_HOME") or pathlib.Path.home()/".local/state")/"hermes-config-manager"; (p/"windows-status.json").unlink(missing_ok=True)'
    Invoke-WslPython $clear
    if ($LASTEXITCODE -ne 0) { throw 'The distro refused cleanup. The setup record was preserved. Start the distribution as the original owner and retry cleanup.' }
    if ($saved.original) {
        Copy-Item -LiteralPath $backup -Destination $config -Force
    } else {
        Remove-Item -LiteralPath $config
    }
    if (Test-Path -LiteralPath $link) { Remove-Item -LiteralPath $link }
    Remove-MenuShortcut
    if (Test-Path -LiteralPath $ownedModelRecord) { Remove-Item -LiteralPath $ownedModelRecord }
    Remove-Item -LiteralPath $record
    Invoke-WslPython $clear
    if ($LASTEXITCODE -ne 0) { throw 'Windows setup was removed. The distro refused the final status-file cleanup. Check the remaining HCM status file in the original Ubuntu distribution instead of reinstalling.' }
    Write-Output 'Restart WSL from Windows to apply the restored configuration.'
}
