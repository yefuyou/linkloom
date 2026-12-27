#!/usr/bin/env python3
"""Fake claude/codex CLI. Behaviour is chosen by FAKE_CLI_MODE.

FAKE_CLI_RECORD (a file path) receives a JSON dump of argv, stdin and env.
Claude style is used when argv contains --output-format, otherwise codex style.
"""
import json
import os
import sys
import time

mode = os.environ.get("FAKE_CLI_MODE", "success")
stdin = sys.stdin.read()
record = os.environ.get("FAKE_CLI_RECORD")
schema_file = sys.argv[sys.argv.index("--output-schema") + 1] if "--output-schema" in sys.argv else None
schema_text = None
if schema_file:
    with open(schema_file, encoding="utf-8") as sf:
        schema_text = sf.read()
if record:
    with open(record, "w", encoding="utf-8") as fh:
        json.dump({"argv": sys.argv[1:], "stdin": stdin, "env": dict(os.environ),
                   "schema_file": schema_file, "schema_text": schema_text,
                   "cwd": os.getcwd()}, fh)

claude = "--output-format" in sys.argv
payload = {"answer": 42}

if mode == "timeout":
    time.sleep(30)
elif mode == "nonzero":
    sys.stderr.write("boom: something failed api_key=sk-abcdefghijklmnopqrstuvwxyz123456\n")
    sys.exit(3)
elif mode == "not_logged_in":
    sys.stderr.write("Error: Not logged in. Please run /login\n")
    sys.exit(1)
elif mode == "envelope_not_logged_in":
    print(json.dumps({"type": "result", "is_error": True, "result": "Invalid API key. Please run /login"}))
elif mode == "invalid_json":
    print("this is definitely { not json")
elif mode == "text":
    print("plain text answer")
elif mode == "fenced":
    print("```json\n" + json.dumps(payload) + "\n```")
elif mode == "plain_json":
    print(json.dumps(payload))
elif mode == "structured":
    print(json.dumps({"type": "result", "is_error": False, "result": "done", "structured_output": payload,
                      "usage": {"input_tokens": 1, "output_tokens": 2}}))
elif claude:
    print(json.dumps({"type": "result", "is_error": False, "result": json.dumps(payload),
                      "usage": {"input_tokens": 5, "output_tokens": 7}}))
else:
    print(json.dumps(payload))
