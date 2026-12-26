# The hosted runner is elevated. Keep WSL in that profile and run the helper
# and test servers in a new, ordinary profile, connected only by private pipes.
param([ValidateSet('fixture','windows-ollama-wsl','windows-llama-cpp-wsl')][string]$Exercise = 'fixture')
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted') {
    throw 'Requires a fresh disposable hosted runner.'
}
function Start-FixtureProcess($info) {
    $info.UseShellExecute = $false
    $info.RedirectStandardInput = $true
    $info.RedirectStandardOutput = $true
    $info.WorkingDirectory = (Get-Location).Path
    return [Diagnostics.Process]::Start($info)
}
function Connect-FixtureProcesses($native, $linux, $minutes) {
    # The Framework buffers BaseStream.CopyToAsync until the pipe fills.
    # Each private protocol line needs a reply before another can arrive.
    $limit = [DateTime]::UtcNow.AddMinutes($minutes)
    $native.StandardInput.AutoFlush = $true
    $linux.StandardInput.AutoFlush = $true
    $linux.StandardInput.NewLine = "`n"
    $forward = $native.StandardOutput.ReadLineAsync()
    $reverse = $linux.StandardOutput.ReadLineAsync()
    while ([DateTime]::UtcNow -lt $limit) {
        if ($forward.IsCompleted) {
            $line = $forward.GetAwaiter().GetResult()
            if ($null -eq $line) { throw 'The native fixture ended before its peer.' }
            $linux.StandardInput.WriteLine($line)
            $forward = $native.StandardOutput.ReadLineAsync()
        }
        if ($reverse.IsCompleted) {
            $line = $reverse.GetAwaiter().GetResult()
            if ($null -eq $line) { break }
            $native.StandardInput.WriteLine($line)
            $reverse = $linux.StandardOutput.ReadLineAsync()
        }
        Start-Sleep -Milliseconds 25
    }
    $native.StandardInput.Close()
    if (-not $linux.WaitForExit(5000) -or $linux.ExitCode -or
        -not $native.WaitForExit(15000) -or $native.ExitCode -or
        -not $forward.Wait(5000) -or $null -ne $forward.Result) {
        throw 'Startup exercise did not complete on both hosts.'
    }
}
$python = (Get-Command python.exe).Source
if ($Exercise -eq 'fixture') {
    $arguments = 'tests/windows_startup.py --native'
    $peer = [Diagnostics.ProcessStartInfo]::new('wsl.exe',
        '-d Ubuntu-24.04 -u root --cd /var/tmp/hcm-browser-source --exec env PYTHONPATH=/var/tmp/hcm-installed-browser/candidate python3 tests/windows_startup.py --disposable')
    $minutes = 5
} else {
    if ($env:GITHUB_JOB -cne $Exercise) { throw 'Requires the selected provider job.' }
    # Pass only the two validated selectors after Windows loads the profile.
    # Accessing ProcessStartInfo.EnvironmentVariables clones runner AppData.
    $arguments = '/d /s /c "set "GITHUB_JOB={0}" && set "RUNNER_ENVIRONMENT={1}" && "{2}" tests/provider_exercise.py {0} --ordinary"' -f $Exercise,$env:RUNNER_ENVIRONMENT,$python
    $peer = [Diagnostics.ProcessStartInfo]::new($python, "tests/provider_exercise.py $Exercise --peer")
    $minutes = 45
}
$name = 'HcmStartupTest'
$password = ConvertTo-SecureString ('Aa9!' + [Guid]::NewGuid().ToString('N')) -AsPlainText -Force
$user = New-LocalUser -Name $name -Password $password
try {
    $group = Get-LocalGroup -SID 'S-1-5-32-545'
    if (-not (Get-LocalGroupMember $group | Where-Object { $_.SID -eq $user.SID })) {
        Add-LocalGroupMember -Group $group -Member $user
    }
    $program = if ($Exercise -eq 'fixture') { $python } else { $env:ComSpec }
    $info = [Diagnostics.ProcessStartInfo]::new($program, $arguments)
    $info.UserName = $name
    $info.Domain = '.'
    $info.Password = $password
    $info.LoadUserProfile = $true
    $native = Start-FixtureProcess $info
    $linux = Start-FixtureProcess $peer
    Connect-FixtureProcesses $native $linux $minutes
    if ($Exercise -eq 'fixture') {
        Write-Output 'PASS paired sign-in changes, exact template, router and single model, offline withdrawal'
    } else {
        Write-Output "PASS $Exercise installed startup, role changes and generation"
    }
} finally {
    foreach ($process in $linux,$native) {
        if ($process -and -not $process.HasExited) { $process.Kill() }
    }
    Remove-LocalUser -InputObject $user
    $password.Dispose()
}
