# Windows-side WSL integration for the local desktop workflow.
[CmdletBinding(SupportsShouldProcess, ConfirmImpact='Medium', DefaultParameterSetName='Setup')]
param(
    [Parameter(ParameterSetName='Setup', Mandatory)][switch]$Setup,
    [Parameter(ParameterSetName='Run', Mandatory)][switch]$Run,
    [Parameter(ParameterSetName='Open', Mandatory)][switch]$Open,
    [Parameter(ParameterSetName='Uninstall', Mandatory)][switch]$Uninstall,
    [Parameter(ParameterSetName='ManagedModel', Mandatory)][switch]$ManagedModel,
    [Parameter(ParameterSetName='Setup', Mandatory)][Parameter(ParameterSetName='Run', Mandatory)][Parameter(ParameterSetName='Open', Mandatory)]
    [Parameter(ParameterSetName='Uninstall', Mandatory)]
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')][string]$Distro
)
$ErrorActionPreference = 'Stop'
function Warn-RetiredModel([string]$path) {
    if (Test-Path -LiteralPath $path) {
        Write-Warning 'Saved model startup is retired. Start LM Studio separately and review Local access in HCM.'
    }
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

# Model servers this window can show. The owner confirms each program before HCM can use it.
$modelProducts = @{ 'LM Studio.exe' = 'windows-lmstudio'; 'ollama.exe' = 'windows-ollama'; 'llama-server.exe' = 'windows-llama-cpp' }
$modelNames = @{ 'windows-lmstudio' = 'LM Studio'; 'windows-ollama' = 'Ollama'; 'windows-llama-cpp' = 'llama.cpp' }

function Get-ModelListeners {
    # A failed lookup must never look like an empty one.
    $found = @(Get-NetTCPConnection -State Listen -ErrorAction Stop)
    return @($found | ForEach-Object { @{ address = [string]$_.LocalAddress; port = [int]$_.LocalPort; pid = [int]$_.OwningProcess } })
}

function Get-ModelProcess([int]$id) {
    $process = Get-Process -Id $id -ErrorAction Stop
    if (-not $process.Path -or -not $modelProducts.ContainsKey([IO.Path]::GetFileName($process.Path))) { return $null }
    $native = Get-CimInstance Win32_Process -Filter "ProcessId = $id"
    $owner = Invoke-CimMethod -InputObject $native -MethodName GetOwnerSid
    if ($owner.ReturnValue -ne 0 -or $owner.Sid -ne [Security.Principal.WindowsIdentity]::GetCurrent().User.Value) { return $null }
    return @{ path = $process.Path; started = [string]$process.StartTime.ToUniversalTime().Ticks }
}

function Get-ModelPrincipal {
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    return "$([Environment]::MachineName)/$sid"
}

function Get-ModelConnection([int]$port, [int]$remotePort) {
    return @(Get-NetTCPConnection -LocalPort $port -RemotePort $remotePort -State Established -ErrorAction SilentlyContinue |
        ForEach-Object { @{ address = [string]$_.LocalAddress; remote = [string]$_.RemoteAddress; pid = [int]$_.OwningProcess } })
}

function Test-ModelApi([int]$port) {
    # A plain request for the model list, without a key. It tells the API apart from the program's other ports.
    $client = [Net.Sockets.TcpClient]::new([Net.Sockets.AddressFamily]::InterNetwork)
    try {
        if (-not $client.ConnectAsync([Net.IPAddress]::Loopback, $port).Wait(800)) { return $false }
        $client.ReceiveTimeout = 2000
        $stream = $client.GetStream()
        $request = [Text.Encoding]::ASCII.GetBytes("GET /v1/models HTTP/1.1`r`nHost: 127.0.0.1:$port`r`nConnection: close`r`n`r`n")
        $stream.Write($request, 0, $request.Length)
        $buffer = [byte[]]::new(12)
        $read = 0
        while ($read -lt 12 -and ($count = $stream.Read($buffer, $read, 12 - $read)) -gt 0) { $read += $count }
        return [Text.Encoding]::ASCII.GetString($buffer, 0, $read) -cmatch '^HTTP/1\.[01] (200|401|403)$'
    } catch { return $false } finally { $client.Dispose() }
}

function Test-LoopbackOnly($listeners, [int]$port) {
    $bound = @($listeners | Where-Object { $_.port -eq $port })
    return $bound.Count -eq 1 -and $bound[0].address -eq '127.0.0.1'
}

function Find-ModelServers($known) {
    $listeners = @(Get-ModelListeners)
    $servers = [Collections.Generic.List[object]]::new()
    $processes = @{}
    foreach ($listener in $listeners) {
        if (-not $processes.ContainsKey($listener.pid)) {
            $processes[$listener.pid] = try { Get-ModelProcess $listener.pid } catch { $null }
        }
        $process = $processes[$listener.pid]
        if (-not $process) { continue }
        $source = $modelProducts[[IO.Path]::GetFileName($process.path)]
        if (-not $source -or @($servers | Where-Object { $_.port -eq $listener.port }).Count) { continue }
        $old = @($known | Where-Object { $_.pid -eq $listener.pid -and $_.started -ceq $process.started -and $_.port -eq $listener.port })
        if ($old.Count) { $servers.Add($old[0]); continue }
        if (-not (Test-ModelApi $listener.port)) { continue }
        # Windows keeps a running program's file locked, so its digest holds while this process runs.
        $servers.Add(@{ id = "$source/$($listener.port)"; source = $source; path = $process.path; port = $listener.port
                        pid = $listener.pid; started = $process.started; sha256 = Get-ManagedModelDigest $process.path })
    }
    return ,$servers
}

function Get-ModelMark($server) { return "$($server.source)|$($server.path)|$($server.sha256)|$($server.port)" }

function Show-ModelServer($server) {
    Write-Host ''
    Write-Host "  $($modelNames[$server.source])"
    Write-Host "  Program   $($server.path)"
    Write-Host "  SHA-256   $($server.sha256)"
    Write-Host "  Address   127.0.0.1:$($server.port)"
}

function Get-ModelReport($servers, $confirmed, $ports) {
    # Every listener on each requested port, whichever program owns it now.
    $listeners = @(Get-ModelListeners)
    $bindings = @{}
    foreach ($port in $ports) { $bindings["$port"] = @($listeners | Where-Object { $_.port -eq $port } | ForEach-Object { $_.address }) }
    $linkDigest = try { Get-ManagedModelDigest (Get-LinkProgram) } catch { $null }
    $principal = Get-ModelPrincipal
    $listed = @($servers | Where-Object { $confirmed.Contains((Get-ModelMark $_)) } | ForEach-Object {
        $server = $_
        @{ id = $server.id; source = $server.source; path = $server.path; sha256 = $server.sha256; port = $server.port
           pid = $server.pid; started = $server.started; principal = $principal
           linkDigest = $(if ($server.source -ceq 'windows-lmstudio') { $linkDigest })
           listeners = @($listeners | Where-Object { $_.port -eq $server.port } | ForEach-Object { $_.address }) }
    })
    return @{ servers = $listed; bindings = $bindings }
}

function Connect-ManagedModel($server) {
    $client = [Net.Sockets.TcpClient]::new([Net.Sockets.AddressFamily]::InterNetwork)
    try {
        # A large system buffer would hide a server that has stopped reading.
        $client.SendBufferSize = 65536
        $client.Connect([Net.IPAddress]::Loopback, $server.port)
        $binding = @(Get-ModelConnection $server.port $client.Client.LocalEndPoint.Port)
        $listeners = @(Get-ModelListeners)
        $process = Get-ModelProcess $server.pid
        if ($binding.Count -ne 1 -or $binding[0].address -ne '127.0.0.1' -or $binding[0].remote -ne '127.0.0.1' -or
            $binding[0].pid -ne $server.pid -or -not (Test-LoopbackOnly $listeners $server.port) -or -not $process -or
            $process.path -cne $server.path -or $process.started -cne $server.started) {
            throw 'The connected socket is outside the confirmed model program.'
        }
        return $client
    } catch {
        $client.Dispose()
        throw
    }
}

function Get-ForwardingProblem {
    $file = Join-Path $env:USERPROFILE '.wslconfig'
    if ((Test-Path -LiteralPath $file) -and
        [IO.File]::ReadAllText($file) -match '(?im)^\s*localhostForwarding\s*=\s*false\s*(?:[;#].*)?$') {
        return "WSL is set to block this connection. Remove the line localhostForwarding=false from $file, save your work, run wsl --shutdown and reopen Ubuntu."
    }
    return $null
}

function Write-HelperLine($session, [string]$text, [string]$next) {
    $bytes = [Text.Encoding]::UTF8.GetBytes($text + "`n")
    $session.stage = $next
    $session.task = $session.tls.WriteAsync($bytes, 0, $bytes.Length)
}

function Read-HelperLine($session, [string]$next) {
    $session.stage = $next
    $session.task = $session.tls.ReadAsync($session.buffer, 0, 4096)
}

function Get-HelperLine($session) {
    # HCM waits for an answer after every line, so a line always arrives complete and alone.
    $count = $session.task.Result
    if ($count -lt 1 -or $session.buffer[$count - 1] -ne 10) { throw 'The connection ended.' }
    return [Text.Encoding]::UTF8.GetString($session.buffer, 0, $count - 1)
}

function Get-OllamaDelta([string]$text) {
    # Change only the one JSON value. Refuse duplicates, escaped names and
    # composite values instead of reserializing an unrecognized configuration.
    $value = $text | ConvertFrom-Json -ErrorAction Stop
    if ($value -isnot [PSCustomObject] -or $text -notmatch '(?s)^\s*\{.*\}\s*$') { throw 'Check server.json.' }
    $keys = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    $members = [regex]::Matches($text, '(?s)\G(?:\s*\{\s*|\s*,\s*)"([a-zA-Z0-9_-]+)"\s*:\s*(true|false|null|-?\d+(?:\.\d+)?|"(?:[^"\\]|\\.)*")')
    $end = 0
    $target = $null
    foreach ($member in $members) {
        $key = $member.Groups[1].Value
        if (-not $keys.Add($key)) { throw 'Duplicate setting.' }
        if ($key -eq 'disable_ollama_cloud') {
            if ($key -cne 'disable_ollama_cloud' -or $member.Groups[2].Value -cnotin 'true','false') { throw 'Unexpected setting.' }
            $target = $member.Groups[2]
        }
        $end = $member.Index + $member.Length
    }
    if (($end -eq 0 -and $text -notmatch '^\s*\{\s*\}\s*$') -or
        ($end -gt 0 -and $text.Substring($end) -notmatch '^\s*\}\s*$')) { throw 'Unsupported server.json.' }
    if ($target) { return $text.Remove($target.Index,$target.Length).Insert($target.Index,'true') }
    $separator = if ($end) { ',' } else { '' }
    return $text.Insert($text.LastIndexOf('}'), $separator + '"disable_ollama_cloud":true')
}

function Assert-OllamaPath([string]$path, [bool]$directory) {
    $item = Get-Item -LiteralPath $path -Force -ErrorAction Stop
    if ($item.PSIsContainer -ne $directory -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $item.LinkType -or (-not $directory -and $item.Length -gt 65536)) { throw 'Unsafe Ollama path.' }
    $acl = Get-Acl -LiteralPath $path -ErrorAction Stop
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -cne $sid) { throw 'Check ownership.' }
    foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -eq 'Allow' -and $rule.IdentityReference.Value -notin $sid,'S-1-5-18','S-1-5-32-544') {
            throw 'The Ollama account folder is shared.'
        }
    }
}

function Get-OllamaSettings {
    $homePath = [Environment]::GetFolderPath('UserProfile')
    if ($homePath -cne $env:USERPROFILE -or $homePath -notmatch '^[a-z]:\\' -or
        [IO.DriveInfo]::new([IO.Path]::GetPathRoot($homePath)).DriveType -ne 'Fixed') { throw 'Check the Windows profile.' }
    $folder = Join-Path $homePath '.ollama'
    Assert-OllamaPath $homePath $true
    Assert-OllamaPath $folder $true
    $path = Join-Path $folder 'server.json'
    $utf8 = [Text.UTF8Encoding]::new($false,$true)
    $text = '{}'
    $before = $null
    if (@([IO.Directory]::EnumerateFileSystemEntries($folder,'server.json')).Count) {
        Assert-OllamaPath $path $false
        $before = [IO.File]::ReadAllBytes($path)
        $text = $utf8.GetString($before)
    }
    return @{ path = $path; before = $before; after = $utf8.GetBytes((Get-OllamaDelta $text)) }
}

function Save-OllamaSettings($review) {
    $now = Get-OllamaSettings
    if ($now.path -cne $review.path -or -not [Collections.StructuralComparisons]::StructuralEqualityComparer.Equals($now.before,$review.before) -or
        -not [Collections.StructuralComparisons]::StructuralEqualityComparer.Equals($now.after,$review.after)) { throw 'The setting changed.' }
    if ([Collections.StructuralComparisons]::StructuralEqualityComparer.Equals($now.before,$now.after)) { return }
    $temp = $now.path + '.hcm-' + [guid]::NewGuid().ToString('N')
    $backup = $temp + '.before'
    $stream = [IO.File]::Open($temp, 'CreateNew', 'Write', 'None')
    try {
        Assert-OllamaPath $temp $false
        $stream.Write($now.after,0,$now.after.Length)
        $stream.Flush($true)
    } finally { $stream.Dispose() }
    if ($null -eq $now.before) {
        [IO.File]::Move($temp,$now.path)
    } else {
        [IO.File]::Replace($temp,$now.path,$backup)
        Assert-OllamaPath $backup $false
        if (-not [Collections.StructuralComparisons]::StructuralEqualityComparer.Equals([IO.File]::ReadAllBytes($backup),$now.before)) {
            if ([Collections.StructuralComparisons]::StructuralEqualityComparer.Equals([IO.File]::ReadAllBytes($now.path),$now.after)) {
                [IO.File]::Replace($backup,$now.path,$temp)
            }
            throw 'Concurrent Ollama edit.'
        }
    }
    $actual = Get-OllamaSettings
    if (-not [Collections.StructuralComparisons]::StructuralEqualityComparer.Equals($actual.before,$now.after)) { throw 'Check the retained setting.' }
}

function Get-ProviderShortcutArguments([string[]]$options, [int]$port) {
    # Quote each validated token separately. Never copy command lines or API keys.
    $seen = @{}
    $quoted = [Collections.Generic.List[string]]::new()
    $aliases = @{ '-m' = '--model'; '-c' = '--ctx-size'; '-ngl' = '--gpu-layers'; '-a' = '--alias' }
    for ($i = 0; $i -lt $options.Count; $i++) {
        $flag = $options[$i]
        $name = if ($aliases.ContainsKey($flag)) { $aliases[$flag] } else { $flag }
        if ($seen.ContainsKey($name) -or $flag -cne $flag.ToLowerInvariant()) { throw 'Repeated or unknown option.' }
        $seen[$name] = $true
        $quoted.Add($flag)
        if ($name -cin '--offline','--no-webui','--no-cache-prompt','--no-agent','--models-autoload','--embeddings') { continue }
        if (++$i -ge $options.Count) { throw 'Missing server option.' }
        $value = $options[$i]
        if ($name -cin '--model','--models-dir') {
            if ($value -notmatch '^[A-Za-z]:\\' -or $value -match '[%"\x00-\x1f]|\\$|\\\.\.?\\' -or
                ($name -ceq '--model' -and $value -notmatch '\.gguf$')) { throw 'Check the local model path.' }
        } elseif ($name -cin '--ctx-size','--gpu-layers','--port','--models-max','--cache-ram','--threads') {
            if ($value -cnotmatch '^[0-9]{1,9}$') { throw 'Check the numeric option.' }
        } elseif ($name -ceq '--alias') {
            if ($value -cnotmatch '^[a-zA-Z0-9._:-]+$') { throw 'Check the model alias.' }
        } elseif ($name -cne '--host' -or $value -cne '127.0.0.1') { throw 'Only supported local options without credentials are allowed.' }
        $quoted.Add('"' + $value + '"')
        $seen[$name] = $value
    }
    $actual = if ($seen.ContainsKey('--port')) { [int]$seen['--port'] } else { 8080 }
    if ($actual -ne $port -or $port -lt 1 -or $port -gt 65535 -or
        $seen.ContainsKey('--model') -eq $seen.ContainsKey('--models-dir') -or
        ($seen.ContainsKey('--models-dir') -and (-not $seen['--offline'] -or $seen.ContainsKey('--alias')))) {
        throw 'Check the serving port, single model or offline router.'
    }
    return ($quoted -join ' ')
}

function Assert-ProviderShortcut($shortcut, $target, $arguments) {
    if ($shortcut.TargetPath -ine $target -or $shortcut.Arguments -cne $arguments -or
        $shortcut.Hotkey -or $shortcut.WindowStyle -ne 1) { throw 'Different startup shortcut. Review it in Windows.' }
}

function Get-ProviderLinkDigest($shell, $path, $target, $arguments) {
    Assert-OllamaPath $path $false
    $before = Get-ManagedModelDigest $path
    Assert-ProviderShortcut ($shell.CreateShortcut($path)) $target $arguments
    if ($before -cne (Get-ManagedModelDigest $path)) { throw 'Shortcut changed. Review startup again.' }
    return $before
}

function Set-ProviderLink($review, $folder, $transaction) {
    # Only native review data reaches this function. Never load paths or commands from the wire.
    if ($transaction -cnotmatch '^[a-f0-9]{32}$') { throw 'Invalid startup review.' }
    Assert-OllamaPath $folder $true
    $journal = Join-Path $folder $transaction
    [void](New-Item -ItemType Directory -Path $journal -ErrorAction Stop)
    Assert-OllamaPath $journal $true
    $shell = New-Object -ComObject WScript.Shell
    $path = $review.path
    $target = $review.target
    $arguments = $review.arguments
    $private = Join-Path $journal 'original.lnk'
    $intent = @{ identity = $review.reference; before = $review.digest; enable = $review.enable }
    [IO.File]::WriteAllText((Join-Path $journal 'intent.json'), ($intent | ConvertTo-Json -Compress))
    if (-not $review.enable) {
        if ($review.owned) {
            Assert-OllamaPath $path $false
            if ((Get-ManagedModelDigest $path) -cne $review.digest) { throw 'Shortcut changed.' }
        } elseif ((Get-ProviderLinkDigest $shell $path $target $arguments) -cne $review.digest) { throw 'Shortcut changed.' }
        [IO.File]::Move($path, $private)
        try {
            Assert-OllamaPath $private $false
            if ((Get-ManagedModelDigest $private) -cne $review.digest) { throw 'Different shortcut.' }
        } catch {
            if (-not (Test-Path -LiteralPath $path)) { [IO.File]::Move($private, $path) }
            throw
        }
        if (Test-Path -LiteralPath $path) { throw 'Another startup shortcut appeared.' }
        return
    }
    $staged = Join-Path $journal 'new.lnk'
    if ($review.template) {
        [IO.File]::Copy($review.template, $staged)
    } else {
        $shortcut = $shell.CreateShortcut($staged)
        $shortcut.TargetPath = $target
        $shortcut.Arguments = $arguments
        $shortcut.Description = "HCM provider $transaction"
        $shortcut.Save()
    }
    $expected = Get-ProviderLinkDigest $shell $staged $target $arguments
    if ($review.template -and $expected -cne $review.templateDigest) { throw 'Vendor template changed.' }
    [IO.File]::WriteAllText((Join-Path $journal 'expected.sha256'), $expected)
    $receipt = @{ principal=$review.principal; key=$review.key; mode=$review.mode; port=$review.port; digest=$expected }
    [IO.File]::WriteAllText((Join-Path $journal 'owned.json'), ($receipt | ConvertTo-Json -Compress))
    [IO.File]::Move($staged, $path)
    if ((Get-ProviderLinkDigest $shell $path $target $arguments) -cne $expected) { throw 'Review startup in Windows.' }
}

function Assert-ProviderProgram([string]$path) {
    if ($path -notmatch '^[A-Za-z]:\\' -or [IO.Path]::GetFullPath($path) -cne $path -or
        [IO.DriveInfo]::new([IO.Path]::GetPathRoot($path)).DriveType -ne 'Fixed') {
        throw 'Use a local provider installation.'
    }
    $item = Get-Item -LiteralPath $path -Force -ErrorAction Stop
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $trusted = @($sid,'S-1-5-18','S-1-5-32-544','S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')
    while ($item -and $item.FullName -ne $item.PSDrive.Root) {
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Review provider links.' }
        $acl = Get-Acl -LiteralPath $item.FullName -ErrorAction Stop
        if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin $trusted) { throw 'Check provider ownership.' }
        foreach ($rule in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
            if ($rule.AccessControlType -eq 'Allow' -and $rule.IdentityReference.Value -notin $trusted -and
                -not ($rule.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) -and
                ($rule.FileSystemRights -band [Security.AccessControl.FileSystemRights]'Write,Delete,ChangePermissions,TakeOwnership,DeleteSubdirectoriesAndFiles')) {
                throw 'Other accounts can change the program.'
            }
        }
        $item = if ($item.PSIsContainer) { $item.Parent } else { $item.Directory }
    }
}

function Get-ProviderHistory($key, $create) {
    $dir = [Environment]::GetFolderPath('LocalApplicationData')
    foreach ($name in 'hermes-config-manager', "startup-$key") {
        $dir = Join-Path $dir $name
        if ($create -and -not (Test-Path -LiteralPath $dir)) { [void](New-Item -ItemType Directory -Path $dir) }
        Assert-OllamaPath $dir $true
    }
    return $dir
}

function Assert-ProviderOwnership($key, $digest, $description) {
    $dir = Get-ProviderHistory $key $false
    if ($description -cnotmatch '^HCM provider ([a-f0-9]{32})$') { throw 'Check the shortcut owner.' }
    $journal = Join-Path $dir $Matches[1]
    Assert-OllamaPath $journal $true
    $expected = Join-Path $journal 'expected.sha256'
    Assert-OllamaPath $expected $false
    if ([IO.File]::ReadAllText($expected) -cne $digest) { throw 'The shortcut was edited outside HCM.' }
}

function Assert-ProviderPolicy($file, $product) {
    # Query Explorer policy only. Disabled and unknown approval states require Windows Settings.
    foreach ($hive in [Microsoft.Win32.Registry]::CurrentUser,[Microsoft.Win32.Registry]::LocalMachine) {
        foreach ($key in 'Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder',
                         'Software\Microsoft\Windows\CurrentVersion\Policies\Explorer',
                         'Software\Policies\Microsoft\Windows\Explorer',
                         'Software\Microsoft\Windows\CurrentVersion\Run',
                         'Software\Microsoft\Windows\CurrentVersion\RunOnce') {
            $item = $hive.OpenSubKey($key)
            if (-not $item) { continue }
            try {
                if ($key.EndsWith('StartupFolder')) {
                    $bytes = $item.GetValue($file)
                    if ($null -ne $bytes -and ($bytes -isnot [byte[]] -or $bytes.Length -ne 12 -or $bytes[0] -ne 2)) {
                        throw 'Review disabled startup in Windows Settings.'
                    }
                } elseif ($key.EndsWith('Explorer')) {
                    if ($item.GetValueNames() -match 'Startup|DisableLocalMachineRun|DisableCurrentUserRun') {
                        throw 'Review Windows startup policy.'
                    }
                } else {
                    foreach ($name in $item.GetValueNames()) {
                        if ([string]$item.GetValue($name) -match [regex]::Escape($product)) {
                            throw 'Another startup setting controls this provider.'
                        }
                    }
                }
            } finally { $item.Close() }
        }
    }
}

function Get-ProviderFolder {
    $profilePath = [Environment]::GetFolderPath('UserProfile')
    $local = [Environment]::GetFolderPath('LocalApplicationData')
    $startupFolder = [Environment]::GetFolderPath('Startup')
    if ($startupFolder -ine (Join-Path $profilePath 'AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup') -or
        $local -ine (Join-Path $profilePath 'AppData\Local') -or
        [IO.DriveInfo]::new([IO.Path]::GetPathRoot($local)).DriveType -ne 'Fixed') { throw 'Check redirected Windows folders.' }
    foreach ($folder in $startupFolder,$local) {
        $current = $folder
        while ($current -ine $profilePath) {
            Assert-OllamaPath $current $true
            $current = Split-Path -Parent $current
        }
    }
    return $startupFolder
}

function Get-OwnedProvider($key, $pairing) {
    if ($key -cnotmatch '^hcm-[a-f0-9]{16}$') { throw 'Unknown provider name.' }
    $folder = Get-ProviderHistory $key $false
    $startupFolder = Get-ProviderFolder
    $owner = Get-ModelPrincipal
    foreach ($tx in [IO.Directory]::EnumerateDirectories($folder)) {
        if ([IO.Path]::GetFileName($tx) -cnotmatch '^[a-f0-9]{32}$') { continue }
        Assert-OllamaPath $tx $true
        $file = Join-Path $tx 'owned.json'
        if (-not (Test-Path -LiteralPath $file)) { continue }
        Assert-OllamaPath $file $false
        $saved = [IO.File]::ReadAllText($file) | ConvertFrom-Json
        if ($saved.principal -cne $owner -or $saved.key -cne $key -or
            $saved.mode -cnotin 'serve','single','router' -or $saved.port -lt 1 -or $saved.port -gt 65535) { continue }
        $name = if ($saved.mode -ceq 'serve') { 'Ollama.lnk' } else { "$key.lnk" }
        $path = Join-Path $startupFolder $name
        if (-not (Test-Path -LiteralPath $path)) { continue }
        Assert-OllamaPath $path $false
        $digest = Get-ManagedModelDigest $path
        if ($saved.digest -cne $digest) { continue }
        $product = if ($saved.mode -ceq 'serve') { 'ollama' } else { 'llama-server' }
        Assert-ProviderPolicy $name $product
        $review = [ordered]@{ path=$path; digest=$digest; enable=$false; owned=$true; key=$key
            pairing=$pairing; principal=$owner; mode=$saved.mode; port=$saved.port; target=$name }
        return Complete-ProviderReview $review
    }
    throw 'No unchanged provider shortcut was found. Check startup in Windows.'
}

function Get-OwnedProviders {
    $base = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'hermes-config-manager'
    if (-not (Test-Path -LiteralPath $base)) { return }
    Assert-OllamaPath $base $true
    foreach ($folder in [IO.Directory]::EnumerateDirectories($base,'startup-hcm-*')) {
        $name = [IO.Path]::GetFileName($folder)
        if ($name -cmatch '^startup-(hcm-[a-f0-9]{16})$') {
            $key = $Matches[1]
            try {
                $review = Get-OwnedProvider $key ''
                @{ key=$key; mode=$review.mode; port=$review.port }
            } catch { continue }
        }
    }
}

function Get-ProviderStartup($server, $key, $pairing) {
    if ($key -cnotmatch '^hcm-[0-9a-f]{16}$' -or $server.source -cnotin 'windows-ollama','windows-llama-cpp') {
        throw 'Check the selected startup provider.'
    }
    $startupFolder = Get-ProviderFolder
    $local = [Environment]::GetFolderPath('LocalApplicationData')
    $shell = New-Object -ComObject WScript.Shell
    $template = $null
    $templateDigest = $null
    $target = $server.path
    Assert-ProviderProgram $server.path
    $launch = Get-ServerLaunch $server
    if ((Get-ManagedModelDigest $server.path) -cne $server.sha256) { throw 'Provider executable changed.' }
    if ($server.source -ceq 'windows-ollama') {
        $product = 'ollama'
        $file = 'Ollama.lnk'
        $base = Join-Path $local 'Programs\Ollama'
        if ($server.path -ine (Join-Path $base 'ollama.exe') -or $server.port -ne 11434 -or
            (Test-Path -LiteralPath (Join-Path $local 'Ollama\updates'))) { throw 'Check the installed Ollama version and pending updates.' }
        Assert-OllamaPath $base $true
        Assert-OllamaPath (Join-Path $base 'lib') $true
        $template = Join-Path $base 'lib\Ollama.lnk'
        $target = Join-Path $base 'ollama app.exe'
        Assert-ProviderProgram $target
        $arguments = ''
        $templateDigest = Get-ProviderLinkDigest $shell $template $target $arguments
        $mode = 'serve'
    } else {
        $product = 'llama-server'
        $file = "$key.lnk"
        $arguments = Get-ProviderShortcutArguments $launch.options $server.port
        $mode = if ($launch.options -ccontains '--models-dir') { 'router' } else { 'single' }
    }
    foreach ($scope in 'User','Machine') {
        if ([Environment]::GetEnvironmentVariables($scope).Keys -match '^(OLLAMA_|LLAMA_|GGML_|HF_)') {
            throw 'Check persistent provider overrides in Windows.'
        }
    }
    Assert-ProviderPolicy $file $product
    $path = Join-Path $startupFolder $file
    $description = "HCM provider $key"
    $digest = $null
    if (Test-Path -LiteralPath $path) {
        $digest = Get-ProviderLinkDigest $shell $path $target $arguments
        if ($template) {
            if ($digest -cne $templateDigest) { throw 'The installed Ollama shortcut changed.' }
        } else {
            Assert-ProviderOwnership $key $digest ($shell.CreateShortcut($path).Description)
        }
    }
    $review = [ordered]@{ key=$key; port=$server.port; pairing=$pairing; path=$path; target=$target; arguments=$arguments; description=$description
        template=$template; templateDigest=$templateDigest; digest=$digest; enable=($null -eq $digest)
        mode=$mode; principal=(Get-ModelPrincipal); program=(Get-ManagedModelDigest $target)
        server=(Get-ModelMark $server); pid=$server.pid; started=$server.started }
    return Complete-ProviderReview $review
}

function Complete-ProviderReview($review) {
    $hash = [Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes(($review | ConvertTo-Json -Compress))
        $review.reference = [BitConverter]::ToString($hash.ComputeHash($bytes)).Replace('-', '').ToLowerInvariant()
    } finally { $hash.Dispose() }
    return $review
}

function Start-ProviderReview($session, $state, $server, $request) {
    if ($null -eq $server) {
        $review = Get-OwnedProvider $request.key $state.fingerprint
    } else {
        if ($server.pid -ne $request.pid -or $server.started -cne $request.started -or
            $server.sha256 -cne $request.sha256 -or $request.principal -cne (Get-ModelPrincipal)) {
            throw 'Server changed. Review startup again.'
        }
        (Connect-ManagedModel $server).Dispose()
        $review = Get-ProviderStartup $server $request.key $state.fingerprint
    }
    if ($request.operation -ceq 'startup-review') {
        $result = @{ reference=$review.reference; enabled=(-not $review.enable); mode=$review.mode; transaction=$null }
        Write-HelperLine $session ($result | ConvertTo-Json -Compress) 'finish'
        return
    }
    if ($state.confirming -or $request.reference -cne $review.reference -or $request.enable -isnot [bool] -or
        $request.enable -ne $review.enable -or $request.transaction -cnotmatch '^[0-9a-f]{32}$' -or
        $request.seconds -lt 2 -or $request.seconds -gt 90) { throw 'Review startup in HCM again.' }
    $session.deadline = [DateTime]::UtcNow.AddSeconds([int]$request.seconds - 1)
    $session.server = $server
    $session.startup = $request
    $session.state = $state
    $state.confirming = $true
    $verb = if ($review.enable) { 'Enable' } else { 'Disable' }
    Write-Host "$verb at sign-in for $env:USERNAME on port $($review.port)?"
    Write-Host "Program: $($review.target)"
    Write-Host "Shortcut: $($review.path)"
    if ($review.enable -and $review.mode -ceq 'single') {
        Write-Host 'This model normally loads at sign-in and occupies memory until the server stops.'
    }
    Write-Host 'Running servers and assignments stay unchanged. Press Y to confirm or N to cancel.'
    $session.stage = 'startup'
    $session.watch = $session.tls.ReadAsync($session.buffer,0,1)
    $session.task = [Threading.Tasks.Task]::Delay(100)
}

function Confirm-ProviderStartup($session, $state) {
    if (-not [Console]::KeyAvailable) { $session.task = [Threading.Tasks.Task]::Delay(100); return }
    if ([Console]::ReadKey($true).KeyChar -notin @('Y','y')) { throw 'Cancelled.' }
    $request = $session.startup
    $server = $session.server
    if ($null -eq $server) {
        $review = Get-OwnedProvider $request.key $state.fingerprint
    } else {
        (Connect-ManagedModel $server).Dispose()
        $review = Get-ProviderStartup $server $request.key $state.fingerprint
    }
    if ($request.reference -cne $review.reference -or $session.watch.IsCompleted -or
        [DateTime]::UtcNow -ge $session.deadline) { throw 'Review expired.' }
    $root = Get-ProviderHistory $request.key $true
    Set-ProviderLink $review $root $request.transaction
    if ($null -eq $server) {
        if ($request.enable -or (Test-Path -LiteralPath $review.path)) { throw 'Check startup in Windows.' }
        $after = @{ enable=$true; reference=$review.reference; mode=$review.mode }
    } else {
        $after = Get-ProviderStartup $server $request.key $state.fingerprint
    }
    if ($after.enable -eq $request.enable) { throw 'Check provider startup in Windows.' }
    $result = @{ reference=$after.reference; enabled=(-not $after.enable); mode=$after.mode; transaction=$request.transaction }
    Write-Host 'Verified the sign-in shortcut. The running process was left alone.'
    Write-HelperLine $session ($result | ConvertTo-Json -Compress) 'finish'
}

function Start-OllamaChange($session, $state, $server, $request) {
    if ($server.source -cne 'windows-ollama' -or $request.pid -ne $server.pid -or $request.started -cne $server.started -or
        $request.sha256 -cne $server.sha256 -or $request.principal -cne (Get-ModelPrincipal) -or
        $state.confirming -or $request.seconds -lt 2 -or $request.seconds -gt 90) { throw 'Check the assignment.' }
    $session.deadline = [DateTime]::UtcNow.AddSeconds([int]$request.seconds - 1)
    $session.model = Connect-ManagedModel $server
    $null = Get-ServerLaunch $server
    if (-not [HcmServerOptions]::NoOverrides($server.pid,[long]$server.started,$server.path)) { throw 'Check the cloud override.' }
    $session.settings = Get-OllamaSettings
    $session.server = $server
    $session.state = $state
    $state.confirming = $true
    Write-Host "Disable Ollama cloud for $env:USERNAME, all clients, server 127.0.0.1:$($server.port)?"
    Write-Host 'Only disable_ollama_cloud in .ollama\server.json changes. Restart Ollama yourself. Withdrawal leaves this setting in place.'
    Write-Host 'Press D to disable cloud or N to cancel.'
    $session.stage = 'disable'
    $session.watch = $session.tls.ReadAsync($session.buffer, 0, 1)
    $session.task = [Threading.Tasks.Task]::Delay(100)
}

function Initialize-ServerOptions {
    if ('HcmServerOptions' -as [type]) { return }
    # Only native 64-bit servers of the confirmed user. Win32_Process gives the
    # command line but not the running process's inherited provider overrides.
    # Return a yes/no decision only. No option values or environment leave here.
    Add-Type -TypeDefinition @'
using System;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
public static class HcmServerOptions {
    [DllImport("shell32.dll", CharSet=CharSet.Unicode)]
    private static extern IntPtr CommandLineToArgvW(string text, out int count);
    [DllImport("kernel32.dll")]
    private static extern IntPtr LocalFree(IntPtr memory);
    public static string[] Split(string line) {
        int n;
        IntPtr a = CommandLineToArgvW(line, out n);
        if (a == IntPtr.Zero) throw new InvalidOperationException();
        try {
            if (n < 1 || n > 100) throw new InvalidOperationException();
            string[] args = new string[n];
            for (int i=0;i<n;i++) args[i]=Marshal.PtrToStringUni(Marshal.ReadIntPtr(a,i*IntPtr.Size));
            return args;
        } finally { LocalFree(a); }
    }
    [DllImport("kernel32.dll")] private static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
    [DllImport("kernel32.dll")] private static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32.dll")] private static extern bool IsWow64Process(IntPtr h, out bool value);
    [DllImport("ntdll.dll")] private static extern int NtQueryInformationProcess(IntPtr h, int kind, [Out] long[] info, int size, out int returned);
    [DllImport("kernel32.dll")] private static extern bool ReadProcessMemory(IntPtr h, IntPtr address, [Out] byte[] data, IntPtr count, out IntPtr read);
    private static long Pointer(IntPtr h, long address) {
        byte[] b = new byte[8];
        IntPtr n;
        if (!ReadProcessMemory(h,new IntPtr(address),b,new IntPtr(8),out n) || n.ToInt64()!=8) throw new InvalidOperationException();
        return BitConverter.ToInt64(b,0);
    }
    public static bool NoOverrides(int pid, long started, string executable) {
        if (IntPtr.Size!=8 || !Environment.Is64BitOperatingSystem) return false;
        string name = System.IO.Path.GetFileName(executable).ToLowerInvariant();
        if (name!="llama-server.exe" && name!="ollama.exe") return false;
        IntPtr h=OpenProcess(0x410,false,pid);
        if (h==IntPtr.Zero) return false;
        byte[] block = new byte[4096];
        try {
            using (Process p=Process.GetProcessById(pid)) {
                bool wow;
                if (p.StartTime.ToUniversalTime().Ticks!=started || p.MainModule.FileName!=executable ||
                    !IsWow64Process(h,out wow) || wow) return false;
                long[] info=new long[6];
                int length;
                if (NtQueryInformationProcess(h,0,info,48,out length)!=0 || length!=48 || info[4]!=pid) return false;
                long parameters=Pointer(h,checked(info[1]+0x20));
                long env=Pointer(h,checked(parameters+0x80));
                long envStart=env;
                if (env<=0 || (env&1)!=0) return false;
                bool inName=true,empty=true;
                StringBuilder key = new StringBuilder();
                for (int i=0;i<256;i++) {
                    int size=(int)(4096-(env&4095));
                    IntPtr read;
                    if (!ReadProcessMemory(h,new IntPtr(env),block,new IntPtr(size),out read) || read.ToInt64()!=size) return false;
                    for (int offset=0;offset<size;offset+=2) {
                        char c=(char)BitConverter.ToUInt16(block,offset);
                        if (c==0) {
                            if (empty) return !p.HasExited && Pointer(h,parameters+0x80)==envStart;
                            if (inName) return false;
                            inName=true; empty=true; key.Length=0;
                        } else {
                            empty=false;
                            if (inName && c=='=') {
                                string k=key.ToString().ToUpperInvariant();
                                if (name=="llama-server.exe" && (k.StartsWith("LLAMA_") || k.StartsWith("GGML_") || k.StartsWith("HF_"))) return false;
                                if (name=="ollama.exe" && k=="OLLAMA_NO_CLOUD") return false;
                                inName=false;
                            } else if (inName && key.Length<64) key.Append(c);
                        }
                    }
                    env=checked(env+size);
                }
                return false;
            }
        } finally { Array.Clear(block,0,block.Length); CloseHandle(h); }
    }
}
'@
}

function Get-LlamaArguments($number, $worker) {
    if (-not [HcmServerOptions]::NoOverrides($number,[long]$worker.started,$worker.path)) { throw 'Check llama.cpp overrides.' }
    $info = Get-CimInstance Win32_Process -Filter "ProcessId = $number" -ErrorAction Stop
    $options = [HcmServerOptions]::Split($info.CommandLine)
    $safe = [Collections.Generic.List[string]]::new()
    for ($index=1; $index -lt $options.Length; $index++) {
        $flag = $options[$index]
        if ($flag -cin '--offline','--no-webui','--no-cache-prompt','--no-agent','--models-autoload','--embeddings') {
            $safe.Add($flag)
            continue
        }
        if ($flag -cnotin '-m','--model','--models-dir','--host','--port','--ctx-size','-c','--gpu-layers','-ngl',
            '--alias','-a','--models-max','--cache-ram','--threads','--api-key') { throw 'Unsupported llama.cpp option.' }
        $index++
        if ($index -ge $options.Length) { throw 'Missing value.' }
        $value = $options[$index]
        if ($flag -cin '-m','--model','--models-dir') {
            if ($value -notmatch '^[A-Za-z]:\\' -or [IO.Path]::GetFullPath($value) -cne $value -or
                [IO.DriveInfo]::new([IO.Path]::GetPathRoot($value)).DriveType -ne 'Fixed') { throw 'Check local model path.' }
            $item = Get-Item -LiteralPath $value -ErrorAction Stop
            while ($item) {
                if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Check local model links.' }
                $item = if ($item.PSIsContainer) { $item.Parent } else { $item.Directory }
            }
        }
        $safe.Add($flag)
        if ($flag -ceq '--api-key') { $safe.Add('private-key-omitted') } else { $safe.Add($value) }
    }
    return ,$safe.ToArray()
}

function Get-ServerLaunch($server) {
    # Never include a command line, user setting or unrelated process in a helper report.
    $process = Get-ModelProcess $server.pid
    if (-not $process -or $process.path -cne $server.path -or $process.started -cne $server.started) {
        throw 'Server changed.'
    }
    $all = @(Get-CimInstance Win32_Process -Property ProcessId,ParentProcessId,Name,CreationDate -ErrorAction Stop)
    Initialize-ServerOptions
    $launches = @{}
    $members = @{}
    $pending = [Collections.Generic.Queue[int]]::new()
    $pending.Enqueue($server.pid)
    while ($pending.Count) {
        $number = $pending.Dequeue()
        if ($members.ContainsKey($number) -or $members.Count -ge 1024) { throw 'Unexpected worker tree.' }
        $worker = Get-ModelProcess $number
        if (-not $worker -or $worker.path -cne $server.path) { throw 'Unknown worker.' }
        if ($server.source -eq 'windows-llama-cpp') { $launches[$number] = Get-LlamaArguments $number $worker }
        $members[$number] = $worker.started
        foreach ($child in $all) {
            if ($child.ParentProcessId -eq $number -and $child.CreationDate.ToUniversalTime().Ticks -ge [long]$worker.started) {
                $pending.Enqueue([int]$child.ProcessId)
            }
        }
    }
    $rows = @($members.Keys | Sort-Object | ForEach-Object { @{ pid = $_; started = $members[$_] } })
    $native = Get-CimInstance Win32_Process -Filter "ProcessId = $($server.pid)" -ErrorAction Stop
    if (-not $native.CommandLine) { throw 'Missing server command.' }
    if ($server.source -eq 'windows-ollama') {
        $name = [regex]::Escape($server.path)
        if ($native.CommandLine -notmatch "^\s*(?:`"$name`"|$name|ollama(?:\.exe)?)\s+serve\s*$") { throw 'Check ollama serve.' }
        return @{ mode = 'serve'; members = $rows }
    }
    if ($server.source -eq 'windows-llama-cpp') {
        $children = @($launches.Keys | Where-Object { $_ -ne $server.pid } | ForEach-Object { @{ options = $launches[$_] } })
        return @{ options = $launches[$server.pid]; children = $children; members = $rows }
    }
    throw 'Unsupported server launch.'
}

function Get-ServerEvidence($session, $server, $request) {
    if ($server.source -notin 'windows-ollama','windows-llama-cpp' -or
        $server.pid -ne $request.pid -or $server.started -cne $request.started) { throw 'Wrong instance.' }
    $session.model = Connect-ManagedModel $server
    $launch = Get-ServerLaunch $server
    $survivor = $false
    $snapshot = @(Get-Process -ErrorAction Stop)
    foreach ($worker in $request.previous) {
        # Compare only the reviewed worker identities. Failed enumeration is not proof of exit.
        $list = @($snapshot | Where-Object { $_.Id -eq $worker.pid })
        foreach ($found in $list) {
            if ([string]$found.StartTime.ToUniversalTime().Ticks -ceq $worker.started) { $survivor = $true }
        }
    }
    (Connect-ManagedModel $server).Dispose()
    $answer = @{ principal = Get-ModelPrincipal; pid = $server.pid; started = $server.started; sha256 = $server.sha256
                 launch = $launch; survivor = $survivor; observed = [string][DateTime]::UtcNow.Ticks }
    Write-HelperLine $session ($answer | ConvertTo-Json -Depth 7 -Compress) 'finish'
}

function Get-LinkProgram {
    return [IO.Path]::Combine($env:USERPROFILE, '.lmstudio', 'bin', 'lms.exe')
}

function Start-LinkObservation($session, $server, $request) {
    if ($server.source -cne 'windows-lmstudio' -or $request.digest -cnotmatch '^[0-9a-f]{64}$' -or
        $server.pid -ne $request.pid -or $server.started -cne $request.started) { throw 'Wrong instance.' }
    $session.deadline = [DateTime]::UtcNow.AddSeconds(8)
    $path = Get-LinkProgram
    # Hold the reviewed binary read-only until the one-shot check finishes.
    $session.binary = [IO.File]::OpenRead($path)
    if ((Get-ManagedModelDigest $path) -cne $request.digest) { throw 'Review the LM Studio CLI.' }
    $session.model = Connect-ManagedModel $server
    $session.server = $server
    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $path
    $start.Arguments = "link status --json --port $($server.port)"
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardInput = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    if ([DateTime]::UtcNow -ge $session.deadline) { throw 'Status deadline.' }
    $session.cli = [Diagnostics.Process]::Start($start)
    $session.cli.StandardInput.Close()
    $session.stage = 'link-output'
    $session.output = [byte[]]::new(65537)
    $session.size = 0
    # Never copy stderr to the console. An overflowing pipe expires with the check.
    $session.task = $session.cli.StandardOutput.BaseStream.ReadAsync($session.output, 0, $session.output.Length)
}

function Step-Helper($session, $state) {
    switch ($session.stage) {
        'connect' {
            $session.client.NoDelay = $true
            $session.tls = [Net.Security.SslStream]::new($session.client.GetStream())
            $session.stage = 'secure'
            $session.deadline = [DateTime]::UtcNow.AddSeconds(10)
            $session.task = $session.tls.AuthenticateAsServerAsync($state.cert, $false, [Security.Authentication.SslProtocols]::Tls12, $false)
        }
        'secure' { Read-HelperLine $session 'key' }
        'key' {
            if ((Get-HelperLine $session) -cne "HCM Windows Helper 3 $($state.key)") { throw 'Pairing refused.' }
            Write-HelperLine $session 'ready' 'ready'
        }
        'ready' {
            $session.deadline = [DateTime]::MaxValue
            if (-not $state.connected) { $state.connected = $true; Write-Host 'Connected to HCM. Keep this window open.' }
            Read-HelperLine $session 'idle'
        }
        'binding-sent' {
            Write-Verbose 'Windows listener report sent.'
            throw 'Complete.'
        }
        'idle' {
            $session.used = $true
            $session.deadline = [DateTime]::UtcNow.AddSeconds(30)
            $request = Get-HelperLine $session | ConvertFrom-Json
            if ($request.operation -ceq 'list') {
                $report = Get-ModelReport $state.servers $state.confirmed @($request.ports)
                $next = if ($request.ports) { 'binding-sent' } else { 'finish' }
                Write-HelperLine $session ($report | ConvertTo-Json -Compress -Depth 5) $next
                return
            }
            if ($request.operation -ceq 'startup-list') {
                $items = @{ owned=@(Get-OwnedProviders) }
                Write-HelperLine $session ($items | ConvertTo-Json -Compress -Depth 4) 'finish'
                return
            }
            if ($request.operation -cin 'startup-review','startup-change' -and $request.owned -eq $true) {
                Start-ProviderReview $session $state $null $request
                return
            }
            if ($request.operation -cin 'link','evidence','disable-cloud','startup-review','startup-change') {
                $server = @($state.servers | Where-Object { $_.id -ceq $request.server -and $state.confirmed.Contains((Get-ModelMark $_)) })
                if ($server.Count -ne 1) { throw 'Not confirmed.' }
                if ($request.operation -ceq 'disable-cloud') { Start-OllamaChange $session $state $server[0] $request }
                elseif ($request.operation -cin 'startup-review','startup-change') { Start-ProviderReview $session $state $server[0] $request }
                elseif ($request.operation -ceq 'evidence') { Get-ServerEvidence $session $server[0] $request }
                else { Start-LinkObservation $session $server[0] $request }
                return
            }
            if ($request.operation -cne 'serve' -or $request.length -lt 1 -or $request.length -gt 2228224) { throw 'Unknown request.' }
            $server = @($state.servers | Where-Object { $_.id -ceq $request.server -and $state.confirmed.Contains((Get-ModelMark $_)) })
            try {
                if ($server.Count -ne 1) { throw 'Not confirmed.' }
                $session.model = Connect-ManagedModel $server[0]
            } catch {
                Write-HelperLine $session '{"error":"unavailable"}' 'finish'
                return
            }
            $session.remote = $session.model.GetStream()
            $session.remaining = [int]$request.length
            $identity = @{ source = $server[0].source; path = $server[0].path; sha256 = $server[0].sha256; port = $server[0].port
                           pid = $server[0].pid; started = $server[0].started; principal = Get-ModelPrincipal }
            Write-HelperLine $session ($identity | ConvertTo-Json -Compress) 'receive'
        }
        'startup' { Confirm-ProviderStartup $session $state }
        'disable' {
            if (-not [Console]::KeyAvailable) { $session.task = [Threading.Tasks.Task]::Delay(100); return }
            if ([Console]::ReadKey($true).KeyChar -notin @('D','d')) { throw 'Cancelled.' }
            (Connect-ManagedModel $session.server).Dispose()
            $null = Get-ServerLaunch $session.server
            if (@($state.servers | Where-Object { $_.source -eq 'windows-ollama' }).Count -ne 1) { throw 'Check the other servers.' }
            if ($session.watch.IsCompleted -or [DateTime]::UtcNow -ge $session.deadline) { throw 'Review ended.' }
            Save-OllamaSettings $session.settings
            Write-Host 'Ollama cloud disabled. Restart Ollama and review access again in HCM.'
            Write-HelperLine $session '{"disabled":true}' 'finish'
        }
        'link-output' {
            $count = $session.task.Result
            $session.size += $count
            if ($session.size -ge $session.output.Length) { throw 'Oversize status.' }
            if ($count) {
                $session.task = $session.cli.StandardOutput.BaseStream.ReadAsync($session.output, $session.size, $session.output.Length - $session.size)
            } else {
                $session.stage = 'link-exit'
                $session.task = [Threading.Tasks.Task]::Delay(10)
            }
        }
        'link-exit' {
            if (-not $session.cli.HasExited) {
                $session.task = [Threading.Tasks.Task]::Delay(25)
                return
            }
            if ($session.cli.ExitCode -ne 0) { throw 'Status failed.' }
            (Connect-ManagedModel $session.server).Dispose()
            $answer = @{ principal = Get-ModelPrincipal; pid = $session.server.pid; started = $session.server.started; sha256 = $session.server.sha256
                         status = [Convert]::ToBase64String($session.output, 0, $session.size) }
            Write-HelperLine $session ($answer | ConvertTo-Json -Compress) 'finish'
        }
        # Read nothing from the model until the whole request has been forwarded. WSL can stall when both directions are busy.
        'receive' {
            $session.deadline = [DateTime]::UtcNow.AddSeconds(30)
            if ($session.remaining -gt 0) {
                $session.stage = 'forward'
                $session.task = $session.tls.ReadAsync($session.block, 0, [Math]::Min($session.block.Length, $session.remaining))
            } else {
                $session.stage = 'reply'
                $session.deadline = [DateTime]::UtcNow.AddMinutes(8)
                $session.watch = $session.tls.ReadAsync($session.buffer, 0, 1)
                $session.task = $session.remote.CopyToAsync($session.tls)
            }
        }
        'forward' {
            $count = $session.task.Result
            if ($count -lt 1) { throw 'The request ended early.' }
            $session.remaining -= $count
            $session.stage = 'receive'
            $session.deadline = [DateTime]::UtcNow.AddSeconds(30)
            $session.task = $session.remote.WriteAsync($session.block, 0, $count)
        }
        default { throw 'Complete.' }
    }
}

function Close-HelperSession($session) {
    if ($session.state) {
        $session.state.confirming = $false
        if ($session.stage -eq 'disable') { Write-Host 'Confirmation ended. Check the saved cloud setting and review the assignment again.' }
    }
    if ($session.cli) {
        try { if (-not $session.cli.HasExited) { $session.cli.Kill() } } catch { }
        $session.cli.Dispose()
    }
    foreach ($item in $session.binary, $session.model, $session.client, $session.tls) { if ($item) { $item.Dispose() } }
}

function Start-ManagedModelHelper([int]$port) {
    $state = @{ connected = $false; confirmed = [Collections.Generic.HashSet[string]]::new() }
    Write-Host 'Looking for LM Studio, Ollama and llama.cpp servers...'
    $state.servers = Find-ModelServers @()
    if ($state.servers.Count) {
        foreach ($server in $state.servers) { Show-ModelServer $server }
        Write-Host ''
        Write-Host 'Continue only if you recognise every program above. HCM asks separately which environment may use each one.'
        Write-Host 'Type yes and press Enter to confirm this list: ' -NoNewline
        if ([Console]::In.ReadLine() -cne 'yes') { Write-Host 'Nothing was confirmed. Close the programs you do not recognise and open this window again.'; return }
        foreach ($server in $state.servers) { [void]$state.confirmed.Add((Get-ModelMark $server)) }
    } else {
        Write-Host 'No model server is running. Start one on 127.0.0.1. It appears here for you to confirm.'
    }
    $sessions = [Collections.Generic.List[object]]::new()
    try {
        $state.cert = New-SelfSignedCertificate -DnsName localhost -CertStoreLocation 'Cert:\CurrentUser\My' -NotAfter (Get-Date).AddDays(7) -KeyExportPolicy NonExportable
        $sha256 = [Security.Cryptography.SHA256]::Create()
        $random = [Security.Cryptography.RandomNumberGenerator]::Create()
        try {
            $fingerprint = [BitConverter]::ToString($sha256.ComputeHash($state.cert.RawData)).Replace('-', '').ToLowerInvariant()
            $state.fingerprint = $fingerprint
            $bytes = [byte[]]::new(32)
            $random.GetBytes($bytes)
            $state.key = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
        } finally {
            $sha256.Dispose()
            $random.Dispose()
        }
        Write-Host ''
        Write-Host 'Copy this pairing code into the HCM terminal. It works only while this window is open.'
        Write-Host "Pairing code: $fingerprint.$($state.key)"
        Write-Host ''
        $problem = Get-ForwardingProblem
        if ($problem) { Write-Warning $problem }
        $nextConnect = $nextScan = [DateTime]::UtcNow
        $offered = $null
        while ($true) {
            $now = [DateTime]::UtcNow
            for ($i = $sessions.Count - 1; $i -ge 0; $i--) {
                $session = $sessions[$i]
                $done = $false
                if ($session.deadline -le $now) {
                    if ($session.stage -in @('receive', 'forward')) { Write-Host 'A request to a model server made no progress for 30 seconds and was closed.' }
                    $done = $true
                } elseif ($session.watch -and $session.watch.IsCompleted) {
                    $done = $true
                } elseif ($session.task.IsCompleted) {
                    try {
                        if ($session.task.IsFaulted -or $session.task.IsCanceled) { throw 'Closed.' }
                        Step-Helper $session $state
                    } catch { $done = $true }
                }
                if ($done) {
                    # HCM is not listening, or its service stopped. Try again shortly without flooding it.
                    if (-not $session.used) { $nextConnect = $now.AddSeconds(1) }
                    Close-HelperSession $session
                    $sessions.RemoveAt($i)
                }
            }
            if (@($sessions | Where-Object { -not $_.used }).Count -eq 0) { $state.connected = $false }
            $waiting = @($sessions | Where-Object { -not $_.used }).Count
            while ($waiting -lt 6 -and $sessions.Count -lt 18 -and $nextConnect -le $now) {
                $client = [Net.Sockets.TcpClient]::new([Net.Sockets.AddressFamily]::InterNetwork)
                $sessions.Add(@{ stage = 'connect'; used = $false; client = $client; tls = $null; model = $null; watch = $null
                                 buffer = [byte[]]::new(4096); block = [byte[]]::new(65536); deadline = $now.AddSeconds(10)
                                 task = $client.ConnectAsync([Net.IPAddress]::Loopback, $port) })
                $waiting++
                if (-not $state.connected) { break }
            }
            if ($nextScan -le $now) {
                $nextScan = $now.AddSeconds(5)
                try { $state.servers = Find-ModelServers $state.servers } catch { }
                $new = @($state.servers | Where-Object { -not $state.confirmed.Contains((Get-ModelMark $_)) })
                if ($new.Count -and (-not $offered -or (Get-ModelMark $offered) -cne (Get-ModelMark $new[0]))) {
                    $offered = $new[0]
                    Show-ModelServer $offered
                    Write-Host 'This server is new. Press Y to confirm it. Until then HCM cannot use it.'
                } elseif (-not $new.Count) { $offered = $null }
            }
            if ($offered -and -not $state.confirming) {
                try {
                    if ([Console]::KeyAvailable -and [Console]::ReadKey($true).KeyChar -in @('y', 'Y')) {
                        [void]$state.confirmed.Add((Get-ModelMark $offered))
                        Write-Host 'Confirmed. Return to HCM and check again.'
                        $offered = $null
                    }
                } catch [InvalidOperationException] { }
            }
            $tasks = @($sessions | ForEach-Object { $_.task; if ($_.watch) { $_.watch } })
            if ($tasks.Count) { [void][Threading.Tasks.Task]::WaitAny([Threading.Tasks.Task[]]$tasks, 250) } else { Start-Sleep -Milliseconds 250 }
        }
    } finally {
        foreach ($session in $sessions) { Close-HelperSession $session }
        if ($state.cert -and $state.cert.Thumbprint -and (Test-Path "Cert:\CurrentUser\My\$($state.cert.Thumbprint)")) {
            Remove-Item -LiteralPath "Cert:\CurrentUser\My\$($state.cert.Thumbprint)"
        }
    }
}

if ($ManagedModel) {
    if ($PSCmdlet.ShouldProcess('LM Studio, Ollama and llama.cpp on this PC', 'Connect confirmed model servers to HCM in Ubuntu')) {
        try { $Host.UI.RawUI.WindowTitle = 'HCM Windows helper' } catch { }
        Start-ManagedModelHelper 12431
        Write-Host 'Press Enter to close this window.'
        [void][Console]::In.ReadLine()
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

function Get-Digest([string]$file) {
    if (Test-Path -LiteralPath $file) { return (Get-FileHash -Algorithm SHA256 -LiteralPath $file).Hash }
    return $null
}

function Invoke-WslPython([string]$source, [string[]]$arguments = @()) {
    $program = [Convert]::ToBase64String($utf8.GetBytes($source))
    & $wsl -d $Distro --exec python3 -c 'import base64,sys;sys.argv.pop(0);exec(base64.b64decode(sys.argv[0]))' $program @arguments
}

function Send-Status {
    $status = @{ schema = 1; distro = $Distro; recordedAt = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() }
    $programs = Join-Path $env:LOCALAPPDATA 'Programs'
    $status.apps = @{
        studio = @("$programs\LM Studio\LM Studio.exe", "$env:ProgramFiles\LM Studio\LM Studio.exe" |
            Where-Object { Test-Path -LiteralPath $_ -PathType Leaf })
        windesktop = @("$programs\Hermes\Hermes.exe", "$programs\Hermes Desktop\Hermes Desktop.exe",
            "$env:ProgramFiles\Hermes\Hermes.exe" | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf })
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

if ($Setup) {
    # Earlier versions set mirrored networking and recorded a digest of that edit.
    if ((Test-Path -LiteralPath $record) -and (Get-Content -LiteralPath $record -Raw | ConvertFrom-Json).installedHash) {
        throw "An earlier version set WSL to mirrored networking, which this version does not support. Run this helper with -Uninstall -Distro $Distro, then run -Setup again."
    }
    $windows = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
    if ($windows.InstallationType -ne 'Client' -or [int]$windows.CurrentBuildNumber -lt 22621) {
        throw 'Hermes Container Manager requires Windows 11 version 22H2 or later. Check winver and update Windows before setup.'
    }
}

if ($Setup) {
    if (-not (Test-Path -LiteralPath $wsl -PathType Leaf)) {
        throw 'WSL is unavailable. Install WSL and an Ubuntu 24.04 or later distro before setup.'
    }
    if (Test-Path -LiteralPath $record) {
        if ($PSCmdlet.ShouldProcess($Distro, 'Refresh WSL status')) { Send-Status }
        Register-MenuShortcut
        Ensure-DesktopKey
        Write-Output 'WSL setup is already recorded for this distro.'
        return
    }
    if (Test-Path -LiteralPath $link) { throw 'The Startup shortcut already exists outside this installation record. Check the shortcut target and move it aside only if it belongs to a retired installation.' }
    if (-not $PSCmdlet.ShouldProcess("$link, $record and the status file in $Distro", 'Register WSL startup and record status')) {
        if ($WhatIfPreference) { Register-MenuShortcut; Ensure-DesktopKey }
        return
    }
    New-Item -ItemType Directory -Path $state -Force | Out-Null
    @{ schema = 2 } | ConvertTo-Json | Set-Content -Encoding UTF8 -LiteralPath $record
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($link)
    $shortcut.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
    $shortcut.Arguments = "-NoProfile -WindowStyle Hidden -File `"$PSCommandPath`" -Run -Distro $Distro"
    $shortcut.Save()
    Register-MenuShortcut
    Send-Status
    Ensure-DesktopKey
    Write-Output 'Setup complete. WSL networking was not changed.'
} elseif ($Run) {
    if (-not (Test-Path -LiteralPath $record)) { throw 'Complete WSL setup before starting this distro.' }
    Send-Status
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
    Warn-RetiredModel $modelRecord
    $encodedKeep = [Convert]::ToBase64String($utf8.GetBytes($keep))
    $keepJob = Start-Job -ArgumentList $wsl, $Distro, $encodedKeep -ScriptBlock {
        param($exe, $distroName, $program)
        & $exe -d $distroName --exec python3 -c 'import base64,sys;sys.argv.pop(0);exec(base64.b64decode(sys.argv[0]))' $program
    }
    try {
        while ($keepJob.State -in @('NotStarted','Running') -and (Test-Path -LiteralPath $record)) {
            Send-Status
            Start-Sleep -Seconds 30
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
    $edited = [bool]$saved.installedHash
    # Reverse only HCM's own unchanged edit. Anything else in .wslconfig belongs to the owner.
    $restore = $edited -and (Get-Digest $config) -eq $saved.installedHash -and
        (-not $saved.original -or (Test-Path -LiteralPath $backup -PathType Leaf))
    $effect = if ($restore) { 'Restore the original WSL configuration and remove the managed Startup and Start menu shortcuts' }
              else { 'Remove the setup record and the managed Startup and Start menu shortcuts. Leave .wslconfig as it is' }
    if (-not $PSCmdlet.ShouldProcess("$record, $link and $menu", $effect)) { return }
    if ($restore) {
        if ($saved.original) { Copy-Item -LiteralPath $backup -Destination $config -Force }
        else { Remove-Item -LiteralPath $config -Force }
    }
    if (Test-Path -LiteralPath $link) { Remove-Item -LiteralPath $link }
    Remove-MenuShortcut
    Remove-Item -LiteralPath $record
    $clear = 'import os,pathlib; p=pathlib.Path(os.environ.get("XDG_STATE_HOME") or pathlib.Path.home()/".local/state")/"hermes-config-manager"; (p/"windows-status.json").unlink(missing_ok=True)'
    try { Invoke-WslPython $clear; $cleared = $LASTEXITCODE -eq 0 } catch { $cleared = $false }
    if (-not $cleared) {
        Write-Warning "Windows setup was removed, but $Distro did not remove its status file. If that distribution still exists, delete ~/.local/state/hermes-config-manager/windows-status.json there."
    }
    if ($restore) {
        Write-Output 'Your original .wslconfig is back. Save your work in every distribution, then run wsl --shutdown to apply it.'
    } elseif ($edited) {
        Write-Output "Your .wslconfig changed after setup, so it was left as it is. The earlier copy, if any, is $backup."
        Write-Output 'To check the mode, run wslinfo --networking-mode in Ubuntu. If it is not nat, remove the networkingMode line from .wslconfig, save your work in every distribution and run wsl --shutdown.'
    } else {
        Write-Output 'Setup was removed. WSL networking was not changed.'
    }
}
