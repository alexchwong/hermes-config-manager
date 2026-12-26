"""Stand-in model servers and other devices for HCM's product check. Synthetic replies only.

python product_fixture.py ADDRESS KIND:PORT ...   prints "ready", then one JSON line for each request received.
"""
import json
import socket
import sys
import threading
import time

LM_STUDIO = b'{"error":"Unexpected endpoint or method. (GET /)"}'


def http(status, body, *headers):
    lines = [f"HTTP/1.1 {status}", *headers, f"Content-Length: {len(body)}", "Connection: close"]
    return "\r\n".join(lines).encode() + b"\r\n\r\n" + body


KINDS = {
    "ollama": http("200 OK", b"Ollama is running", "Content-Type: text/plain; charset=utf-8"),
    "llama": http("200 OK", b"<html>" + b"x" * 50000, "Server: llama.cpp", "Content-Type: text/html"),
    "llama-key": http("401 Unauthorized", b'{"error":{"message":"Invalid API Key"}}', "Server: llama.cpp"),
    "llama-loading": http("503 Service Unavailable", b'{"error":{"message":"Loading model"}}', "server: llama.cpp"),
    "lmstudio": http("200 OK", LM_STUDIO, "X-Powered-By: Express", "Content-Type: application/json"),
    "lmstudio-token": http("401 Unauthorized", b'{"error":{"message":"An LM Studio API token is required"}}'),
    "nas": http("200 OK", b"<html><title>NAS</title>Ollama is running</html>", "Server: nginx"),
    "redirect": http("302 Found", b"", "Location: http://127.0.0.1:11434/"),
    "near-miss": http("200 OK", b"Ollama is running", "Server: llama.cpp proxy").replace(b"running", b"stopped"),
    "endless": b"HTTP/1.1 200 OK\r\n" + b"X: " + b"y" * 60000,
    "banner": b"SSH-2.0-OpenSSH_9.6\r\n",
    "silent": None,
}


def serve(address, kinds, seen):
    """Start one listener for each (kind, port). Every request is appended to seen as [kind, text]."""
    def talk(client, kind):
        with client:
            client.settimeout(5)
            try:
                data = client.recv(4096)
                seen.append([kind, data.decode("latin-1")])
                if KINDS[kind] is None:
                    time.sleep(5)
                else:
                    client.sendall(KINDS[kind])
            except OSError:
                pass

    def accept(listener, kind):
        while True:
            try:
                client, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=talk, args=(client, kind), daemon=True).start()

    listeners = []
    for kind, port in kinds:
        listeners.append(socket.create_server((address, port)))
        threading.Thread(target=accept, args=(listeners[-1], kind), daemon=True).start()
    return listeners


if __name__ == "__main__":
    class Printed(list):
        def append(self, item):
            sys.stdout.write(json.dumps(item) + "\n")  # One write, so threads never share a line.
            sys.stdout.flush()

    serve(sys.argv[1], [(kind, int(port)) for kind, port in (item.split(":") for item in sys.argv[2:])], Printed())
    print("ready", flush=True)
    threading.Event().wait()
