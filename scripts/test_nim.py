"""Live test of the NVIDIA NIM chat/completions endpoint:
streaming, multilingual reply, and OpenAI-style tool calling.

The API key is read from the NVIDIA_API_KEY env var and is never stored.
"""
import json
import os
import sys

import requests

BASE = "https://integrate.api.nvidia.com/v1/chat/completions"
KEY = os.environ.get("NVIDIA_API_KEY", "")
MODEL = os.environ.get("NIM_MODEL", "thinkingmachines/inkling-2-mini")

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_voice_members",
            "description": "List the members currently in the Discord voice channel.",
            "parameters": {
                "type": "object",
                "properties": {
                    "channel_id": {
                        "type": "string",
                        "description": "ID of the voice channel",
                    }
                },
                "required": [],
            },
        },
    }
]


def chat(payload, label, stream=True):
    payload = dict(payload)
    payload.setdefault("model", MODEL)
    payload.setdefault("temperature", 0.6)
    payload.setdefault("max_tokens", 512)
    payload["stream"] = stream
    headers = {
        "Authorization": f"Bearer {KEY}",
        "Accept": "text/event-stream" if stream else "application/json",
        "Content-Type": "application/json",
    }
    print(f"\n===== {label} =====")
    print(f"model={MODEL} stream={stream}")
    try:
        r = requests.post(BASE, headers=headers, json=payload, stream=stream, timeout=120)
    except Exception as e:  # noqa: BLE001
        print(f"REQUEST FAILED: {e}")
        return None
    print(f"HTTP {r.status_code}")
    if r.status_code >= 400:
        print(r.text[:800])
        return None
    if not stream:
        j = r.json()
        print(json.dumps(j, indent=2)[:1500])
        return j
    content_parts = []
    reasoning_parts = []
    tool_calls = {}
    for raw in r.iter_lines():
        if not raw:
            continue
        line = raw.decode("utf-8")
        if line.startswith("event:") or line.startswith(":"):
            continue
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            j = json.loads(data)
        except Exception:
            continue
        choices = j.get("choices") or []
        if not choices:
            continue
        delta = choices[0].get("delta", {}) or {}
        if delta.get("content"):
            content_parts.append(delta["content"])
        rc = delta.get("reasoning_content") or delta.get("reasoning")
        if rc:
            reasoning_parts.append(rc)
        tcs = delta.get("tool_calls")
        if tcs:
            for tc in tcs:
                idx = tc.get("index", 0)
                slot = tool_calls.setdefault(idx, {"id": "", "name": "", "args": ""})
                if tc.get("id"):
                    slot["id"] += tc["id"]
                fn = tc.get("function", {}) or {}
                if fn.get("name"):
                    slot["name"] += fn["name"]
                if fn.get("arguments"):
                    slot["args"] += fn["arguments"]
    content = "".join(content_parts)
    reasoning = "".join(reasoning_parts)
    if reasoning:
        print(f"REASONING (truncated): {reasoning[:160]}...")
    print(f"CONTENT: {content[:500]!r}")
    for idx in sorted(tool_calls):
        tc = tool_calls[idx]
        print(f"TOOL_CALL[{idx}]: id={tc['id']!r} name={tc['name']!r} args={tc['args']!r}")
    return {"content": content, "tool_calls": tool_calls}


def main():
    if not KEY:
        print("NVIDIA_API_KEY env var missing")
        sys.exit(2)

    # 1. plain streaming, mirrors the user's snippet
    chat(
        {
            "messages": [{"role": "user", "content": "Reply with exactly: Theo online."}],
            "reasoning_effort": "none",
        },
        "plain streaming + reasoning_effort=none",
    )

    # 2. multilingual mirroring (persona requirement)
    chat(
        {
            "messages": [
                {
                    "role": "system",
                    "content": "You are Theo, a friendly voice assistant in a Discord call. Always mirror the language of the speaker. Keep replies short and spoken-style.",
                },
                {"role": "user", "content": "你好，现在几点了？"},
            ],
            "reasoning_effort": "none",
        },
        "multilingual reply",
    )

    # 3. tool calling with an OpenAI-style schema
    chat(
        {
            "messages": [
                {
                    "role": "system",
                    "content": "You are Theo, a voice assistant in a Discord call. Use the provided tools when they help. Keep replies short and spoken-style.",
                },
                {"role": "user", "content": "Who is in the voice channel right now?"},
            ],
            "tools": TOOLS,
            "tool_choice": "auto",
        },
        "tool calling",
    )


if __name__ == "__main__":
    main()
