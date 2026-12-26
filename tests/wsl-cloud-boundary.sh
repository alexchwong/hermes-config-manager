#!/usr/bin/env bash
# Checks HCM's proposed Cloud network protection on Windows 11 with mirrored WSL2.
#
# Safe on a computer you use. It adds two temporary Docker networks, two temporary containers and
# one firewall table that affects only those containers, then removes them. It never flushes the
# firewall and never changes HCM, LM Studio, Windows settings or other containers. It connects to
# LM Studio without sending anything.
#
# Run from the checkout in Ubuntu:  bash tests/wsl-cloud-boundary.sh
set -u
cd "$(dirname "$(readlink -f "$0")")/.." || exit 1
port=31690
report=report/wsl-cloud-boundary.txt
stop() { echo "STOPPED: $1"; exit 1; }

[ "$(id -u)" -ne 0 ] || stop "Run this as your ordinary user. It asks for sudo when needed."
grep -qi microsoft /proc/version || stop "This is not WSL."
powershell=$(command -v powershell.exe || echo /mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe)
[ -x "$powershell" ] || stop "WSL cannot start Windows programs, so Windows cannot be checked. Check [interop] in /etc/wsl.conf."
for tool in docker ip nft python3 iconv base64; do
  command -v "$tool" >/dev/null || [ -x "/usr/sbin/$tool" ] || stop "$tool is missing. Install it with: sudo apt install docker.io iproute2 nftables python3"
done

mode=$(/usr/bin/wslinfo --networking-mode 2>/dev/null)
if [ "$mode" != mirrored ] && [ "${HCM_ALLOW_NAT:-}" != 1 ]; then
  stop "WSL is using '${mode:-unknown}' networking and HCM needs mirrored, so nothing was tested.
In Windows, open %USERPROFILE%\\.wslconfig and add these two lines:
  [wsl2]
  networkingMode=mirrored
Save your work in every WSL window, run 'wsl --shutdown' in PowerShell, reopen Ubuntu and try again.
To undo it, remove the networkingMode line and run 'wsl --shutdown' again."
fi

work=$(mktemp -d) || exit 1
receiver=
finish() {
  # The receiver also stops by itself after five minutes.
  if [ -n "$receiver" ]; then
    (echo hcm-stop > "/dev/tcp/127.0.0.1/$port") 2>/dev/null
    pkill -P "$receiver" 2>/dev/null
    kill "$receiver" 2>/dev/null
    wait "$receiver" 2>/dev/null
  fi
  rm -rf "$work"
}
trap finish EXIT
trap 'exit 130' INT TERM

windows() { (cd /mnt/c 2>/dev/null; "$powershell" -NoProfile -NonInteractive -EncodedCommand "$(iconv -t UTF-16LE | base64 -w0)" 2>&1 </dev/null); }

echo "Reading Windows network details."
windows > "$work/windows.json" <<'PS'
$ProgressPreference = 'SilentlyContinue'
$config = Join-Path $env:USERPROFILE '.wslconfig'
$lines = @()
if (Test-Path -LiteralPath $config) {
  $lines = @(Get-Content -LiteralPath $config | Where-Object { $_ -match '^\s*(networkingMode|hostAddressLoopback|firewall|dnsTunneling|ignoredPorts|localhostForwarding)\s*=' } | ForEach-Object { $_.Trim() })
}
$ports = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
  [ordered]@{ port = $_.LocalPort; address = $_.LocalAddress; process = (Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue).ProcessName }
} | Where-Object { $_.port -in 1234,11434,8080,12431 -or $_.process -match '^(LM Studio|lms|llmster|ollama|llama-server)' })
$addresses = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.AddressState -eq 'Preferred' } | ForEach-Object { [ordered]@{ address = $_.IPAddress; name = $_.InterfaceAlias } })
$firewall = @(Get-NetFirewallProfile -ErrorAction SilentlyContinue | ForEach-Object { "$($_.Name)=$($_.Enabled)" })
ConvertTo-Json -Compress -Depth 4 ([ordered]@{ build = [Environment]::OSVersion.Version.ToString(); wslconfig = $lines; listeners = $ports; addresses = $addresses; firewall = $firewall })
PS

# HCM supports LM Studio on its default port only.
listening=$(python3 - "$work/windows.json" <<'PY'
import json, sys
text = open(sys.argv[1], errors="replace").read()
try:
    rows = json.loads(text[text.index("{"):text.rindex("}") + 1])["listeners"]
except (ValueError, KeyError):
    sys.exit("Windows details could not be read: " + text[:400])
print("yes" if any(row["port"] == 1234 for row in rows) else "Model servers seen in Windows: " + (json.dumps(rows) if rows else "none"))
PY
) || stop "Windows did not report its listening ports."
if [ "$listening" != yes ] && [ "${HCM_ALLOW_NO_SERVER:-}" != 1 ]; then
  stop "Nothing in Windows is listening on port 1234, so nothing was tested. $listening
In LM Studio open Developer, set the port to 1234 and switch the server to Running. Then try again."
fi

echo "Starting a temporary Windows test receiver. If Windows Firewall asks about PowerShell, choose Cancel."
windows > "$work/receiver.log" <<PS &
\$tcp = New-Object Net.Sockets.TcpListener ([Net.IPAddress]::Any), $port
\$udp = New-Object Net.Sockets.UdpClient $port
\$tcp.Start()
[Console]::Out.WriteLine('ready'); [Console]::Out.Flush()
\$end = (Get-Date).AddMinutes(5)
while ((Get-Date) -lt \$end) {
  while (\$udp.Available -gt 0) {
    \$from = New-Object Net.IPEndPoint ([Net.IPAddress]::Any), 0
    [Console]::Out.WriteLine('udp:' + [Text.Encoding]::ASCII.GetString(\$udp.Receive([ref]\$from)).Trim())
  }
  if (\$tcp.Pending()) {
    \$client = \$tcp.AcceptTcpClient()
    \$client.ReceiveTimeout = 500
    try {
      \$bytes = New-Object byte[] 128
      \$count = \$client.GetStream().Read(\$bytes, 0, 128)
      \$text = [Text.Encoding]::ASCII.GetString(\$bytes, 0, \$count).Trim()
      if (\$text -eq 'hcm-stop') { \$client.Close(); exit }
      [Console]::Out.WriteLine('tcp:' + \$text)
    } catch { [Console]::Out.WriteLine('tcp:') }
    \$client.Close()
  }
  [Console]::Out.Flush()
  Start-Sleep -Milliseconds 10
}
PS
receiver=$!
for _ in $(seq 60); do grep -q ready "$work/receiver.log" && break; sleep .25; done

echo "Starting the checks. sudo is needed for Docker and the temporary firewall table."
mkdir -p report
sudo -v || stop "sudo was refused."
sudo timeout -k 20 280 /usr/bin/python3 -u tests/wsl_cloud_boundary.py "$work" "$port" 2>&1 | tee "$report"
status=${PIPESTATUS[0]}
echo
echo "Saved to $report. Paste everything between the BEGIN and END lines."
exit "$status"
