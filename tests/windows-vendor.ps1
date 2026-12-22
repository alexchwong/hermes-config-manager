# Disposable hosted Windows runner only. This checks the vendor endpoint before pairing.
param([ValidateSet('studio','llmster')][string]$Vendor)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted') { throw 'Requires a disposable hosted runner.' }
$lms = Join-Path $env:USERPROFILE '.lmstudio\bin\lms.exe'
if ($Vendor -eq 'studio') {
    $setup = Join-Path $env:RUNNER_TEMP 'LM-Studio-setup.exe'
    curl.exe -fsSL --proto '=https' --proto-redir '=https' --max-time 300 -o $setup https://lmstudio.ai/download/latest/win32/x64
    $signature = Get-AuthenticodeSignature -FilePath $setup
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'Element Labs|LM Studio') {
        throw 'Expected a verified LM Studio installer publisher.'
    }
    $installer = Start-Process -FilePath $setup -ArgumentList '/S' -PassThru -Wait
    if ($installer.ExitCode) { throw 'LM Studio installation failed.' }
    Start-Process -FilePath "$env:LOCALAPPDATA\Programs\LM Studio\LM Studio.exe" -ArgumentList "--disable-gpu","--remote-debugging-port=19337" -PassThru | Out-Null
} else {
    Invoke-WebRequest https://lmstudio.ai/install.ps1 -OutFile "$env:RUNNER_TEMP\install-llmster.ps1"
    & "$env:RUNNER_TEMP\install-llmster.ps1"
}
for ($attempt = 0; $attempt -lt 60 -and !(Test-Path $lms); $attempt++) { Start-Sleep 1 }
& $lms --version
if ($Vendor -eq 'llmster') { & $lms daemon up }
$directory = Join-Path $env:USERPROFILE '.lmstudio\models\bartowski\granite-3.1-1b-a400m-instruct-GGUF'
New-Item -ItemType Directory -Force -Path $directory | Out-Null
$file = 'granite-3.1-1b-a400m-instruct-Q4_K_M.gguf'
curl.exe -fsSL --proto '=https' --proto-redir '=https' --max-time 300 -o "$directory\$file" "https://huggingface.co/bartowski/granite-3.1-1b-a400m-instruct-GGUF/resolve/main/$file"
if ($Vendor -eq 'studio') {
    # The CLI can be installed before the Electron model service is accepting requests.
    $ready = $false
    for ($attempt = 0; $attempt -lt 12; $attempt++) {
        $status = & { $PSNativeCommandUseErrorActionPreference = $false; & $lms ps 2>&1 }
        if ($LASTEXITCODE -eq 0) { $ready = $true; break }
        Start-Sleep 5
    }
    if (!$ready) { throw "LM Studio model service unavailable after startup. $status" }
}
$context = if ($env:HCM_REAL_WINDOWS_WSL -eq '1') { 16384 } else { 2048 }
& $lms load granite-3.1-1b-a400m-instruct --identifier hcm-granite --context-length $context --gpu off --yes
& $lms server start --bind 127.0.0.1 --port 1234
$body = @{ model='hcm-granite'; messages=@(@{role='user'; content='What is two plus two?'}); max_tokens=24 } | ConvertTo-Json -Depth 4
$result = Invoke-RestMethod http://127.0.0.1:1234/v1/chat/completions -Method Post -ContentType application/json -Body $body -TimeoutSec 120
if (!$result.choices[0].message.content -or $result.model -ne 'hcm-granite') { throw 'Unexpected vendor result.' }
Write-Output "PASS $Vendor Windows CPU generation at the vendor endpoint"

if ($Vendor -eq 'studio') {
    $env:PYTHONPATH = '.'
    python -m pip install --quiet playwright==1.57.0
    python tests/windows_vendor_auth.py
    if ($LASTEXITCODE) { throw 'Authenticated model route failed.' }
}
