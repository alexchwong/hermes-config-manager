$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$tokens = $null
$parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    (Join-Path $project 'hermes-config-manager-windows.ps1'), [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count) { throw ($parseErrors | Out-String) }
$trialErrors = $null
[void][System.Management.Automation.Language.Parser]::ParseFile(
    (Join-Path $PSScriptRoot 'wsl-f1-trial.ps1'), [ref]$null, [ref]$trialErrors)
if ($trialErrors.Count) { throw ($trialErrors | Out-String) }

$mergeAst = $ast.Find({ param($node)
    $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Merge-Mirrored'
}, $true)
. ([scriptblock]::Create($mergeAst.Extent.Text))

$before = "# example`r`n[wsl2]`r`nmemory=8GB`r`nnetworkingMode = NAT  ; note`r`n"
$expected = "# example`r`n[wsl2]`r`nmemory=8GB`r`nnetworkingMode = mirrored  ; note`r`n"
$result = Merge-Mirrored $before
if ($result -cne $expected) { throw 'The mirrored setting changed unrelated content or formatting.' }
if ((Merge-Mirrored $result) -cne $result) { throw 'A second merge changed the file.' }
$refused = $false
try { [void](Merge-Mirrored "[wsl2]`nnetworkingMode=NAT`nnetworkingMode=mirrored") }
catch { $refused = $true }
if (-not $refused) { throw 'An ambiguous networkingMode directive was accepted.' }
Write-Output 'PASS: PowerShell parse, preserving merge, repeat and duplicate-key refusal'

$digestAst = $ast.Find({ param($node)
    $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Get-ManagedModelDigest'
}, $true)
. ([scriptblock]::Create($digestAst.Extent.Text))
$fixture = [IO.Path]::GetTempFileName()
try {
    [IO.File]::WriteAllBytes($fixture, [byte[]](97, 98, 99))
    $known = 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
    if ((Get-ManagedModelDigest $fixture) -cne $known) { throw 'The reviewed model binary digest is incorrect.' }
} finally {
    [IO.File]::Delete($fixture)
}
Write-Output 'PASS: native relay binary digest'

foreach ($name in 'Test-OwnedMenuShortcut', 'Test-SessionAddress') {
    $function = $ast.Find({ param($node)
        $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name
    }, $true)
    . ([scriptblock]::Create($function.Extent.Text))
}
$owned = @{ Description = 'HCM menu entry for Ubuntu'; TargetPath = '/x/powershell.exe'
            Arguments = '-NoProfile -File "C:\HCM\helper.ps1" -Open -Distro Ubuntu' }
if (-not (Test-OwnedMenuShortcut $owned 'Ubuntu')) { throw 'The owned menu shortcut was not recognized.' }
foreach ($change in @{ Description = 'Another program' }, @{ TargetPath = '/x/other.exe' }, @{ Arguments = '-Run -Distro Ubuntu' }) {
    $foreign = $owned.Clone()
    foreach ($key in $change.Keys) { $foreign[$key] = $change[$key] }
    if (Test-OwnedMenuShortcut $foreign 'Ubuntu') { throw 'A foreign menu shortcut was accepted.' }
}
if (Test-OwnedMenuShortcut $owned 'Debian') { throw 'A shortcut for another distribution was accepted.' }
$address = 'http://127.0.0.1:43210/#' + ('a' * 43)
if (-not (Test-SessionAddress $address)) { throw 'A valid session address was refused.' }
foreach ($unsafe in '', "$address & calc", 'http://127.0.0.1.example:1/#' + ('a' * 43), "file:///c:/#$('a' * 43)") {
    if (Test-SessionAddress $unsafe) { throw 'An unsafe session address was accepted.' }
}
Write-Output 'PASS: owned Start menu shortcut and private session address checks'

$helper = Join-Path $project 'hermes-config-manager-windows.ps1'
foreach ($request in @(
    @{InstallLlmster=$true; Distro='Ubuntu'},
    @{Setup=$true; Distro='Ubuntu'; ModelSource='windows-llmster'},
    @{ManagedModel=$true; ModelSource='windows-llmster'; ModelDigest=('0' * 64)}
)) {
    $rejected = $false
    try { & $helper @request -WhatIf }
    catch [System.Management.Automation.ParameterBindingException] { $rejected = $true }
    if (!$rejected) { throw 'Retired Windows action was accepted.' }
}
Write-Output 'PASS: retired Windows model commands refused'

$warnAst = $ast.Find({ param($node)
    $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Warn-RetiredModel'
}, $true)
. ([scriptblock]::Create($warnAst.Extent.Text))
$stale = [IO.Path]::GetTempFileName()
try {
    $original = '{"source":"windows-llmster","model":"synthetic"}'
    [IO.File]::WriteAllText($stale, $original)
    $notice = @(Warn-RetiredModel $stale 3>&1)
    if ($notice.Count -ne 1 -or $notice[0] -notmatch 'startup is retired' -or
        [IO.File]::ReadAllText($stale) -cne $original) { throw 'Unexpected handling of saved model startup.' }
} finally { Remove-Item -LiteralPath $stale -Force }
Write-Output 'PASS: stale Windows startup ignored and preserved'
