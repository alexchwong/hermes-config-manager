#Requires -Version 5.1
<#
.SYNOPSIS
Checks HCM's proposed Cloud network protection on Windows 11 with WSL2.

.DESCRIPTION
Creates a separate Ubuntu named HCM-F1-Trial, runs f1_trial.py in it and saves the result here.
Your own Ubuntu, HCM installation, Windows firewall and VPN settings are not changed.
All WSL distributions share one network, so close the others first.
Run from an administrator PowerShell to include the Windows route check.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\wsl-f1-trial.ps1
.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\wsl-f1-trial.ps1 -VpnService 10.20.0.5:443
.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\wsl-f1-trial.ps1 -Remove
#>
[CmdletBinding()]
param(
    # Use a small local image instead of downloading the approved Hermes image.
    [switch]$Quick,
    # HOST:PORT that answers only while your VPN is connected. You connect the VPN when asked.
    [ValidatePattern('^[A-Za-z0-9.-]+:[0-9]{1,5}$')][string]$VpnService,
    # Delete the HCM-F1-Trial Ubuntu and stop.
    [switch]$Remove
)

$ErrorActionPreference = 'Stop'
$env:WSL_UTF8 = '1'
$distro = 'HCM-F1-Trial'
$listenPort = 31669
$testRoute = '203.0.113.77/32'
$linuxScript = '/usr/local/lib/hcm-f1/f1_trial.py'
$wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'

function Get-Distros([switch]$Running) {
    $arguments = @('--list', '--quiet')
    if ($Running) { $arguments += '--running' }
    # wsl.exe reports an error when nothing is running or installed.
    $ErrorActionPreference = 'Continue'
    $lines = & $wsl @arguments 2>$null
    if ($LASTEXITCODE) { return @() }
    return @($lines | ForEach-Object { $_.Replace([string][char]0, '').Trim() } | Where-Object { $_ })
}

function Invoke-Trial([string[]]$command) {
    & $wsl -d $distro -u root --exec @command
    if ($LASTEXITCODE) { throw "This step failed inside ${distro}: $($command -join ' ')" }
}

function Test-Marker {
    & $wsl -d $distro -u root --exec test -f /etc/hcm-f1-trial
    return ($LASTEXITCODE -eq 0)
}

# Talks to a running Linux step: waits for READY, then runs the action.
function Invoke-Watched([string[]]$arguments, [scriptblock]$action) {
    $start = New-Object Diagnostics.ProcessStartInfo
    $start.FileName = $wsl
    $start.Arguments = "-d $distro -u root --exec python3 -u $linuxScript " + ($arguments -join ' ')
    $start.UseShellExecute = $false
    $start.RedirectStandardInput = $true
    $start.RedirectStandardOutput = $true
    $process = [Diagnostics.Process]::Start($start)
    try {
        while ($null -ne ($line = $process.StandardOutput.ReadLine())) {
            if ($line -eq 'READY') {
                & $action $process.StandardInput
            } elseif ($line -notin @('DONE', 'STOP')) {
                Write-Host $line
            }
        }
        $process.WaitForExit()
    } finally {
        if (-not $process.HasExited) { $process.Kill() }
    }
}

# Records what reaches Windows. "LIST" returns the markers received so far.
$listener = {
    param($port)
    $seen = New-Object Collections.Generic.List[string]
    $server = New-Object Net.Sockets.TcpListener ([Net.IPAddress]::Any), $port
    $server.Start()
    try {
        while ($true) {
            $client = $server.AcceptTcpClient()
            try {
                $client.ReceiveTimeout = 2000
                $client.SendTimeout = 2000
                $stream = $client.GetStream()
                $word = (New-Object IO.StreamReader $stream).ReadLine()
                if ($word -eq 'LIST') {
                    $reply = 'hcm-windows ' + ($seen -join ' ')
                } else {
                    if ($word -and $word.Length -le 80) { $seen.Add($word) }
                    $reply = 'ok'
                }
                $bytes = [Text.Encoding]::ASCII.GetBytes($reply)
                $stream.Write($bytes, 0, $bytes.Length)
            } catch {
                # A sender that hangs up early is expected.
            } finally {
                $client.Close()
            }
        }
    } finally {
        $server.Stop()
    }
}

if (-not (Test-Path -LiteralPath $wsl -PathType Leaf)) { throw 'WSL is not installed. Run "wsl --install" in an administrator PowerShell, restart Windows and try again.' }

if ($Remove) {
    if ((Get-Distros) -notcontains $distro) { Write-Host 'Nothing to remove.'; return }
    if (-not (Test-Marker)) { throw "$distro was not created by this script, so it was left alone." }
    & $wsl --unregister $distro
    Write-Host 'The trial Ubuntu was deleted.'
    return
}

$others = @(Get-Distros -Running | Where-Object { $_ -ne $distro })
if ($others) {
    throw "Close these first, because the test resets the network they share: $($others -join ', '). Quit Docker Desktop if it is open, save your work, run 'wsl --shutdown' and try again."
}
$python = Join-Path $PSScriptRoot 'f1_trial.py'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Put f1_trial.py in the same folder as this script.' }

if ((Get-Distros) -notcontains $distro) {
    Write-Host 'Creating a separate Ubuntu for the test. This downloads about 400 MB.'
    & $wsl --install --distribution Ubuntu-24.04 --name $distro --web-download --no-launch
    if ($LASTEXITCODE) { throw 'Windows could not create the test Ubuntu. Run "wsl --update", then try again.' }
    Invoke-Trial @('sh', '-c', 'touch /etc/hcm-f1-trial; printf ''[boot]\nsystemd=true\n'' > /etc/wsl.conf')
    & $wsl --terminate $distro | Out-Null
} elseif (-not (Test-Marker)) {
    throw "$distro exists but this script did not finish creating it. If it is yours, rename it. Otherwise delete it with: wsl --unregister $distro"
}

$mode = (& $wsl -d $distro -u root --exec wslinfo --networking-mode | Out-String).Trim()
if ($mode -ne 'mirrored') {
    throw "WSL is using '$mode' networking, and Cloud needs mirrored. Run hermes-config-manager-windows.ps1 -Setup, or add networkingMode=mirrored under [wsl2] in $env:USERPROFILE\.wslconfig. Then run 'wsl --shutdown' and try again."
}

$job = $null
$routeAdded = $false
$adapter = $null
try {
    $source = (& $wsl -d $distro -u root --exec wslpath -a $python | Out-String).Trim()
    Invoke-Trial @('mkdir', '-p', '/usr/local/lib/hcm-f1')
    Invoke-Trial @('cp', $source, $linuxScript)
    $setup = @('python3', '-u', $linuxScript, 'setup')
    if ($Quick) { $setup += '--quick' }
    Invoke-Trial $setup

    Write-Host 'If Windows Firewall asks about PowerShell, Cancel is fine. The rest of the test still runs.'
    $job = Start-Job -ScriptBlock $listener -ArgumentList $listenPort
    Start-Sleep -Seconds 2
    if ($job.State -ne 'Running') { Write-Warning "The Windows test listener could not use port $listenPort. That check will be skipped." }
    $adapter = Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' |
        Sort-Object { $_.RouteMetric + $_.InterfaceMetric } | Select-Object -First 1
    if (-not $adapter) { throw 'Windows has no internet connection. Connect it and run this script again.' }
    $first = @(Get-NetIPAddress -AddressFamily IPv4 -InterfaceIndex $adapter.InterfaceIndex | ForEach-Object { $_.IPAddress })
    $rest = @(Get-NetIPAddress -AddressFamily IPv4 | ForEach-Object { $_.IPAddress })
    $addresses = @(@($first) + @($rest) | Where-Object { $_ -notlike '127.*' } | Select-Object -Unique)
    Invoke-Trial @('python3', '-u', $linuxScript, 'run', '--windows', ($addresses -join ','))

    $admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if ($admin) {
        Write-Host "`nWindows changes a route"
        # A temporary route to an address reserved for documentation. Nothing uses it.
        Invoke-Watched @('lag') {
            param($linux)
            try {
                New-NetRoute -DestinationPrefix $testRoute -InterfaceIndex $adapter.InterfaceIndex -NextHop '0.0.0.0' -PolicyStore ActiveStore | Out-Null
                $script:routeAdded = $true
                $linux.WriteLine('added')
            } catch {
                Write-Warning $_.Exception.Message
                $linux.WriteLine('failed')
            }
            $linux.Flush()
        }
    }
    if ($VpnService) {
        Write-Host "`nA real VPN connects"
        Invoke-Watched @('vpn', $VpnService) {
            param($linux)
            Read-Host "  Connect your VPN now. Wait until $VpnService works, then another 20 seconds, and press Enter" | Out-Null
            $linux.WriteLine('stop')
            $linux.Flush()
        }
        Write-Host '  You can disconnect the VPN.'
    }

    $saved = Join-Path $PSScriptRoot ('hcm-f1-result-{0:yyyyMMdd-HHmm}.json' -f (Get-Date))
    $text = (& $wsl -d $distro -u root --exec cat /var/lib/hcm-f1/results.json | Out-String)
    [IO.File]::WriteAllText($saved, $text, (New-Object Text.UTF8Encoding $false))
    Write-Host "`nFull result"
    Invoke-Trial @('python3', '-u', $linuxScript, 'summary')
    Write-Host "Saved to $saved"
    Write-Host 'To delete the test Ubuntu, run this script again with -Remove.'
} finally {
    if ($routeAdded) {
        Remove-NetRoute -DestinationPrefix $testRoute -InterfaceIndex $adapter.InterfaceIndex -PolicyStore ActiveStore -Confirm:$false -ErrorAction SilentlyContinue
    }
    if ($job) { Stop-Job $job; Remove-Job $job -Force }
    & $wsl -d $distro -u root --exec python3 $linuxScript cleanup | Out-Null
    # Restarting WSL clears every firewall and route change. Skipped if you opened another one meanwhile.
    if (-not @(Get-Distros -Running | Where-Object { $_ -ne $distro })) { & $wsl --shutdown } else { & $wsl --terminate $distro | Out-Null }
}
