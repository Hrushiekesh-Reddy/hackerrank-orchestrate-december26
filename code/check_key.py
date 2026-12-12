"""Tiny call to see whether the visible key is accepted. Prints which variable was used, never the key."""
import sys
import llm

model = sys.argv[1] if len(sys.argv) > 1 else "claude-haiku-5-5"
name = llm.api_key()[1]
try:
    r = llm.call(model, "Reply with one word.", [{"role": "user", "content": "Say ok."}], max_tokens=10, tag="key_check")
    print(f"OK via {name}, model {model}: {r.content[0].text!r}, tokens in/out {r.usage.input_tokens}/{r.usage.output_tokens}")
except Exception as e:
    print(f"FAILED via {name}, model {model}: {type(e).__name__}: {str(e)[:200]}")
