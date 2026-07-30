"""
llm_client.py

Provider-agnostic LLM client with tool calling. Tries in order:
  1. NVIDIA NIM  meta/llama-4-maverick-17b-128e-instruct (free, best for this schema)
  2. NVIDIA NIM  openai/gpt-oss-120b                     (free, works, near token cap)
  3. NVIDIA NIM  nvidia/llama-3.3-nemotron-super-49b-v1.5 (free, slow backup)
  4. Groq        llama-3.3-70b-versatile                 (free, but 6k TPM)
  5. OpenAI      gpt-4o-mini                             (cheap paid backup)
  6. Anthropic   Claude Sonnet 4.6                       (paid, last resort)

First provider with valid creds + a successful call wins. Failures cascade.

Env vars:
  NVIDIA_API_KEY
  GROQ_API_KEY
  OPENAI_API_KEY
  ANTHROPIC_API_KEY

All providers return the same shape:
  {
    "tool_input": <dict>,   # parsed args from the model's tool call
    "provider": "...",
    "model": "...",
    "input_tokens": int,
    "output_tokens": int,
  }
"""

import json
import os
import time
from functools import partial
from pathlib import Path
from typing import Any


class LLMError(Exception):
    pass


_PERF_LOG = Path(r"C:\Reports\PurpleSalmon\llm-performance.jsonl")


def _log_perf(provider: str, model: str, success: bool, latency_s: float,
              input_tokens: int = 0, output_tokens: int = 0,
              error: str | None = None) -> None:
    """Append one row per provider attempt. Reveals reliability + speed + cost."""
    import datetime
    try:
        _PERF_LOG.parent.mkdir(parents=True, exist_ok=True)
        row = {
            "ts": datetime.datetime.now().isoformat(timespec="seconds"),
            "provider": provider,
            "model": model,
            "success": success,
            "latency_s": round(latency_s, 2),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "error": (error or "")[:200] if not success else None,
        }
        with _PERF_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    except Exception:
        pass  # logging must never block the LLM call


def call_tool(
    system: str,
    user_message: str,
    tool_name: str,
    tool_schema: dict,
    max_tokens: int = 4000,
) -> dict:
    """Try each provider until one succeeds. Returns parsed tool_input + meta."""
    # NVIDIA models first — handle large payloads (big context, generous TPM).
    # Order chosen by a 2026-05-29 probe replaying the REAL decision_agent schema
    # + production payload (~29k input tok, deep per-position schema w/ nested
    # exit_playbook). Each must actually FILL analyzed_positions via tool call:
    #   llama4-maverick -> 4 positions, compact out=2202, reliable  (best for this schema)
    #   gpt-oss-120b    -> 4 positions, but out=7244 (near 8k cap)   (works, riskier)
    #   nemotron-super-49b -> 4 positions, out=3651                 (slow ~114s backup)
    # DROPPED: gpt-oss-20b (reasons until it blows the 8k cap -> NO tool call),
    # qwen3.5-122b (NO tool call), and the old llama-3.3-70b (504s / under-extracts).
    # Note: gpt-oss models "reason" heavily — on a complex schema they can burn the
    # whole token budget and emit an empty/no tool call. Maverick just fills it.
    # Groq -> 6k TPM kills these extractions (413). OpenAI/Anthropic paid backups.
    nvidia_key = os.environ.get("NVIDIA_API_KEY")
    providers = [
        ("nvidia:llama4-maverick", nvidia_key, partial(_call_nvidia, model="meta/llama-4-maverick-17b-128e-instruct")),
        ("nvidia:gpt-oss-120b",    nvidia_key, partial(_call_nvidia, model="openai/gpt-oss-120b")),
        ("nvidia:nemotron-super-49b", nvidia_key, partial(_call_nvidia, model="nvidia/llama-3.3-nemotron-super-49b-v1.5")),
        ("groq",      os.environ.get("GROQ_API_KEY"),      _call_groq),
        ("openai",    os.environ.get("OPENAI_API_KEY"),    _call_openai),
        ("anthropic", os.environ.get("ANTHROPIC_API_KEY"), _call_anthropic),
    ]
    last_err = None
    for name, key, fn in providers:
        if not key:
            continue
        start = time.time()
        try:
            result = fn(key, system, user_message, tool_name, tool_schema, max_tokens)
            elapsed = time.time() - start
            result["provider"] = name
            _log_perf(name, result.get("model", "?"), success=True,
                      latency_s=elapsed,
                      input_tokens=result.get("input_tokens", 0),
                      output_tokens=result.get("output_tokens", 0))
            return result
        except Exception as e:
            elapsed = time.time() - start
            last_err = f"{name}: {e}"
            _log_perf(name, "?", success=False, latency_s=elapsed, error=str(e))
            continue
    raise LLMError(f"All LLM providers failed. Last error: {last_err}")


def _call_groq(key, system, user_msg, tool_name, tool_schema, max_tokens):
    from groq import Groq
    client = Groq(api_key=key)
    resp = client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        max_tokens=max_tokens,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user_msg},
        ],
        tools=[{
            "type": "function",
            "function": {
                "name": tool_name,
                "description": tool_schema.get("description", ""),
                "parameters": tool_schema["input_schema"],
            },
        }],
        tool_choice={"type": "function", "function": {"name": tool_name}},
    )
    msg = resp.choices[0].message
    if not msg.tool_calls:
        raise LLMError("Groq returned no tool calls")
    args = json.loads(msg.tool_calls[0].function.arguments)
    return {
        "tool_input": args,
        "model": resp.model,
        "input_tokens": resp.usage.prompt_tokens,
        "output_tokens": resp.usage.completion_tokens,
    }


def _call_nvidia(key, system, user_msg, tool_name, tool_schema, max_tokens,
                 model="meta/llama-4-maverick-17b-128e-instruct"):
    """NVIDIA NIM has an OpenAI-compatible endpoint.

    timeout/max_retries are explicit: without them a hung NIM call once blocked
    the pipeline for ~900s. Fail fast so the next model/provider gets a turn.
    """
    from openai import OpenAI
    client = OpenAI(api_key=key, base_url="https://integrate.api.nvidia.com/v1",
                    timeout=120.0, max_retries=1)
    resp = client.chat.completions.create(
        model=model,
        max_tokens=max_tokens,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user_msg},
        ],
        tools=[{
            "type": "function",
            "function": {
                "name": tool_name,
                "description": tool_schema.get("description", ""),
                "parameters": tool_schema["input_schema"],
            },
        }],
        tool_choice={"type": "function", "function": {"name": tool_name}},
    )
    msg = resp.choices[0].message
    if not msg.tool_calls:
        raise LLMError("NVIDIA returned no tool calls")
    args = json.loads(msg.tool_calls[0].function.arguments)
    return {
        "tool_input": args,
        "model": resp.model,
        "input_tokens": resp.usage.prompt_tokens,
        "output_tokens": resp.usage.completion_tokens,
    }


def _call_openai(key, system, user_msg, tool_name, tool_schema, max_tokens):
    from openai import OpenAI
    client = OpenAI(api_key=key)
    resp = client.chat.completions.create(
        model="gpt-4o-mini",
        max_tokens=max_tokens,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user_msg},
        ],
        tools=[{
            "type": "function",
            "function": {
                "name": tool_name,
                "description": tool_schema.get("description", ""),
                "parameters": tool_schema["input_schema"],
            },
        }],
        tool_choice={"type": "function", "function": {"name": tool_name}},
    )
    msg = resp.choices[0].message
    if not msg.tool_calls:
        raise LLMError("OpenAI returned no tool calls")
    args = json.loads(msg.tool_calls[0].function.arguments)
    return {
        "tool_input": args,
        "model": resp.model,
        "input_tokens": resp.usage.prompt_tokens,
        "output_tokens": resp.usage.completion_tokens,
    }


def _call_anthropic(key, system, user_msg, tool_name, tool_schema, max_tokens):
    from anthropic import Anthropic
    client = Anthropic(api_key=key)
    resp = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": user_msg}],
        tools=[{
            "name": tool_name,
            "description": tool_schema.get("description", ""),
            "input_schema": tool_schema["input_schema"],
        }],
        tool_choice={"type": "tool", "name": tool_name},
    )
    for block in resp.content:
        if getattr(block, "type", "") == "tool_use" and block.name == tool_name:
            return {
                "tool_input": block.input,
                "model": resp.model,
                "input_tokens": resp.usage.input_tokens,
                "output_tokens": resp.usage.output_tokens,
            }
    raise LLMError("Anthropic returned no tool_use block")
