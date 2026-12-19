"""Exercise Ubuntu sudo policy and ticket behavior under a real terminal."""
import errno
import os
import pty
import re
import select
import signal
import subprocess
import sys
import time

from hcm import privilege


def examine(binary, expect):
    privilege.SUDO = f"/usr/bin/{binary}"
    id_command = ["/usr/bin/id", "-u"]
    try:
        privilege.verify_policy({"actions": [id_command, ["/usr/bin/true"]]})
        assert expect == "password", "An unqualified fixture policy passed."
        result = privilege.invoke([privilege.SUDO, "-n", "--", *id_command], capture=True)
        assert (result.returncode, result.stdout.strip()) == (0, "0")
        if binary == "sudo" and privilege.invoke([privilege.SUDO, "--version"], capture=True).stdout.startswith("sudo-rs "):
            other = subprocess.run([privilege.SUDO, "-n", "true"], start_new_session=True,
                                   env=privilege.ENV, text=True, capture_output=True, timeout=10)
            assert other.returncode and other.stderr.strip() == privilege.RUST_0213_PASSWORD_REQUIRED
        assert privilege.invoke([privilege.SUDO, "-n", "--", "/usr/bin/true"]).returncode == 0
    except ValueError as error:
        messages = {
            "passwordless": "Passwordless or unknown",
            "mixed": "for a planned command",
            "denied": "outside the supported password-required policy",
            "unknown": ("Passwordless or unknown" if binary == "sudo-rs"
                        else "outside the supported password-required policy"),
        }
        assert expect in messages and messages[expect] in str(error), str(error)
    finally:
        privilege.invoke([privilege.SUDO, "-k"], capture=True)
    if expect == "password":
        result = privilege.invoke([privilege.SUDO, "-n", "true"], capture=True)
        _, password_required = privilege.policy_adapter(privilege.invoke([privilege.SUDO, "--version"], capture=True))
        assert result.returncode and result.stderr.strip() == password_required


def main():
    binary, expect = sys.argv[1:]
    password = os.environ["HCM_FIXTURE_PASSWORD"].encode()
    pid, terminal = pty.fork()
    if pid == 0:
        examine(binary, expect)
        raise SystemExit(0)
    transcript = bytearray()
    prompts = 0
    until = time.monotonic() + 15
    try:
        while time.monotonic() < until:
            if not select.select([terminal], [], [], 0.2)[0]:
                continue
            try:
                data = os.read(terminal, 4096)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                break
            if not data:
                break
            transcript.extend(data)
            count = len(re.findall(rb"Password:|password for [a-z_][a-z0-9_-]*:", transcript))
            if count > prompts:
                prompts = count
                os.write(terminal, password + b"\n")
        else:
            os.kill(pid, signal.SIGKILL)
            detail = transcript.replace(password, b"[redacted]").decode(errors="replace")
            raise AssertionError(f"{binary} {expect} policy fixture timed out. {detail}")
    finally:
        os.close(terminal)
        _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0, transcript.replace(password, b"[redacted]").decode(errors="replace")
    expected_prompts = int(expect in {"password", "denied"} or (expect == "unknown" and binary == "sudo"))
    assert prompts == expected_prompts, f"Unexpected prompts for {expect}: {prompts}."
    print(f"PASS: real {binary} {expect} fixture")


if __name__ == "__main__":
    main()
