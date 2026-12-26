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

Write-Output 'PASS: PowerShell parse'

# Uninstall and Setup against redirected folders and a stand-in for wsl.exe.
$area = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid())
[void](New-Item -ItemType Directory -Path $area)
$saved = @{ USERPROFILE = $env:USERPROFILE; LOCALAPPDATA = $env:LOCALAPPDATA; HCM_STUB_EXIT = $env:HCM_STUB_EXIT }
try {
    $stub = Join-Path $area 'wsl.ps1'
    Set-Content -LiteralPath $stub -Value 'exit [int]$env:HCM_STUB_EXIT'
    $source = [IO.File]::ReadAllText((Join-Path $project 'hermes-config-manager-windows.ps1'))
    foreach ($change in @{ from = "Join-Path `$env:SystemRoot 'System32\wsl.exe'"; to = "'$stub'" },
                        @{ from = "[Environment]::GetFolderPath('Startup')"; to = "'$area'" },
                        @{ from = "[Environment]::GetFolderPath('Programs')"; to = "'$area'" }) {
        if (-not $source.Contains($change.from)) { throw "The redirected line is missing: $($change.from)" }
        $source = $source.Replace($change.from, $change.to)
    }
    $copy = Join-Path $area 'helper.ps1'
    [IO.File]::WriteAllText($copy, $source)
    $env:USERPROFILE = $area
    $env:LOCALAPPDATA = $area
    $env:HCM_STUB_EXIT = '0'
    $wslconfig = Join-Path $area '.wslconfig'
    $folder = Join-Path $area 'hermes-config-manager'
    [void](New-Item -ItemType Directory -Path $folder)
    $mirrored = "[wsl2]`nnetworkingMode=mirrored`n"
    function Save-Case([string]$name, $original, $current) {
        # The state an earlier version left behind, then what the owner has now.
        Remove-Item -LiteralPath $wslconfig -Force -ErrorAction SilentlyContinue
        [IO.File]::WriteAllText($wslconfig, $mirrored)
        $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $wslconfig).Hash
        if ($null -ne $original) { [IO.File]::WriteAllText((Join-Path $folder "wsl-$name.original"), $original) }
        @{ installedHash = $hash; original = ($null -ne $original) } | ConvertTo-Json |
            Set-Content -LiteralPath (Join-Path $folder "wsl-$name.json")
        if ($null -eq $current) { Remove-Item -LiteralPath $wslconfig -Force } else { [IO.File]::WriteAllText($wslconfig, $current) }
    }
    function Read-Config { if (Test-Path -LiteralPath $wslconfig) { [IO.File]::ReadAllText($wslconfig) } else { $null } }
    $nat = "[wsl2]`nmemory=8GB`n"
    foreach ($case in @(
        @{ name = 'unchanged'; original = $nat; current = $mirrored; after = $nat; says = 'is back' },
        @{ name = 'edited'; original = $nat; current = $mirrored + "memory=4GB`n"; after = $mirrored + "memory=4GB`n"; says = 'left as it is' },
        @{ name = 'already-nat'; original = $nat; current = "[wsl2]`nnetworkingMode=nat`n"; after = "[wsl2]`nnetworkingMode=nat`n"; says = 'left as it is' },
        @{ name = 'deleted'; original = $nat; current = $null; after = $null; says = 'left as it is' },
        @{ name = 'absent'; original = $null; current = $mirrored; after = $null; says = 'is back' }
    )) {
        Save-Case $case.name $case.original $case.current
        $refused = $false
        try { & $copy -Setup -Distro $case.name -Confirm:$false } catch { $refused = "$_" -match '-Uninstall' }
        if (-not $refused) { throw "Setup accepted an earlier mirrored installation: $($case.name)" }
        $said = (& $copy -Uninstall -Distro $case.name -Confirm:$false) -join ' '
        if ((Read-Config) -cne $case.after) { throw "Uninstall left the wrong .wslconfig: $($case.name)" }
        if ($said -notmatch $case.says) { throw "Uninstall did not explain the result: $($case.name)" }
        if (Test-Path -LiteralPath (Join-Path $folder "wsl-$($case.name).json")) { throw "The record remains: $($case.name)" }
        if (& $copy -Uninstall -Distro $case.name -Confirm:$false) { throw 'A repeated uninstall acted again.' }
    }
    # Two distributions. The second was set up over the first one's edit.
    Save-Case 'first' $nat $mirrored
    Save-Case 'second' $mirrored $mirrored
    [void](& $copy -Uninstall -Distro 'first' -Confirm:$false)
    [void](& $copy -Uninstall -Distro 'second' -Confirm:$false)
    if ((Read-Config) -cne $nat) { throw 'Removing two distributions lost the original configuration.' }
    # A distribution that cannot answer must not keep the owner's setup.
    Save-Case 'broken' $nat $mirrored
    $env:HCM_STUB_EXIT = '1'
    $warned = @(& $copy -Uninstall -Distro 'broken' -Confirm:$false 3>&1) -join ' '
    if ((Read-Config) -cne $nat -or $warned -notmatch 'windows-status.json' -or
        (Test-Path -LiteralPath (Join-Path $folder 'wsl-broken.json'))) { throw 'A failed cleanup blocked uninstall.' }
    # This version records no edit and never touches the file.
    [IO.File]::WriteAllText($wslconfig, $mirrored)
    '{"schema":2}' | Set-Content -LiteralPath (Join-Path $folder 'wsl-current.json')
    $env:HCM_STUB_EXIT = '0'
    [void](& $copy -Uninstall -Distro 'current' -Confirm:$false)
    if ((Read-Config) -cne $mirrored) { throw 'Uninstall changed a file HCM never edited.' }
} finally {
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name]) }
    Remove-Item -LiteralPath $area -Recurse -Force
}
Write-Output 'PASS: Uninstall finishes for unchanged, edited, NAT, absent, repeated and unreachable cases'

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
    @{ManagedModel=$true; ModelSource='windows-llmster'},
    @{ManagedModel=$true; RelayPort=12431},
    @{ManagedModel=$true; Distro='Ubuntu'}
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
