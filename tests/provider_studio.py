"""Studio qualification checks shared by the two disposable hosts."""


def check_startup_help(page, control):
    """Inspect the current labels without changing startup, sharing, or Link."""
    page.keyboard.press("Control+,")
    control(page, r"run .*server .*login|start .*server .*login").wait_for(state="visible", timeout=15000)
    control(page, r"LM Link").wait_for(state="visible", timeout=15000)
    page.keyboard.press("Escape")
    control(page, r"^(?:Model Server|Developer(?: Mode)?)$").click(timeout=15000)
    control(page, r"^(?:Local )?Server Settings$").click(timeout=15000)
    for pattern in ("Serve on Local Network", "Require Authentication", "Just in Time Model Loading"):
        control(page, pattern).wait_for(state="visible", timeout=15000)
    page.keyboard.press("Escape")
    print("PASS Studio startup and serving labels", flush=True)


def check_idle(api, run, model):
    run("unload", model)
    status, inventory = api("/api/v1/models")
    assert status == 200
    candidate, = [entry for entry in inventory["models"] if entry.get("type") == "llm"]
    assert candidate["loaded_instances"] == []
    key = candidate["key"]
    status, reply = api("/v1/chat/completions", None, {
        "model": key, "messages": [{"role": "user", "content": "Say hello."}], "max_tokens": 24})
    assert status == 200 and reply["choices"][0]["message"]["content"].strip()
    status, inventory = api("/api/v1/models")
    assert status == 200
    current, = [entry for entry in inventory["models"] if entry["key"] == key]
    instance, = current["loaded_instances"]
    run("unload", instance["id"])
    print("PASS Studio idle model loaded on request", flush=True)
