# Run the helper's own connection code on Ubuntu. Only the Windows process and socket lookups are replaced.
param([int]$Port)
$VerbosePreference = 'Continue'
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$ast = [Management.Automation.Language.Parser]::ParseFile(
    (Join-Path $project 'hermes-config-manager-windows.ps1'), [ref]$null, [ref]$null)
foreach ($item in $ast.FindAll({ param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] }, $true)) {
    . ([scriptblock]::Create($item.Extent.Text))
}
foreach ($name in 'modelProducts', 'modelNames') {
    $item = $ast.Find({ param($node) $node -is [Management.Automation.Language.AssignmentStatementAst] -and
        $node.Left.Extent.Text -eq "`$$name" }, $true)
    . ([scriptblock]::Create($item.Extent.Text))
}
function New-SelfSignedCertificate($DnsName, $CertStoreLocation, $NotAfter, $KeyExportPolicy) {
    $key = [Security.Cryptography.RSA]::Create(2048)
    $request = [Security.Cryptography.X509Certificates.CertificateRequest]::new(
        'CN=localhost', $key, [Security.Cryptography.HashAlgorithmName]::SHA256,
        [Security.Cryptography.RSASignaturePadding]::Pkcs1)
    return $request.CreateSelfSigned([DateTimeOffset]::UtcNow.AddMinutes(-5), [DateTimeOffset]::UtcNow.AddHours(1))
}
if (-not $env:USERPROFILE) { $env:USERPROFILE = $env:HOME }
function Test-Path($Path, $LiteralPath) { return $LiteralPath -and [IO.File]::Exists($LiteralPath) }
function Get-ServerLaunch($server) {
    if ($server.source -eq 'windows-llama-cpp') {
        return @{ options = @('-m', 'C:\models\a.gguf', '--port', [string]$server.port); children = @()
                  members = @(@{ pid = $server.pid; started = $server.started }) }
    }
    return @{ mode = 'serve'; members = @(@{ pid = $server.pid; started = $server.started }) }
}
function Get-ModelPrincipal { return 'fixture/S-1-5-21-1001' }
function Read-Sockets([string]$state) {
    # Inode owners, for the processes this test can read.
    $owners = @{}
    foreach ($folder in [IO.Directory]::GetDirectories('/proc')) {
        $id = 0
        if (-not [int]::TryParse([IO.Path]::GetFileName($folder), [ref]$id)) { continue }
        try {
            foreach ($handle in [IO.Directory]::GetFiles("$folder/fd")) {
                $target = [IO.FileInfo]::new($handle).LinkTarget
                if ($target -match '^socket:\[(\d+)\]$') { $owners[$Matches[1]] = $id }
            }
        } catch { }
    }
    foreach ($line in [IO.File]::ReadAllLines('/proc/net/tcp') | Select-Object -Skip 1) {
        $row = $line.Trim() -split '\s+'
        if ($row[3] -ne $state) { continue }
        $local, $remote = foreach ($end in $row[1], $row[2]) {
            $bytes = [BitConverter]::GetBytes([Convert]::ToUInt32($end.Split(':')[0], 16))
            , @([Net.IPAddress]::new($bytes).ToString(), [Convert]::ToInt32($end.Split(':')[1], 16))
        }
        @{ address = $local[0]; port = $local[1]; remote = $remote[0]; remotePort = $remote[1]; pid = [int]$owners[$row[9]] }
    }
}
function Get-ModelListeners { return @(Read-Sockets '0A') }
function Get-ModelConnection([int]$port, [int]$remotePort) {
    # Linux names the owner only after the server accepts. Windows knows it at once.
    foreach ($attempt in 1..30) {
        $found = @(Read-Sockets '01' | Where-Object { $_.port -eq $port -and $_.remotePort -eq $remotePort })
        if ($found.Count -and $found[0].pid) { break }
        Start-Sleep -Milliseconds 50
    }
    return $found
}
function Get-ModelProcess([int]$id) {
    if (-not $id) { return $null }
    $path = [IO.FileInfo]::new("/proc/$id/exe").LinkTarget
    if (-not $path -or -not $modelProducts.ContainsKey([IO.Path]::GetFileName($path))) { return $null }
    return @{ path = $path; started = ([IO.File]::ReadAllText("/proc/$id/stat") -split '\) ')[1].Split(' ')[19] }
}
Start-ManagedModelHelper $Port
