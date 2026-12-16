#!/usr/bin/env python3
"""PreToolUse hook of an interactive agy study session. Standard library only.

openstudy writes it into the session's plugin (`hooks.json`, matcher `*`) as
`python3 agy_hook.py <root>...`, the folders the session may edit without
asking (session_policy.edit_roots). agy sends each tool call as JSON on stdin; the hook prints
`{"decision": "allow" | "force_ask" | "deny"}` from session_policy.agy_decision.

The session runs in agy's auto mode, so this hook is the gate. Tested on agy 1.5.31/1.5.32:
in auto mode `allow` runs the call, `force_ask` prompts, and `ask` lets auto mode
run it unasked; in default mode `allow` still prompts. So the policy's "ask" goes out
as `force_ask`, and on any error the hook answers `force_ask` too. A hook that does
not answer at all (timeout, missing interpreter) lets agy run the call.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def main() -> None:
    try:
        import session_policy
        call = json.loads(sys.stdin.read() or "{}")
        decision = session_policy.agy_decision(call, sys.argv[1:])
    except BaseException:
        decision = "ask"
    if decision not in ("allow", "deny"):
        decision = "force_ask"
    out = {"decision": decision}
    if decision != "allow":
        out["reason"] = ("openstudy: secret files are off limits" if decision == "deny"
                         else "openstudy: this call needs your OK")
    print(json.dumps(out))


if __name__ == "__main__":
    main()
