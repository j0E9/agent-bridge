"""Run on a computer without Claude Code and Codex (GitHub's), with Agent Bridge open: installs both with the real scripts.
Run: python tests/fresh_computer.py"""
import json
import sys
import time
from urllib.request import Request, urlopen


def call(data=None):
    body = json.dumps(data).encode() if data else None
    with urlopen(Request("http://127.0.0.1:8765/api/setup", body, {"Content-Type": "application/json"}), timeout=60) as r:
        return json.load(r)


start = call()
print("before:", start)
assert not any(t["installed"] for t in start.values()), "This computer already has one."
for name in start:
    call({"name": name, "action": "install"})
end, now = time.time() + 900, call()
while any(t["doing"] for t in now.values()) and time.time() < end:
    time.sleep(3)
    now = call()
print("after:", now)
sys.exit(0 if all(t["installed"] and t["signed_in"] is False and not t["error"] for t in now.values()) else 1)
