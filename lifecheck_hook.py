#!/usr/bin/env python3
"""Claude Code PreToolUse hook: block adding a deprecated or archived MCP server.

Reads the hook JSON on stdin. Exit 2 blocks the tool call (stderr goes to the agent). Exit 1 would NOT block, so
mcp_lifecheck's own exit codes are never passed through. If a package cannot be checked the user is asked instead."""
import json, re, shlex, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import mcp_lifecheck as lc

FLAG_VALUE = ("-e", "--env", "-s", "--scope", "-t", "--transport", "-H", "--header")


def entries(tool, inp):
    """MCP server entries (as lc.classify takes them) that this tool call would add."""
    if tool == "Write" and Path(str(inp.get("file_path", ""))).name == ".mcp.json":
        try: yield from (json.loads(inp.get("content", "")).get("mcpServers") or {}).values()
        except (ValueError, AttributeError): pass
    if tool != "Bash": return
    for seg in re.split(r"&&|\|\||[;|\n]", str(inp.get("command", ""))):
        try: w = shlex.split(seg)
        except ValueError: continue
        for i in range(len(w) - 2):
            if w[i:i + 2] != ["claude", "mcp"] or w[i + 2] not in ("add", "add-json"): continue
            rest = w[i + 3:]
            if w[i + 2] == "add-json":
                for a in rest:
                    try: yield json.loads(a) if a.startswith("{") else None
                    except ValueError: pass
            elif "--" in rest:  # claude mcp add NAME [flags] -- COMMAND ARGS...
                after = rest[rest.index("--") + 1:]
                if after: yield {"command": after[0], "args": after[1:]}
            else:  # claude mcp add NAME COMMAND ARGS... (claude's own flags skipped)
                pos, j = [], 0
                while j < len(rest):
                    if rest[j] in FLAG_VALUE: j += 2; continue
                    if not rest[j].startswith("-"): pos.append(rest[j])
                    j += 1
                if len(pos) > 1: yield {"command": pos[1], "args": pos[2:]}


def ask(reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                             "permissionDecisionReason": reason}}))


def main():
    try:
        data = json.load(sys.stdin)
        repl, _ = lc.load_repl()
        blocked, unchecked = [], []
        for e in filter(None, entries(data.get("tool_name"), data.get("tool_input") or {})):
            kind, pkg, ver, _ = lc.classify(e)
            if kind not in ("npm", "pypi"): continue
            res, errs = lc.check(pkg, ver, lc.STALE_MONTHS, False, lc.get, kind == "pypi")
            r = {"name": pkg, **res}; lc.advise(r, repl)
            if res["verdict"] in ("DEPRECATED", "ARCHIVED"): blocked.append(f"- {pkg}: {res['verdict']}. {res['reason']}. {r['next']}")
            elif errs: unchecked.append(f"{pkg} ({errs[0]})")
        if blocked:
            print("mcp-lifecheck blocked this install:\n" + "\n".join(blocked) + "\nDo not add this server. Tell the user why, and ask "
                  "how to proceed: the replacement named above, or another maintained server.", file=sys.stderr)
            return 2
        if unchecked: ask("mcp-lifecheck could not fully check: " + "; ".join(unchecked) + ". Allow this install?")
        return 0
    except Exception as e:  # never crash silently: a crash would let the call through unseen
        ask(f"mcp-lifecheck hook failed ({type(e).__name__}); the server was not checked. Allow this install?")
        return 0


if __name__ == "__main__":
    sys.exit(main())
