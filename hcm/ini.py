"""Preserving edits for the supported WSL configuration keys."""
from pathlib import Path
import re

HARDENING = (
    ("boot", "systemd", "true"),
    ("automount", "enabled", "false"),
    ("interop", "enabled", "false"),
)
SECTION = re.compile(r"^\s*\[([^\]\r\n]+)\]\s*(?:[;#].*)?$")
SETTING = re.compile(r"^(\s*[^=;#\s][^=]*?\s*=\s*)([^;#]*?)(\s*(?:[;#].*)?)$")


def merge(text, settings=HARDENING):
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    for section, key, value in settings:
        sections = []
        for index, raw in enumerate(lines):
            line = raw.rstrip("\r\n")
            match = SECTION.fullmatch(line)
            if match:
                sections.append((index, match.group(1).strip().lower()))
            elif line.lstrip().startswith("["):
                raise ValueError("Malformed section header. Review the configuration before editing. Back up the file, then keep one section per name and one key=value entry per setting.")
        matches = [i for i, name in sections if name == section.lower()]
        if len(matches) > 1:
            raise ValueError(f"Duplicate section [{section}]. Back up the file, then keep one section per name and one key=value entry per setting.")
        if not matches:
            if lines and not lines[-1].endswith(("\n", "\r")):
                lines[-1] += newline
            if lines and lines[-1].strip():
                lines.append(newline)
            lines.extend([f"[{section}]{newline}", f"{key}={value}{newline}"])
            continue
        start = matches[0]
        stop = next((i for i, _ in sections if i > start), len(lines))
        entries = []
        for index in range(start + 1, stop):
            raw = lines[index]
            line = raw.rstrip("\r\n")
            if not line.strip() or line.lstrip().startswith(("#", ";")):
                continue
            match = SETTING.fullmatch(line)
            if not match:
                raise ValueError(f"Unrecognised configuration entry in [{section}]. Back up the file, then keep one section per name and one key=value entry per setting.")
            if match.group(1).split("=", 1)[0].strip().lower() == key.lower():
                entries.append((index, raw, line, match))
        if len(entries) > 1:
            raise ValueError(f"Duplicate key {key} in [{section}]. Back up the file, then keep one section per name and one key=value entry per setting.")
        if entries:
            index, raw, line, match = entries[0]
            lines[index] = f"{match.group(1)}{value}{match.group(3)}{raw[len(line):]}"
        else:
            if stop > 0 and not lines[stop - 1].endswith(("\n", "\r")):
                lines[stop - 1] += newline
            lines.insert(stop, f"{key}={value}{newline}")
    return "".join(lines)


def observed_wsl_config(path=Path("/etc/wsl.conf")):
    if path.is_symlink():
        raise ValueError("Refusing a symlink for /etc/wsl.conf. Have your administrator verify the link and restore a regular system file.")
    try:
        with path.open("rb") as source:
            content = source.read(65537)
    except FileNotFoundError:
        content = b""
    if len(content) > 65536:
        raise ValueError("The WSL configuration exceeds the supported size. Back up /etc/wsl.conf and simplify duplicate or obsolete entries.")
    return content.decode("utf-8")
