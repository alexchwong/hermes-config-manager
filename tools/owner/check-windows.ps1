[CmdletBinding(DefaultParameterSetName="Archive")]
param(
    [Parameter(Mandatory, ParameterSetName='Archive')][string]$Archive,
    [Parameter(Mandatory, ParameterSetName='Source')][string]$Source,
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')][string]$Distro = 'Ubuntu-24.04',
    [ValidateSet('preflight', 'ready')][string]$Phase = 'preflight',
    [ValidateRange(0, 65535)][int]$SshPort = 0,
    [switch]$App,
    [string]$Output = 'report\owner'
)
$ErrorActionPreference = 'Stop'
$started = [DateTimeOffset]::UtcNow.ToString('o')
$revision = '587df3f409c33249a3fbf87fc59f4509d0973f00'
$expected = '7f1eebb4b64d6d4920dc14136cac17359b53dcccdfe235ff8ca49f848074065b'
$rows = [Collections.Generic.List[object]]::new()

function Add-Check([string]$Name, [string]$Criterion, [string]$Status, [string]$Evidence) {
    $rows.Add([ordered]@{ name = $Name; criterion = $Criterion; status = $Status; evidence = $Evidence })
}

function Test-LoopbackPort([int]$Port) {
    $client = [Net.Sockets.TcpClient]::new()
    try {
        $connection = $client.ConnectAsync('127.0.0.1', $Port)
        return $connection.Wait(3000) -and $client.Connected
    } catch { return $false }
    finally { $client.Dispose() }
}

try {
    $version = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
    $build = [string]$version.CurrentBuildNumber
    if ($build -notmatch '^[0-9]+$') { throw 'Windows build number unavailable.' }
    $supported = $version.InstallationType -eq 'Client' -and [int]$build -ge 22621
    Add-Check 'Windows version' 'AC1.1' $(if ($supported) { 'PASS' } else { 'FAIL' }) "Windows build ${build}."
} catch {
    Add-Check 'Windows version' 'AC1.1' 'BLOCKED' 'The Windows version or installation type could not be read.'
}

$stage = 'candidate identity'
try {
    if ($Source) {
        $path = (Get-Item -LiteralPath $Source).FullName
        $observedRevision = & git -C $path rev-parse HEAD 2>$null
        $verifiedRevision = $LASTEXITCODE -eq 0 -and $observedRevision -eq $revision
        & git -C $path diff --quiet HEAD -- 2>$null
        $candidateVerified = $verifiedRevision -and $LASTEXITCODE -eq 0
        Add-Check 'Candidate source revision' 'AC1.6' $(if ($candidateVerified) { 'PASS' } else { 'FAIL' }) "Expected clean tracked source at ${revision}."
    } else {
        $path = (Get-Item -LiteralPath $Archive).FullName
        $stream = [IO.File]::OpenRead($path)
        try {
            $sha256 = [Security.Cryptography.SHA256]::Create()
            try { $actual = [BitConverter]::ToString($sha256.ComputeHash($stream)).Replace('-', '').ToLowerInvariant() }
            finally { $sha256.Dispose() }
        } finally { $stream.Dispose() }
        $candidateVerified = $actual -eq $expected
        if ($candidateVerified) {
            Add-Check 'Candidate ZIP' 'AC1.6' 'PASS' "SHA-256 $actual."
        } else {
            Add-Check 'Candidate ZIP' 'AC1.6' 'FAIL' "Observed SHA-256 $actual. Expected $expected. Further checks skipped."
        }
    }
    if ($candidateVerified) {
        $stage = 'WSL inventory'
        $wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
        if (-not (Test-Path -LiteralPath $wsl -PathType Leaf)) {
            Add-Check 'WSL installation' 'AC1.5' 'BLOCKED' 'wsl.exe was not found.'
        } else {
            $listing = @(& $wsl --list --verbose 2>$null)
            $listExit = $LASTEXITCODE
            $prefix = '^\s*\*?\s*' + [regex]::Escape($Distro) + '\s+'
            $distroLine = $listing | ForEach-Object { ($_ -replace "\x00", '').Trim() } |
                Where-Object { $_ -match $prefix } | Select-Object -First 1
            if ($listExit -ne 0 -or -not $distroLine) {
                Add-Check 'Selected Ubuntu distro' 'AC1.5' 'BLOCKED' "Could not inventory $Distro without launching it."
            } elseif ($distroLine -match '\s+2\s*$') {
                Add-Check 'Selected Ubuntu distro' 'AC1.5' 'PASS' "$Distro reports WSL version 2."
                if ($Phase -eq 'ready') {
                    $running = $distroLine -match '\s+Running\s+2\s*$'
                    Add-Check 'Observed distro state' 'AC1.7' $(if ($running) { 'PASS' } else { 'BLOCKED' }) 'This read-only check does not start WSL. Confirm persistence separately after sign-in.'
                }
            } else {
                Add-Check 'Selected Ubuntu distro' 'AC1.5' 'FAIL' "$Distro did not report WSL version 2."
            }
        }
        $stage = 'Windows helper status'
        if ($Phase -eq 'ready') {
            $config = Join-Path $env:USERPROFILE '.wslconfig'
            $mirrored = $false
            if (Test-Path -LiteralPath $config -PathType Leaf) {
                $section = ''
                foreach ($line in (Get-Content -LiteralPath $config)) {
                    if ($line -match '^\s*\[([^\]]+)\]') {
                        $section = $Matches[1]
                    } elseif ($section -ieq 'wsl2' -and $line -match '^\s*networkingMode\s*=\s*mirrored\s*(?:[;#].*)?$') {
                        $mirrored = $true
                    }
                }
            }
            Add-Check 'Mirrored networking configuration' 'AC1.5' $(if ($mirrored) { 'PASS' } else { 'FAIL' }) 'Checks the configured [wsl2] key. Effective reachability is a separate probe.'
            $startup = [Environment]::GetFolderPath('Startup')
            $shortcut = Join-Path $startup "HermesConfigManager-$Distro.lnk"
            $exists = Test-Path -LiteralPath $shortcut -PathType Leaf
            Add-Check 'Windows Startup shortcut' 'AC1.7' $(if ($exists) { 'PASS' } else { 'FAIL' }) "Managed shortcut present: $exists."
        }
        if ($SshPort -gt 0) {
            $reachable = Test-LoopbackPort $SshPort
            Add-Check 'Windows-to-WSL SSH TCP reachability' 'AC1.8' $(if ($reachable) { 'PASS' } else { 'FAIL' }) "TCP 127.0.0.1:$SshPort reachable: $reachable. Complete Desktop and key checks separately."
        }
        if ($App) {
            $secret = Read-Host 'Paste the printed app URL (input hidden)' -AsSecureString
            $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secret)
            try {
                $address = [Uri][Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
                if ($address.Scheme -ne 'http' -or $address.Host -ne '127.0.0.1' -or $address.UserInfo -or
                    $address.Fragment -notmatch '^#[A-Za-z0-9_-]{32,128}$') { throw 'Unrecognized app URL.' }
                Add-Type -AssemblyName System.Net.Http
                $handler = [Net.Http.HttpClientHandler]::new()
                $handler.AllowAutoRedirect = $false
                $handler.UseProxy = $false
                $client = [Net.Http.HttpClient]::new($handler)
                try {
                    $client.Timeout = [TimeSpan]::FromSeconds(5)
                    $probe = "http://127.0.0.1:$($address.Port)/api/overview"
                    $anonymous = $client.GetAsync($probe).GetAwaiter().GetResult()
                    $denied = [int]$anonymous.StatusCode
                    $anonymous.Dispose()
                    $client.DefaultRequestHeaders.Add('X-HCM-Token', $address.Fragment.Substring(1))
                    $authenticated = $client.GetAsync($probe).GetAwaiter().GetResult()
                    $allowed = [int]$authenticated.StatusCode
                    $authenticated.Dispose()
                    Add-Check 'Windows loopback GUI request boundary' 'AC1.1' $(if ($denied -eq 403 -and $allowed -eq 200) { 'PASS' } else { 'FAIL' }) "Without token HTTP $denied. With token HTTP $allowed."
                } finally { $client.Dispose() }
            } catch {
                Add-Check 'Windows loopback GUI request boundary' 'AC1.1' 'BLOCKED' 'The local GUI request could not be completed. URL and token omitted.'
            } finally {
                [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
                $secret.Dispose()
            }
        }
    }
} catch {
    $reason = $_.Exception.GetType().Name
    Add-Check 'Check stopped' 'Runner' 'BLOCKED' "Could not complete ${stage} (${reason})."
} finally {
    Add-Check 'Windows Desktop and WSLg' 'AC1.2 / AC1.8' 'NOT RUN' 'Observe the sudo popup, password refusal and native Desktop connection using the approved SSH key.'
    Add-Check 'Real Windows sign-in' 'AC1.7' 'NOT RUN' 'Record observed gateway status after real Windows sign-in and the specified interval.'
    Add-Check 'Model, agent and destructive workflows' 'AC2–AC4' 'NOT RUN' 'Record applicable owner observations separately. The Windows checker never installs software or invokes models.'
    $report = [ordered]@{ schema = 1; candidate = $revision; expectedSha256 = $(if ($Archive) { $expected } else { $null }); input = $(if ($Source) { "source" } else { "archive" }); platform = 'windows'
                          phase = $Phase; distro = $Distro; startedUtc = $started
                          finishedUtc = [DateTimeOffset]::UtcNow.ToString('o'); results = $rows.ToArray() }
    $directory = Join-Path $Output ('windows-' + $Phase + '-' + [DateTime]::UtcNow.ToString("yyyyMMddTHHmmssfffffff'Z'"))
    New-Item -ItemType Directory -Path $directory | Out-Null
    $report | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $directory 'results.json') -Encoding UTF8
    @("Candidate $revision", "Started $started") + @($rows | ForEach-Object {
        "$($_.status) | $($_.criterion) | $($_.name) | $($_.evidence)"
    }) | Set-Content -LiteralPath (Join-Path $directory 'results.txt') -Encoding UTF8
    Write-Output $directory
}
if ($rows.Status -contains 'FAIL') { exit 1 }
if ($rows.Status -contains 'BLOCKED') { exit 2 }
exit 0
