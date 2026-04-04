"""LLM backend — uses Claude Code CLI (Max plan) by default, litellm as fallback."""

from __future__ import annotations

import json
import subprocess


def completion(prompt: str, config: dict, json_mode: bool = True) -> str:
    """Send a prompt to LLM and return the response text.

    Uses Claude Code CLI (`claude --print`) by default to leverage Max plan.
    Falls back to litellm if configured with `backend: litellm`.
    """
    backend = config.get("backend", "claude_cli")

    if backend == "claude_cli":
        return _claude_cli(prompt, config)
    elif backend == "litellm":
        return _litellm(prompt, config, json_mode)
    else:
        raise ValueError(f"Unknown LLM backend: {backend}")


def _claude_cli(prompt: str, config: dict) -> str:
    """Call claude CLI with --print flag."""
    cmd = ["claude", "--print", "--no-input", "-p", prompt]

    model = config.get("model")
    if model:
        cmd.extend(["--model", model])

    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=config.get("timeout", 120),
    )

    if result.returncode != 0:
        raise RuntimeError(f"claude CLI failed: {result.stderr[:500]}")

    return result.stdout.strip()


def _litellm(prompt: str, config: dict, json_mode: bool) -> str:
    """Fallback: use litellm for direct API calls."""
    import litellm

    model = config.get("model", "anthropic/claude-sonnet-4-20250514")
    kwargs: dict = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
    }
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}

    response = litellm.completion(**kwargs)
    return response.choices[0].message.content
