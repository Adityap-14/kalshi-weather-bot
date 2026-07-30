"""Capture the EXACT (system, user_message, tool_schema) decision_agent sends,
by intercepting call_tool, so we can replay it across models faithfully."""
import pickle, sys
import llm_client

_orig = llm_client.call_tool
def _capture(system, user_message, tool_name, tool_schema, max_tokens=4000):
    pickle.dump({"system": system, "user_message": user_message,
                 "tool_name": tool_name, "tool_schema": tool_schema,
                 "max_tokens": max_tokens},
                open(r"C:\Reports\_payload.pkl", "wb"))
    print(f"[capture] saved payload: user_msg={len(user_message)} chars", flush=True)
    raise SystemExit(0)  # stop the pipeline cleanly right after capture

llm_client.call_tool = _capture

# Force re-extraction: remove today's cache so main() actually calls the LLM path.
from pathlib import Path
for p in Path(r"C:\Reports\PurpleSalmon\2026-05-29").glob("pdf-extraction-cache.json"):
    p.unlink()
    print(f"[capture] removed cache {p}", flush=True)

import decision_agent
try:
    decision_agent.main()
except SystemExit:
    pass
