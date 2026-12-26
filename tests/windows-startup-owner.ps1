# The hosted runner is elevated. Keep WSL in that profile and run the helper
# and test servers in a new, ordinary profile, connected only by private pipes.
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
$name = 'HcmStartupTest'
$password = ConvertTo-SecureString ('Aa9!' + [Guid]::NewGuid().ToString('N')) -AsPlainText -Force
$user = New-LocalUser -Name $name -Password $password
try {
    $group = Get-LocalGroup -SID 'S-1-5-32-545'
    if (-not (Get-LocalGroupMember $group | Where-Object { $_.SID -eq $user.SID })) {
        Add-LocalGroupMember -Group $group -Member $user
    }
    $info = [Diagnostics.ProcessStartInfo]::new((Get-Command python.exe).Source, 'tests/windows_startup.py --native')
    $info.UserName = $name
    $info.Domain = '.'
    $info.Password = $password
    $info.LoadUserProfile = $true
    $native = Start-FixtureProcess $info
    $linux = Start-FixtureProcess ([Diagnostics.ProcessStartInfo]::new('wsl.exe',
        '-d Ubuntu-24.04 -u root --cd /var/tmp/hcm-browser-source --exec env PYTHONPATH=/var/tmp/hcm-installed-browser/candidate python3 tests/windows_startup.py --disposable'))
    $toLinux = $native.StandardOutput.BaseStream.CopyToAsync($linux.StandardInput.BaseStream)
    $toNative = $linux.StandardOutput.BaseStream.CopyToAsync($native.StandardInput.BaseStream)
    $limit = [DateTime]::UtcNow.AddMinutes(5)
    while (-not $linux.HasExited -and -not $native.HasExited -and [DateTime]::UtcNow -lt $limit) {
        Start-Sleep -Milliseconds 250
    }
    if (-not $linux.HasExited) { throw 'The native fixture ended early or timed out.' }
    if (-not $toNative.Wait(5000)) { throw 'No final startup result.' }
    $native.StandardInput.Close()
    if (-not $native.WaitForExit(15000) -or $native.ExitCode -or $linux.ExitCode -or -not $toLinux.Wait(5000)) {
        throw 'Startup exercise did not complete on both hosts.'
    }
    Write-Output 'PASS paired sign-in changes, exact template, router and single model, offline withdrawal'
} finally {
    foreach ($process in $linux,$native) {
        if ($process -and -not $process.HasExited) { $process.Kill() }
    }
    Remove-LocalUser -InputObject $user
    $password.Dispose()
}
