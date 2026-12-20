"""Keep two synthetic WSL2 listeners alive for the Windows AppContainer test."""
import ipaddress
from pathlib import Path
import subprocess
import sys

LISTEN = """
import socket, subprocess, sys
assert "wsl2" in subprocess.check_output(["uname", "-r"], text=True).lower()
address = subprocess.check_output(["hostname", "-I"], text=True).split()[0]
listeners = []
for port in (38121, 38122):
    sock = socket.socket()
    sock.bind((address, port))
    sock.listen(10)
    listeners.append(sock)
print(address, flush=True)
import threading
def observe():
    while True:
        conn, _ = listeners[0].accept()
        with conn:
            conn.settimeout(3)
            try:
                if conn.recv(512).startswith((b"GET ", b"POST ")):
                    print("client HTTP", flush=True)
                    return
            except OSError:
                pass
threading.Thread(target=observe, daemon=True).start()
sys.stdin.read()
"""

if __name__ == "__main__":
    with subprocess.Popen(["wsl.exe", "-d", "Ubuntu-24.04", "-u", "root", "--exec", "python3", "-c", LISTEN],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as server:
        try:
            host = ipaddress.IPv4Address(server.stdout.readline().strip())
            assert host.is_private and not host.is_loopback
            subprocess.run([*sys.argv[1:], str(host)], check=True, timeout=75)
            if Path("C:/hcm-client").exists():
                server.stdin.close()
                assert server.stdout.readline().strip() == "client HTTP", "No Desktop request reached WSL"
                print("PASS staged Windows Desktop sent HTTP to the selected synthetic endpoint")
        finally:
            server.stdin.close()
