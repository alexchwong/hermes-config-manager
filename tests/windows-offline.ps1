$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$tokens = $null
$parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    (Join-Path $project 'hermes-config-manager-windows.ps1'), [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count) { throw ($parseErrors | Out-String) }
$fixtureAst = [System.Management.Automation.Language.Parser]::ParseFile(
    (Join-Path $PSScriptRoot "windows-startup-owner.ps1"), [ref]$null, [ref]$parseErrors)
if ($parseErrors.Count) { throw ($parseErrors | Out-String) }
# Setting even one process variable replaces the new user's environment.
if ($fixtureAst.Find({ param($node)
    $node -is [Management.Automation.Language.MemberExpressionAst] -and
        $node.Member.Value -in 'EnvironmentVariables','Environment'
}, $true)) { throw 'Let Windows load the disposable profile without runner AppData.' }
# Exercise the same private, lockstep pipes on Windows PowerShell and pwsh.
foreach ($item in $fixtureAst.FindAll({ param($node)
    $node -is [Management.Automation.Language.FunctionDefinitionAst]
}, $true)) {
    . ([scriptblock]::Create($item.Extent.Text))
}
$python = if ($env:OS -eq 'Windows_NT') { 'python.exe' } else { 'python3' }
$prefix = '-c "import sys; sys.stdin.reconfigure(encoding=''utf-8-sig''); '
try {
    $first = Start-FixtureProcess ([Diagnostics.ProcessStartInfo]::new($python,
        $prefix + 'print(123,flush=True); assert input()==''456''; print(789,flush=True); assert not sys.stdin.read()"'))
    $second = Start-FixtureProcess ([Diagnostics.ProcessStartInfo]::new($python,
        $prefix + 'assert input()==''123''; print(456,flush=True); assert input()==''789''"'))
    Connect-FixtureProcesses $first $second 0.15
    Write-Output 'PASS: private startup confirmations in both directions'
} finally {
    foreach ($process in $first,$second) {
        if ($process -and -not $process.HasExited) { $process.Kill() }
    }
}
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

foreach ($item in $ast.FindAll({ param($node)
    $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -in 'Get-OllamaDelta','Save-OllamaSettings'
}, $true)) { . ([scriptblock]::Create($item.Extent.Text)) }
if ((Get-OllamaDelta '{}') -cne '{"disable_ollama_cloud":true}' -or
    (Get-OllamaDelta '{"x":"retained", "disable_ollama_cloud": false}') -cne '{"x":"retained", "disable_ollama_cloud": true}') {
    throw 'The Ollama account change must preserve unrelated settings.'
}
foreach ($bad in '{"x":1,"x":2}', '{"disable_ollama_cloud":null}', '{"Disable_Ollama_cloud":false}', '[]', '{"x":{}}') {
    $refused = $false
    try { $null = Get-OllamaDelta $bad } catch { $refused = $true }
    if (-not $refused) { throw 'Unsafe settings accepted.' }
}
& {
    $folder = [IO.Directory]::CreateDirectory((Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString('N'))))
    $file = Join-Path $folder.FullName 'server.json'
    function Assert-OllamaPath($path, $directory) {
        if ($directory -or [IO.Path]::GetDirectoryName($path) -cne $folder.FullName) { throw 'Outside fixture.' }
    }
    function Get-OllamaSettings {
        $before = $null
        $text = '{}'
        if ([IO.File]::Exists($file)) {
            $before = [IO.File]::ReadAllBytes($file)
            $text = [Text.Encoding]::UTF8.GetString($before)
        }
        return @{ path = $file; before = $before; after = [Text.Encoding]::UTF8.GetBytes((Get-OllamaDelta $text)) }
    }
    try {
        Save-OllamaSettings (Get-OllamaSettings)
        if ([IO.File]::ReadAllText($file) -cne '{"disable_ollama_cloud":true}') { throw 'New setting missing.' }
        [IO.File]::WriteAllText($file, '{"x":1}')
        $reviewed = Get-OllamaSettings
        [IO.File]::WriteAllText($file, '{"x":2}')
        $refused = $false
        try { Save-OllamaSettings $reviewed } catch { $refused = $true }
        if (-not $refused -or [IO.File]::ReadAllText($file) -cne '{"x":2}') { throw 'Concurrent edit lost.' }
        Save-OllamaSettings (Get-OllamaSettings)
        $saved = [IO.Directory]::GetFiles($folder.FullName,'*.before')
        if ($saved.Length -ne 1 -or [IO.File]::ReadAllText($saved[0]) -cne '{"x":2}' -or
            [IO.File]::ReadAllText($file) -cne '{"x":2,"disable_ollama_cloud":true}') { throw 'Ollama backup mismatch.' }
    } finally { $folder.Delete($true) }
}
Write-Output 'PASS: Ollama settings preserve unrelated values and reject concurrent edits'

# Check a disposable process under this login. The helper must use the
# server's own effective options even when they differ from this shell.
foreach ($item in $ast.FindAll({ param($node)
    $node -is [Management.Automation.Language.FunctionDefinitionAst] -and
        $node.Name -in 'Initialize-ServerOptions','Get-LlamaArguments','Get-ModelProcess','Get-ServerLaunch'
}, $true)) { . ([scriptblock]::Create($item.Extent.Text)) }
Initialize-ServerOptions
if ($env:OS -eq 'Windows_NT') {
    & {
        $modelProducts = @{ 'llama-server.exe' = 'windows-llama-cpp'; 'ollama.exe' = 'windows-ollama' }
        $folder = [IO.Directory]::CreateDirectory((Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString('N'))))
        $binary = Join-Path $folder.FullName 'llama-server.exe'
        $weights = Join-Path $folder.FullName 'example.gguf'
        [IO.File]::WriteAllText($weights,'fixture')
        try {
            Add-Type -OutputAssembly $binary -OutputType ConsoleApplication -TypeDefinition @'
public class IdleServerFixture {
    public static void Main(string[] args) { System.Threading.Thread.Sleep(60000); }
}
'@
            foreach ($override in $false, $true) {
                $info = [Diagnostics.ProcessStartInfo]::new()
                $info.UseShellExecute = $false
                $info.FileName = $binary
                $info.Arguments = "-m `"$weights`" --port 1234"
                if ($override) { $info.EnvironmentVariables['LLAMA_ARG_CACHE_DISK'] = $folder.FullName }
                $child = [Diagnostics.Process]::Start($info)
                try {
                    $identity = Get-ModelProcess $child.Id
                    $identity.pid = $child.Id
                    $refused = $false
                    try { $launch = Get-ServerLaunch ($identity + @{ source = 'windows-llama-cpp' }) }
                    catch { if (-not $override) { throw }; $refused = $true }
                    if ($override -ne $refused -or $launch.options[1] -cne $weights -or $launch.members.Count -ne 1) {
                        throw 'Windows launch or override mismatch.'
                    }
                } finally { if (-not $child.HasExited) { $child.Kill() }; $child.WaitForExit(); $child.Dispose() }
            }
            Write-Output 'PASS: fresh Windows process options and environment overrides'
        } finally { $folder.Delete($true) }
    }
}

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

foreach ($name in 'Get-ProviderShortcutArguments','Assert-ProviderShortcut') {
    $function = $ast.Find({ param($node)
        $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name
    }, $true)
    . ([scriptblock]::Create($function.Extent.Text))
}
$single = Get-ProviderShortcutArguments @('-m','C:\Models\Cold model.gguf') 8080
$router = Get-ProviderShortcutArguments @('--port','9090','--offline','--models-dir','D:\GGUF') 9090
if ($single -cne '-m "C:\Models\Cold model.gguf"' -or $router -cne '--port "9090" --offline --models-dir "D:\GGUF"') {
    throw 'Shortcut would change the model arguments.'
}
foreach ($unsafe in @('--models-dir','C:\Models'), @('--model','C:\x.gguf','--api-key','secret'),
        @('-m','C:\x.gguf','--host','0.0.0.0'), @('-m','C:\x.gguf','--model','C:\b.gguf'),
        @('-m','C:\%NAME%.gguf'), @('-m','C:\x.gguf','--port','8000'), @('--models-preset','D:\local.ini')) {
    $refused = $false
    try { $null = Get-ProviderShortcutArguments $unsafe 8080 } catch { $refused = $true }
    if (-not $refused) { throw 'Unsafe startup options accepted.' }
}
$shortcut = @{TargetPath='C:\Apps\ollama app.exe'; Arguments=''; Hotkey=''; WindowStyle=1}
Assert-ProviderShortcut $shortcut $shortcut.TargetPath ''
$shortcut.Arguments = 'serve'
$refused = $false
try { Assert-ProviderShortcut $shortcut $shortcut.TargetPath '' } catch { $refused = $true }
if (-not $refused) { throw 'Foreign shortcut accepted.' }
Write-Output 'PASS: fixed vendor target, argument boundaries and rejected startup options'

# Real file operations in a temporary folder only. Native runs also use the Windows shortcut API.
& {
    foreach ($name in 'Get-ProviderLinkDigest','Set-ProviderLink','Get-OwnedProvider','Complete-ProviderReview') {
        $function = $ast.Find({ param($node)
            $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name
        }, $true)
        . ([scriptblock]::Create($function.Extent.Text))
    }
    function Get-ProviderFolder { return $root }
    function Get-ProviderHistory { return $root }
    function Get-ModelPrincipal { return $account }
    function Assert-ProviderPolicy { if ($blocked) { throw 'Disabled.' } }
    $blocked = $false
    $account = 'test/S-1-5-21'
    function Assert-OllamaPath($path,$directory) {
        if (-not $path.StartsWith($root) -or (Get-Item -LiteralPath $path).PSIsContainer -ne $directory) {
            throw 'Test escaped temporary folder.'
        }
    }
    if ($env:OS -ne 'Windows_NT') {
        function New-Object($ComObject) {
            $shell = [PSCustomObject]@{}
            $shell | Add-Member ScriptMethod CreateShortcut {
                param($path)
                $result = [PSCustomObject]@{ Path=$path; TargetPath=''; Arguments=''; Description=''; Hotkey=''; WindowStyle=1 }
                if (Test-Path -LiteralPath $path) { $result = [IO.File]::ReadAllText($path) | ConvertFrom-Json }
                $result | Add-Member ScriptMethod Save { [IO.File]::WriteAllText($this.Path, ($this | ConvertTo-Json -Compress)) }
                return $result
            }
            return $shell
        }
    }
    $root = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString('N'))
    $folder = [IO.Directory]::CreateDirectory($root)
    try {
        $target = Join-Path $root 'llama-server.exe'
        [IO.File]::WriteAllText($target, 'inert')
        $key = 'hcm-'+('a'*16)
        $path = Join-Path $root "$key.lnk"
        $review = @{ key=$key; principal=$account; port=8080; mode='single'; reference='example'; path=$path; enable=$true; target=$target; arguments=$single; description='HCM test' }
        $id = [Guid]::NewGuid().ToString('N')
        Set-ProviderLink $review $root $id
        $digest = Get-ManagedModelDigest $path
        $denied = $false
        try { Set-ProviderLink $review $root $id } catch { $denied = $true }
        if (-not $denied) { throw 'Duplicate startup change.' }
        $review.enable = $false
        $review.digest = 'incorrect'
        $denied = $false
        try { Set-ProviderLink $review $root ([Guid]::NewGuid().ToString('N')) } catch { $denied = $true }
        if (-not $denied -or (Get-ManagedModelDigest $path) -cne $digest) { throw 'Foreign link changed.' }
        $review.digest = $digest
        $off = [Guid]::NewGuid().ToString('N')
        Set-ProviderLink $review $root $off
        $review.template = Join-Path (Join-Path $root $off) 'original.lnk'
        $review.templateDigest = $digest
        if ((Test-Path -LiteralPath $path) -or (Get-ManagedModelDigest $review.template) -cne $digest) { throw 'Original was lost.' }
        $review.enable = $true
        Set-ProviderLink $review $root ([Guid]::NewGuid().ToString('N'))
        if ((Get-ManagedModelDigest $path) -cne $digest) { throw 'Vendor shortcut bytes changed.' }
        [IO.File]::Delete($target)
        $owned = Get-OwnedProvider $key 'paired'
        if ($owned.enable -or $owned.digest -cne $digest -or -not $owned.owned) { throw 'Missing offline receipt.' }
        foreach ($reason in 'policy','account','drift') {
            $blocked = $reason -eq 'policy'
            $account = if ($reason -eq 'account') { 'other' } else { $review.principal }
            if ($reason -eq 'drift') { [IO.File]::AppendAllText($path, 'changed') }
            $denied = $false
            try { $null = Get-OwnedProvider $key 'paired' } catch { $denied = $true }
            if (-not $denied) { throw "Accepted $reason." }
        }
        $denied = $false
        try { Set-ProviderLink $owned $root ([Guid]::NewGuid().ToString('N')) } catch { $denied = $true }
        if (-not $denied -or -not (Test-Path -LiteralPath $path)) { throw 'Removed changed entry.' }
        [IO.File]::Copy($review.template, $path, $true)
        Set-ProviderLink $owned $root ([Guid]::NewGuid().ToString('N'))
        if (Test-Path -LiteralPath $path) { throw 'Offline withdrawal failed.' }
    } finally { $folder.Delete($true) }
}
Write-Output 'PASS: temporary shortcut enable, stale review, exact withdrawal and reversal'

# Exercise confirmation and recheck against an isolated server and fixed paths on both shells.
& {
    $function = $ast.Find({ param($node)
        $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Start-ProviderReview'
    }, $true)
    . ([scriptblock]::Create($function.Extent.Text))
    function Connect-ManagedModel($server) { return [IO.MemoryStream]::new() }
    function Get-ModelPrincipal { return 'fixture/S-1-5-21' }
    function Get-ProviderStartup($server,$key,$pairing) {
        return @{ reference=$pairing; enable=$true; mode='single'; target='fixture'; path='fixture.lnk' }
    }
    function Write-HelperLine($session,$text,$next) { $session.result = $text | ConvertFrom-Json }
    $session = @{}
    $state = @{ fingerprint=('c' * 64) }
    $server = @{ pid=83; started='156'; sha256=('a' * 64) }
    $request = $server.Clone()
    $request.operation = 'startup-review'
    $request.principal = Get-ModelPrincipal
    $request.key = 'hcm-' + ('a' * 16)
    Start-ProviderReview $session $state $server $request
    if ($session.result.enabled -or $session.result.reference -cne $state.fingerprint) { throw 'Startup status missing.' }
    $request.operation = 'startup-change'
    $request.reference = $session.result.reference
    $request.transaction = 'c' * 32
    $request.seconds = 30
    $request.enable = $true
    foreach ($change in @{pid=42},@{started='158'},@{principal='another'},@{enable=$false},
             @{transaction='../bad'},@{seconds=0},@{reference=('d' * 64)}) {
        $bad = $request.Clone()
        foreach ($k in $change.Keys) { $bad[$k] = $change[$k] }
        $denied = $false
        try { Start-ProviderReview $session $state $server $bad } catch { $denied = $true }
        if (-not $denied -or $state.confirming) { throw 'Wrong startup review reached confirmation.' }
    }
}
Write-Output 'PASS: paired startup review refuses changed server, login, window, direction or deadline'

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
