---
name: spawn-agent
description: Propose and create a Hermes profile with the owner's explicit approval.
---

# Create a Hermes profile

Use this skill from the default agent when the owner asks for a new profile. Determine whether the owner wants a local model or ChatGPT. If unclear, ask “Local (your model on this machine) or cloud (ChatGPT)?” Use Docker for either kind unless the owner explicitly requests host execution for a local agent. Host execution can read the files available to the Linux account. Workspace rules are instructions and Docker-group membership grants root-equivalent access.

Use the supplied name or propose one with lowercase letters and digits and at most one dash. Describe the requested role in no more than two sentences from the current request. Exclude credentials, files, material from past conversations and other agents' content. Do not infer access beyond the owner's request.

Present the name, kind, role and access, then ask “Create it?” Wait for a clear yes to these details.

- Local Docker can write its own folder and read the shared workspace.
- Local host starts in its own folder with the Linux account's host access.
- Cloud Docker can write its own folder and read the shared cloud folders. The local-agent folders are outside its mounts. By default it has no Kanban, browser, vision, computer use, mixture-of-agents or cron toolset.

After approval, use the file-writing tool to write one JSON object to a new file in `@HCM_REQUESTS@`. The object must have exactly the keys `name`, `mode` and `role`. Set `mode` to `docker`, `host` or `cloud`. Pass the role as a JSON string and preserve its characters. Keep the request file path out of the role. Use a new filename made of 32 lowercase hexadecimal characters followed by `.json`.

Call `hermes-agent-setup --confirmed-request <filename>` once using just that filename. The setup program reads the JSON as data. Never interpolate role text in the terminal command, write it into shell source, edit the dispatch list or retry with different arguments.

Relay only the `RESULT:`, `NEXT:` and `ERROR:` lines. If the setup is refused or stops partway, report that outcome. For a cloud profile, leave login, first contact and any message, task or file transfer to the owner. Do not contact the profile on their behalf.
