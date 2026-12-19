# Exercise the actual SslStream relay on Ubuntu. Windows qualification calls the helper directly.
param([string]$Source, [string]$Digest, [int]$Port)
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$ast = [Management.Automation.Language.Parser]::ParseFile(
    (Join-Path $project 'hermes-config-manager-windows.ps1'), [ref]$null, [ref]$null)
foreach ($name in @('Read-ModelPairing','Start-ManagedModelRelay','Connect-ManagedModel')) {
    $function = $ast.Find({ param($node)
        $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name
    }, $true)
    . ([scriptblock]::Create($function.Extent.Text))
}
function New-SelfSignedCertificate($DnsName, $CertStoreLocation, $NotAfter, $KeyExportPolicy) {
    $key = [Security.Cryptography.RSA]::Create(2048)
    $request = [Security.Cryptography.X509Certificates.CertificateRequest]::new(
        'CN=localhost', $key, [Security.Cryptography.HashAlgorithmName]::SHA256,
        [Security.Cryptography.RSASignaturePadding]::Pkcs1)
    return $request.CreateSelfSigned([DateTimeOffset]::UtcNow.AddMinutes(-5), [DateTimeOffset]::UtcNow.AddHours(1))
}
function Get-ManagedModelIdentity($source, $digest) {
    $process = Get-Process -Id ([int]$env:HCM_FIXTURE_MODEL_PID)
    return @{ source=$source; pid=$process.Id; started=[string]$process.StartTime.ToUniversalTime().Ticks; sha256=$digest }
}
function Get-ModelBindings {
    return @{ LocalAddress='127.0.0.1'; OwningProcess=[int]$env:HCM_FIXTURE_MODEL_PID }
}
function Get-NetTCPConnection($LocalPort, $RemotePort, $State, $ErrorAction) {
    $address = '{0:X4}' -f $RemotePort
    $entry = Get-Content '/proc/net/tcp' | Where-Object { $_ -match "0100007F:04D2\s+0100007F:$address\s+01" }
    if ($entry) { @{ LocalAddress='127.0.0.1'; RemoteAddress='127.0.0.1'; OwningProcess=[int]$env:HCM_FIXTURE_MODEL_PID } }
}
Start-ManagedModelRelay $Source $Digest $Port
