"""Replay the captured production payload across NVIDIA models using the REAL
decision_agent schema. Reports whether each model actually fills analyzed_positions."""
import os, sys, time, json, pickle
from openai import OpenAI
sys.stdout.reconfigure(line_buffering=True)

P = pickle.load(open(r"C:\Reports\_payload.pkl", "rb"))
system, user_msg = P["system"], P["user_message"]
tool_name, tool_schema = P["tool_name"], P["tool_schema"]

client = OpenAI(api_key=os.environ["NVIDIA_API_KEY"],
                base_url="https://integrate.api.nvidia.com/v1",
                timeout=180.0, max_retries=0)

TOOLS = [{"type": "function", "function": {
    "name": tool_name,
    "description": tool_schema.get("description", ""),
    "parameters": tool_schema["input_schema"],
}}]

CANDIDATES = [
    "meta/llama-4-maverick-17b-128e-instruct",
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "qwen/qwen3.5-122b-a10b",
    "nvidia/llama-3.3-nemotron-super-49b-v1.5",
]

print(f"payload user_msg={len(user_msg)} chars (~{len(user_msg)//4} tok)\n", flush=True)
print(f"{'model':<44} {'lat':>7} {'out_tok':>8}  analyzed_positions", flush=True)
print("-" * 90, flush=True)
for model in CANDIDATES:
    t = time.time()
    try:
        r = client.chat.completions.create(
            model=model, max_tokens=8000,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user_msg}],
            tools=TOOLS,
            tool_choice={"type": "function", "function": {"name": tool_name}},
        )
        lat = time.time() - t
        m = r.choices[0].message
        if not m.tool_calls:
            print(f"{model:<44} {lat:>6.1f}s {r.usage.completion_tokens:>8}  NO TOOL CALL", flush=True)
            continue
        raw = m.tool_calls[0].function.arguments
        try:
            d = json.loads(raw)
            ap = d.get("analyzed_positions") or []
            approved = sum(1 for p in ap if p.get("pdf_status") == "APPROVED")
            print(f"{model:<44} {lat:>6.1f}s {r.usage.completion_tokens:>8}  "
                  f"{len(ap)} positions ({approved} APPROVED)", flush=True)
        except json.JSONDecodeError as e:
            print(f"{model:<44} {lat:>6.1f}s {r.usage.completion_tokens:>8}  "
                  f"BAD JSON ({str(e)[:30]}) raw_len={len(raw)}", flush=True)
    except Exception as e:
        lat = time.time() - t
        print(f"{model:<44} {lat:>6.1f}s {'-':>8}  FAIL — {str(e).replace(chr(10),' ')[:45]}", flush=True)
