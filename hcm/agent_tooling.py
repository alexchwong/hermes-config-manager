"""Private atomic file writer shared by maintenance and recovery."""
import os
from pathlib import Path
import tempfile


def write_file(path, data, mode):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def retired_files(home, state):
    """Recognize only exact, parameterized d0583c7 copies in the original locations."""
    import hashlib
    import json
    import shlex
    import stat
    import sys

    launcher = home / ".local/bin/hermes-agent-setup"
    skill = home / ".hermes/skills/agent-admin/spawn-agent/SKILL.md"
    usage = home / ".hermes/skills/.usage.json"
    replacements = (
        (launcher, 0o700, "474aa3c9a787402e89e15b9ea3d0dc6729453e595fd76a4c5a35c54f8979cad5",
         {"@HCM_SOURCE@": shlex.quote(str(Path(__file__).resolve().parent.parent)),
          "@HCM_STATE_HOME@": shlex.quote(str(state.parent)), "@HCM_PYTHON@": shlex.quote(sys.executable)}),
        (skill, 0o600, "5e8b7895805fd65c8f7c344ae3bc9f1fda59a63c66dd7cbf59e763168ee8c16e",
         {"@HCM_REQUESTS@": str(state / "requests")}),
    )
    def read(path, mode):
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or path.resolve(strict=True) != path or stat.S_IMODE(info.st_mode) != mode or info.st_size > 262144):
            raise ValueError("Preserve unrecognized legacy files. Verify the original helper and registrations manually before considering cleanup.")
        return path.read_bytes()

    matches = {}
    for path, mode, digest, markers in replacements:
        try:
            raw = read(path, mode)
            text = raw.decode()
            for marker, value in sorted(markers.items(), key=lambda pair: -len(pair[1])):
                if marker in text or text.count(value) != 1:
                    raise ValueError("Unknown helper installation. Verify the original helper and registrations manually before considering cleanup.")
                text = text.replace(value, marker)
            if hashlib.sha256(text.encode()).hexdigest() == digest:
                matches[path] = raw
        except (OSError, ValueError, RuntimeError):
            continue
    if skill in matches and os.path.lexists(usage):
        try:
            raw = read(usage, 0o600)
            current = json.loads(raw)
            if not isinstance(current, dict) or current.get("spawn-agent") != {"locked": True}:
                raise ValueError("Unknown skill registration. Verify the original helper and registrations manually before considering cleanup.")
            matches[usage] = raw
        except (OSError, ValueError, RuntimeError):
            del matches[skill]
    return matches
