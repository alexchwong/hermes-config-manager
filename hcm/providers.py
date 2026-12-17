"""Classify the configured inference provider independently of execution policy."""

import re
from urllib.parse import urlsplit

CLOUD = {
    "openai",
    "openai-codex",
    "anthropic",
    "openrouter",
    "google",
    "gemini",
    "groq",
    "mistral",
    "deepseek",
    "xai",
    "nous",
    "nous-portal",
    "azure",
    "bedrock",
    "together",
    "fireworks",
    "github-copilot",
    "zai",
    "kimi",
    "minimax",
    "qwen-cloud",
}
LOCAL = {"lmstudio", "lm-studio", "llmster", "ollama", "llama-cpp", "llamacpp", "local"}


def inference(model):
    """Only reveal the provider identifier, never endpoint URLs or credentials."""
    if not isinstance(model, dict):
        return "Unknown", "Unknown"
    provider = model.get("provider")
    if not isinstance(provider, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", provider):
        provider = "Unknown"
    key = provider.lower()
    endpoint = model.get("base_url")
    if endpoint:
        try:
            url = urlsplit(endpoint if isinstance(endpoint, str) else "")
            if url.scheme not in ("http", "https") or not url.hostname or url.username:
                return provider, "Unknown"
            if url.hostname in ("localhost", "127.0.0.1", "::1"):
                return provider, "Local" if key not in CLOUD else "Unknown"
            if key not in CLOUD:
                return provider, "Unknown"
        except ValueError:
            return provider, "Unknown"
    return provider, "Local" if key in LOCAL else "Cloud" if key in CLOUD else "Unknown"
