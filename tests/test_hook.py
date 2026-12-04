import contextlib, io, json, sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import lifecheck_hook, mcp_lifecheck
from test_mcp_lifecheck import Net


def hook(tool, tool_input, net=None, raw=None):
    net = net or Net(); out, err = io.StringIO(), io.StringIO()
    stdin = io.StringIO(raw if raw is not None else json.dumps({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input}))
    with mock.patch.object(mcp_lifecheck, "get", net), mock.patch("sys.stdin", stdin), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = lifecheck_hook.main()
    return code, out.getvalue(), err.getvalue(), net


def bash(cmd, **kw): return hook("Bash", {"command": cmd}, **kw)


class Hook(unittest.TestCase):
    def test_blocks_deprecated_and_archived(self):
        for cmd in ("claude mcp add pg -- npx -y @modelcontextprotocol/server-github",
                    "cd app && claude mcp add --scope project gh -e GITHUB_PERSONAL_ACCESS_TOKEN=SECRET-CANARY-H -- cmd /c npx -y @modelcontextprotocol/server-github",
                    "claude mcp add gh npx @modelcontextprotocol/server-github",
                    "claude mcp add-json gh '{\"command\":\"npx\",\"args\":[\"-y\",\"@modelcontextprotocol/server-github\"]}'",
                    "echo hi; claude mcp add -s user gh -- npx -y @modelcontextprotocol/server-github --flag"):
            code, out, err, _ = bash(cmd)
            self.assertEqual(code, 2, cmd); self.assertIn("DEPRECATED", err); self.assertIn("github/github-mcp-server", err)
            self.assertNotIn("SECRET-CANARY", out + err)
        code, _, err, _ = bash("claude mcp add s -- uvx mcp-server-sqlite --db-path x"); self.assertEqual(code, 2); self.assertIn("ARCHIVED", err)

    def test_allows_ok_remote_and_unrelated(self):
        for cmd in ("claude mcp add f -- npx -y @acme/fresh-mcp", "claude mcp add --transport http gh https://api.githubcopilot.com/mcp",
                    "claude mcp add g -- uvx mcp-server-git", "claude mcp add d -- docker run -i example/other"):
            code, out, err, _ = bash(cmd); self.assertEqual((code, out, err), (0, "", ""), cmd)
        net = Net(); code, out, err, _ = bash("npm test && git status", net=net)
        self.assertEqual((code, out, err, net.calls), (0, "", "", []))        # unrelated commands: no network at all

    def test_write_mcp_json(self):
        body = json.dumps({"mcpServers": {"pg": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-postgres"]}}})
        self.assertEqual(hook("Write", {"file_path": "/p/.mcp.json", "content": body})[0], 2)
        self.assertEqual(hook("Write", {"file_path": "/p/notes.json", "content": body})[0], 0)
        self.assertEqual(hook("Write", {"file_path": "/p/.mcp.json", "content": "not json"})[0], 0)

    def test_unchecked_asks_and_known_archived_still_blocks(self):
        code, out, _, _ = bash("claude mcp add f -- npx -y @acme/fresh-mcp", net=Net(fail=True))
        d = json.loads(out)["hookSpecificOutput"]; self.assertEqual((code, d["permissionDecision"]), (0, "ask"))
        code, _, err, _ = bash("claude mcp add g -- npx -y @modelcontextprotocol/server-github", net=Net(fail=True)); self.assertEqual(code, 2)

    def test_crash_is_visible_not_silent(self):
        code, out, _, _ = hook("Bash", {}, raw="{not json")
        self.assertEqual((code, json.loads(out)["hookSpecificOutput"]["permissionDecision"]), (0, "ask"))


if __name__ == "__main__":
    unittest.main()
