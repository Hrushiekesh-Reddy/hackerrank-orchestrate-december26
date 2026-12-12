"""Thin model client: reads the key from the environment, logs every call's tokens for usage_report.md."""
import json
import os
import threading
import time

KEY_VARS = ("ORCH_ANTHROPIC_KEY", "ANTHROPIC_API_KEY")
USAGE_LOG = os.environ.get("ORCH_USAGE_LOG", "usage_log.jsonl")
_lock = threading.Lock()
_client = None


def api_key():
    for v in KEY_VARS:
        if os.environ.get(v):
            return os.environ[v], v
    raise RuntimeError("No model key: set ORCH_ANTHROPIC_KEY or ANTHROPIC_API_KEY")


def client():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.Anthropic(api_key=api_key()[0], max_retries=4)
    return _client


def call(model, system, messages, max_tokens=4000, tag="", **kw):
    """One model call. Appends model, tag and token counts to the usage log; never logs the key."""
    t0 = time.time()
    resp = client().messages.create(model=model, system=system, messages=messages, max_tokens=max_tokens, **kw)
    rec = {"ts": round(t0, 1), "model": model, "tag": tag, "seconds": round(time.time() - t0, 2),
           "input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens}
    with _lock, open(USAGE_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")
    return resp
