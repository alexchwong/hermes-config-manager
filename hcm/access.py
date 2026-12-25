"""Update the terminal mapping during profile management."""

import json
import re

from hcm.discovery import safe_load, YAMLError


def replace_terminal(raw, original, terminal):
    """Replace only the top-level terminal mapping, retaining unrelated text."""
    expected = {**original, "terminal": terminal}
    encoded = json.dumps(terminal, sort_keys=True)
    try:
        json.loads(raw)
    except json.JSONDecodeError:
        if not safe_load:
            raise ValueError("Run sudo apt install python3-yaml in Ubuntu and restart HCM before updating this profile.") from None
        newline = "\r\n" if "\r\n" in raw else "\n"
        matches = list(re.finditer(r"(?m)^terminal:[^\r\n]*(?:\r?\n|$)", raw))
        if "terminal" not in original and not matches:
            proposed = raw + newline + "terminal: " + encoded + newline
        elif len(matches) == 1 and isinstance(original.get("terminal"), dict):
            match = matches[0]
            rest = raw[match.end() :]
            following = re.search(r"(?m)^[^\s#]", rest)
            tail = rest[following.start() :] if following else ""
            proposed = raw[: match.start()] + "terminal: " + encoded + newline + tail
        else:
            raise ValueError("The terminal settings cannot be identified safely. Back up the profile and check the terminal section for invalid YAML or duplicate entries.")
        try:
            observed = safe_load(proposed)
        except YAMLError:
            raise ValueError("The YAML profile could not be updated safely. Back up the profile and check the terminal section for invalid YAML or duplicate entries.") from None
    else:
        if "terminal" in original:
            matches = list(re.finditer(r'"terminal"\s*:\s*', raw))
            if len(matches) != 1:
                raise ValueError("The terminal mapping is ambiguous. Back up the profile and check the terminal section for invalid YAML or duplicate entries.")
            start = matches[0].end()
            previous, end = json.JSONDecoder().raw_decode(raw, start)
            if previous != original["terminal"]:
                raise ValueError("The current terminal settings could not be identified. Back up the profile and check the terminal section for invalid YAML or duplicate entries.")
            proposed = raw[:start] + encoded + raw[end:]
        else:
            end = raw.rindex("}")
            proposed = raw[:end] + ("," if original else "") + '"terminal":' + encoded + raw[end:]
        observed = json.loads(proposed)
    if observed != expected:
        raise ValueError("The update would change unrelated profile settings. Back up the profile and check the terminal section for invalid YAML or duplicate entries.")
    return proposed
