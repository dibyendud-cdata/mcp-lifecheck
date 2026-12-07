import contextlib, io, json, os, shutil, sys, tempfile, unittest, urllib.error
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import mcp_lifecheck

FIX = Path(__file__).parent / "fixtures"
OLD, NEW = "2023-01-01T00:00:00.000Z", "2026-10-01T00:00:00.000Z"


def pkg(name, dep=None, repo=None, last=NEW, ver="1.0.0"):
    v = {"version": ver}
    if dep: v["deprecated"] = dep
    if repo: v["repository"] = {"type": "git", "url": repo}
    return {"name": name, "dist-tags": {"latest": ver}, "versions": {ver: v, "2.3.0": dict(v), "2.0.0": dict(v)},
            "time": {"created": OLD, ver: last}, "repository": v.get("repository")}


REGISTRY = {
    "@modelcontextprotocol/server-github": pkg("g", dep="Archived and unmaintained", repo="git+https://github.com/modelcontextprotocol/servers-archived.git"),
    "@modelcontextprotocol/server-brave-search": pkg("b", dep="Package no longer supported."),
    "@modelcontextprotocol/server-filesystem": pkg("f", repo="git+https://github.com/modelcontextprotocol/servers.git"),
    "legacy-mcp": pkg("l", repo="https://github.com/acme/legacy-mcp"),
    "@acme/fresh-mcp": pkg("a"),
}
def pypi(last=NEW, yanked=False, repo=None, classifiers=()):
    f = [{"upload_time_iso_8601": last, "yanked": yanked, "yanked_reason": "bad build" if yanked else None}]
    return {"info": {"version": "1.0.0", "classifiers": list(classifiers), "home_page": None,
                     "project_urls": {"Repository": repo} if repo else None}, "releases": {"1.0.0": f}, "urls": f}


PYPI = {
    "mcp-server-sqlite": pypi(last="2025-04-25T08:27:29.192723Z"),
    "mcp-server-sentry": pypi(last="2025-01-14T01:46:38.964993Z"),
    "mcp-server-git": pypi(repo="https://github.com/modelcontextprotocol/servers/tree/main/src/git"),
    "pypi-flagged-mcp": pypi(), "yanked-mcp": pypi(yanked=True), "inactive-mcp": pypi(classifiers=["Development Status :: 7 - Inactive"]),
}
ARCHIVED_ON_PYPI = {"mcp-server-sqlite", "mcp-server-sentry", "pypi-flagged-mcp"}
GITHUB = {"modelcontextprotocol/servers-archived": True, "modelcontextprotocol/servers": False, "acme/legacy-mcp": True}


class Net:
    def __init__(self, registry=REGISTRY, fail=False, pypi=PYPI): self.calls, self.registry, self.fail, self.pypi = [], registry, fail, pypi
    def __call__(self, url, headers=None):
        self.calls.append((url, dict(headers or {})))
        if self.fail: raise urllib.error.URLError("down")
        if url.startswith("https://registry.npmjs.org/"):
            name = urllib.parse.unquote(url.rsplit("registry.npmjs.org/", 1)[1])
            if name in self.registry: return self.registry[name]
            raise urllib.error.HTTPError(url, 404, "nf", {}, None)
        if url.startswith("https://pypi.org/simple/"):
            name = urllib.parse.unquote(url.split("/simple/", 1)[1].strip("/"))
            if name in ARCHIVED_ON_PYPI: return {"project-status": {"status": "archived"}}
            if name in self.pypi: return {"project-status": {"status": "active"}}
            raise urllib.error.HTTPError(url, 404, "nf", {}, None)
        if url.startswith("https://pypi.org/pypi/"):
            name = urllib.parse.unquote(url.split("/pypi/", 1)[1].rsplit("/json", 1)[0])
            if name in self.pypi: return self.pypi[name]
            raise urllib.error.HTTPError(url, 404, "nf", {}, None)
        if url.startswith("https://api.github.com/repos/"):
            return {"archived": GITHUB[url.split("/repos/")[1]]}
        raise AssertionError("unexpected host " + url)


import urllib.parse


def run(argv, net, env=None):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(mcp_lifecheck, "get", net), mock.patch.dict(os.environ, env or {}), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = mcp_lifecheck.main(argv)
    return code, out.getvalue(), err.getvalue()


def rows(out): return {(r["tool"], r["server"]): r for r in json.loads(out)["results"]}


class Classify(unittest.TestCase):
    def c(self, cmd, args): return mcp_lifecheck.classify({"command": cmd, "args": args})[:3]
    def test_npx_forms(self):
        self.assertEqual(self.c("npx", ["-y", "@s/p@1.2.3", "x"]), ("npm", "@s/p", "1.2.3"))
        self.assertEqual(self.c("npx.cmd", ["--yes", "plain"]), ("npm", "plain", None))
        self.assertEqual(self.c("bunx", ["p@latest"]), ("npm", "p", "latest"))
        self.assertEqual(self.c("pnpm", ["dlx", "@s/p"]), ("npm", "@s/p", None))
        self.assertEqual(self.c("npx", ["-y", "--package=@s/p@2", "bin"]), ("npm", "@s/p", "2"))
        self.assertEqual(self.c("cmd", ["/c", "npx", "-y", "@s/p@1.0.0", "x"]), ("npm", "@s/p", "1.0.0"))
        self.assertEqual(self.c("cmd.exe", ["/C", "npx.cmd", "plain"]), ("npm", "plain", None))
        self.assertEqual(self.c("cmd.exe", ["/d", "/c", "npx.cmd", "--yes", "@microsoft/postgres-mcp", "run", "--no-telemetry"]), ("npm", "@microsoft/postgres-mcp", None))
        self.assertEqual(self.c("cmd.exe", ["/d", "/s", "/c", "uvx", "pkg"]), ("pypi", "pkg", None))
        self.assertEqual(self.c("cmd.exe", ["/d", "/c", "dir"])[0], "other")
        self.assertEqual(self.c("cmd", ["/c", "dir"])[0], "other")
        self.assertEqual(self.c("npx", ["--registry", "https://r.example", "p"]), ("npm", "p", None))
    def test_not_guessed(self):
        for cmd, args in [("docker", ["run", "i"]), ("npx", ["git+https://h/x.git"]), ("npx", ["./local"]), ("node", ["s.js"]), ("npx", ["-y"])]:
            self.assertEqual(self.c(cmd, args)[0], "other", (cmd, args))
        self.assertEqual(mcp_lifecheck.classify({"url": "https://h.example/x"})[0], "remote")
        self.assertEqual(mcp_lifecheck.classify({"type": "http", "url": "https://h.example"})[0], "remote")


    def test_uvx_forms(self):
        for cmd, args, want in [
            ("uvx", ["mcp-server-sqlite", "--db-path", "x"], ("pypi", "mcp-server-sqlite", None)),
            ("uvx", ["--from", "mcp-server-sentry", "mcp-server-sentry"], ("pypi", "mcp-server-sentry", None)),
            ("uvx", ["MCP_Server.Git@1.2.3"], ("pypi", "mcp-server-git", "1.2.3")),
            ("uvx", ["mcp-server-git==2026.1.1"], ("pypi", "mcp-server-git", "2026.1.1")),
            ("uvx", ["--python", "3.12", "pkg"], ("pypi", "pkg", None)),
            ("uv", ["tool", "run", "pkg"], ("pypi", "pkg", None)),
            ("cmd", ["/c", "uvx", "pkg@latest"], ("pypi", "pkg", None)),
            ("uvx", ["--from", "git+https://h/x.git", "cmd"], ("other", None, None)),
            ("uvx", ["./local"], ("other", None, None)),
        ]: self.assertEqual(self.c(cmd, args), want, (cmd, args))


class Redact(unittest.TestCase):
    def test_secrets_removed(self):
        args = ["--api-key", "SECRET-CANARY-1", "--token=SECRET-CANARY-2", "-e", "DB_PASSWORD=SECRET-CANARY-3", "gh" + "p_" + "a1" * 18,
                "Authorization: Bearer SECRET-CANARY-4", "postgresql://u:SECRET-CANARY-5@h.example/db?x=SECRET-CANARY-6", "AbCdEf0123456789AbCdEf0123456789"]
        text = " ".join(mcp_lifecheck.redact(args))
        self.assertNotIn("SECRET-CANARY", text); self.assertNotIn("a1a1a1a1", text)
        self.assertIn("h.example", text)


class Scan(unittest.TestCase):
    def setUp(self):
        self.home, self.cwd = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.old = os.getcwd(); os.chdir(self.cwd)
        h = Path(self.home)
        (h / ".cursor").mkdir(); (h / ".codex").mkdir()
        shutil.copy(FIX / "claude.json", h / ".claude.json")
        shutil.copy(FIX / "cursor_mcp.json", h / ".cursor/mcp.json")
        shutil.copy(FIX / "codex_config.toml", h / ".codex/config.toml")
    def tearDown(self):
        os.chdir(self.old); shutil.rmtree(self.home); shutil.rmtree(self.cwd)

    def test_verdicts_all_three_tools(self):
        net = Net(); code, out, _ = run(["--json", "--home", self.home], net); r = rows(out)
        self.assertEqual(code, 1)
        self.assertEqual(r[("Claude Code", "github")]["verdict"], "DEPRECATED")
        self.assertIn("github/github-mcp-server", r[("Claude Code", "github")]["next"])
        self.assertEqual(r[("Claude Code", "files")]["verdict"], "OK")
        self.assertEqual(r[("Claude Code", "hosted")]["reason"], "remote (vendor-hosted), not checked")
        self.assertEqual(r[("Claude Code", "pg")]["reason"], "not checked in v1")
        self.assertEqual(r[("Cursor", "brave")]["verdict"], "DEPRECATED")
        self.assertIn("@brave/brave-search-mcp-server", r[("Cursor", "brave")]["next"])
        self.assertEqual(r[("Cursor", "old-tool")]["verdict"], "ARCHIVED")      # GitHub archived=true
        self.assertEqual(r[("Cursor", "old-tool")]["next"], mcp_lifecheck.NO_REPL)
        self.assertEqual(r[("Cursor", "py")]["verdict"], "ARCHIVED")             # uvx: sqlite, from the built-in list
        self.assertIn("project status is archived", r[("Cursor", "py")]["reason"])
        self.assertEqual(r[("Claude Code", "sentry")]["verdict"], "ARCHIVED")
        self.assertIn("Sentry's own MCP server", r[("Claude Code", "sentry")]["next"])
        self.assertEqual(r[("Codex CLI", "gitpy")]["verdict"], "OK")             # git is still maintained: not flagged
        self.assertEqual(r[("Cursor", "ok-tool")]["verdict"], "OK")
        self.assertEqual(r[("Codex CLI", "context")]["verdict"], "OK")
        self.assertEqual(r[("Codex CLI", "remote")]["verdict"], "NOT CHECKED")
        self.assertEqual(r[("Codex CLI", "pgdocker")]["reason"], "not checked in v1")

    def test_pypi_signals_and_fallbacks(self):
        cfg = Path(self.cwd) / "y.json"
        cfg.write_text(json.dumps({"mcpServers": {n: {"command": "uvx", "args": [n]} for n in ("yanked-mcp", "inactive-mcp", "mcp-server-git", "mcp-server-sqlite")}}))
        code, out, _ = run(["--json", "--config", str(cfg)], Net()); r = rows(out)
        self.assertEqual(r[("custom", "yanked-mcp")]["verdict"], "DEPRECATED"); self.assertIn("yanked", r[("custom", "yanked-mcp")]["reason"])
        self.assertEqual(r[("custom", "inactive-mcp")]["verdict"], "POSSIBLY UNMAINTAINED")
        self.assertEqual(r[("custom", "mcp-server-git")]["verdict"], "OK")
        self.assertEqual(r[("custom", "mcp-server-sqlite")]["verdict"], "ARCHIVED")
        self.assertIn("project status is archived", r[("custom", "mcp-server-sqlite")]["reason"])
        cfg.write_text(json.dumps({"mcpServers": {"x": {"command": "uvx", "args": ["pypi-flagged-mcp"]}}}))
        code, out, _ = run(["--json", "--config", str(cfg)], Net()); self.assertEqual(rows(out)[("custom", "x")]["verdict"], "ARCHIVED")  # flagged by PyPI, not in built-in list
        cfg.write_text(json.dumps({"mcpServers": {n: {"command": "uvx", "args": [n]} for n in ("yanked-mcp", "inactive-mcp", "mcp-server-git", "mcp-server-sqlite")}}))
        code, out, _ = run(["--json", "--config", str(cfg)], Net(fail=True)); r = rows(out)   # PyPI unreachable
        self.assertEqual(r[("custom", "mcp-server-sqlite")]["verdict"], "ARCHIVED")
        self.assertEqual(r[("custom", "mcp-server-git")]["verdict"], "NOT CHECKED")
        self.assertTrue(json.loads(out)["errors"])

    def check(self, *args, net=None, env=None):
        net = net or Net(); code, out, _ = run(["check", *args], net, env); return code, json.loads(out), out, net

    def test_check_mode_verdicts_and_exit_codes(self):
        for args in (["@modelcontextprotocol/server-github"], ["npx -y @modelcontextprotocol/server-github"],
                     ["npx", "-y", "@modelcontextprotocol/server-github"], ["claude mcp add gh -- npx -y @modelcontextprotocol/server-github"]):
            code, j, _, _ = self.check(*args)
            self.assertEqual((code, j["verdict"], j["ecosystem"], j["package"]), (1, "DEPRECATED", "npm", "@modelcontextprotocol/server-github"), args)
            self.assertIn("github/github-mcp-server", j["next"])
        code, j, _, _ = self.check("@acme/fresh-mcp@2.0.0"); self.assertEqual((code, j["verdict"], j["version"]), (0, "OK", "2.0.0"))
        code, j, _, _ = self.check("--pypi", "mcp-server-sqlite"); self.assertEqual((code, j["verdict"], j["ecosystem"]), (1, "ARCHIVED", "PyPI"))
        code, j, _, _ = self.check("uvx mcp-server-git"); self.assertEqual((code, j["verdict"]), (0, "OK"))
        code, j, _, _ = self.check("docker run -i example/other"); self.assertEqual((code, j["verdict"], j["reason"]), (0, "NOT CHECKED", "not checked in v1"))
        code, j, _, _ = self.check("npx -y @modelcontextprotocol/server-puppeteer"); self.assertEqual(j["next"], mcp_lifecheck.NO_REPL)

    def test_check_mode_failures_and_offline(self):
        code, j, _, _ = self.check("@acme/fresh-mcp", net=Net(fail=True)); self.assertEqual((code, j["verdict"]), (2, "NOT CHECKED")); self.assertTrue(j["errors"])
        code, j, _, _ = self.check("@modelcontextprotocol/server-github", net=Net(fail=True)); self.assertEqual((code, j["verdict"]), (1, "ARCHIVED"))
        net = Net(); code, j, _, _ = self.check("--offline", "@modelcontextprotocol/server-postgres", net=net)
        self.assertEqual((code, j["verdict"], net.calls), (1, "ARCHIVED", []))
        code, out, _ = run(["check", "npx 'unbalanced"], Net()); self.assertEqual(code, 2)

    def test_check_mode_leaks_no_secret(self):
        net = Net(); code, j, out, _ = self.check("npx -y @acme/fresh-mcp --api-key SECRET-CANARY-CHK postgresql://u:SECRET-CANARY-CHK@h/db", net=net, env={"GITHUB_TOKEN": "SECRET-CANARY-CHK"})
        self.assertNotIn("SECRET-CANARY", out)
        for url, hdr in net.calls:
            self.assertNotIn("SECRET-CANARY", url)
            if hdr: self.assertTrue(url.startswith("https://api.github.com/"))

    def test_replacements_file_is_well_formed(self):
        r = json.loads(Path(mcp_lifecheck.__file__).with_name("replacements.json").read_text())["replacements"]
        self.assertGreaterEqual(len(r), 5)
        for k, v in r.items():
            self.assertTrue(v["source"].startswith("https://") and v["replacement"] and v["note"], k)
            self.assertRegex(v["verified"], r"^\d{4}-\d{2}-\d{2}$", k)

    def test_default_output_is_narrow_and_neutral(self):
        net = Net(); code, out, _ = run(["--home", self.home], net)
        table = [l for l in out.splitlines() if l.startswith(("SERVER", "github", "brave", "old-tool"))]
        self.assertTrue(table); self.assertLess(max(map(len, table)), 150)
        self.assertNotIn("Replacing a data-service", out)
        self.assertIn(mcp_lifecheck.NO_REPL, out)
        code, vout, _ = run(["--verbose", "--home", self.home], Net())
        self.assertIn("REASON", vout); self.assertIn("github/github-mcp-server (https://", vout)
        self.assertNotIn("REASON", out)

    def test_project_level_codex_config_is_read(self):
        d = Path(self.cwd) / ".codex"; d.mkdir()
        (d / "config.toml").write_text('[mcp_servers.pgcodex]\ncommand = "cmd.exe"\nargs = ["/d", "/c", "npx.cmd", "--yes", "@modelcontextprotocol/server-github"]\n')
        code, out, _ = run(["--json", "--home", self.home], Net())
        self.assertEqual(rows(out)[("Codex CLI", "pgcodex")]["verdict"], "DEPRECATED")

    def test_missing_replacements_file_is_not_an_error(self):
        with mock.patch.object(Path, "read_text", side_effect=FileNotFoundError):
            self.assertEqual(mcp_lifecheck.load_repl(), ({}, None))

    def test_dedupe_one_lookup_per_package(self):
        net = Net(); run(["--json", "--home", self.home], net)
        npm = [u for u, _ in net.calls if "registry.npmjs.org" in u or "pypi.org" in u]
        self.assertEqual(len(npm), len(set(npm)))

    def test_no_secret_leaves_machine_or_is_printed(self):
        for extra in ([], ["--json"]):
            net = Net(); code, out, err = run(extra + ["--home", self.home], net, {"GITHUB_TOKEN": "SECRET-CANARY-GHTOKEN"})
            self.assertNotIn("SECRET-CANARY", out + err)
            for url, hdr in net.calls:
                self.assertNotIn("SECRET-CANARY", url)
                if "Authorization" in hdr:   # token only ever goes to GitHub
                    self.assertTrue(url.startswith("https://api.github.com/"))
                for k, v in hdr.items(): self.assertFalse("SECRET-CANARY" in v and "api.github.com" not in url)
        self.assertTrue(any("Authorization" in h for u, h in net.calls if "api.github.com" in u))
        self.assertFalse(any("Authorization" in h for u, h in net.calls if "npmjs" in u))

    def test_network_failure_uses_fallback_and_reports(self):
        code, out, err = run(["--json", "--home", self.home], Net(fail=True)); r = rows(out)
        self.assertEqual(r[("Claude Code", "github")]["verdict"], "ARCHIVED")
        self.assertIn("built-in list", r[("Claude Code", "github")]["reason"])
        self.assertEqual(r[("Cursor", "ok-tool")]["verdict"], "NOT CHECKED")
        self.assertTrue(json.loads(out)["errors"]); self.assertEqual(code, 1)

    def test_network_failure_alone_is_exit_2(self):
        cfg = Path(self.cwd) / "x.json"; cfg.write_text('{"mcpServers":{"a":{"command":"npx","args":["fresh-mcp"]}}}')
        code, out, err = run(["--json", "--config", str(cfg)], Net(fail=True))
        self.assertEqual(code, 2); self.assertIn("Could not check", run(["--config", str(cfg)], Net(fail=True))[1])

    def test_offline_makes_no_requests(self):
        net = Net(); code, out, _ = run(["--json", "--offline", "--home", self.home], net); r = rows(out)
        self.assertEqual(net.calls, []); self.assertEqual(code, 1)
        self.assertEqual(r[("Claude Code", "github")]["verdict"], "ARCHIVED")
        self.assertEqual(r[("Claude Code", "files")]["verdict"], "NOT CHECKED")

    def test_stale_and_clean_exit(self):
        reg = {"fresh-mcp": pkg("s", last=OLD), "@acme/new": pkg("n")}
        cfg = Path(self.cwd) / "x.json"
        cfg.write_text('{"mcpServers":{"a":{"command":"npx","args":["fresh-mcp"]},"b":{"command":"npx","args":["@acme/new"]}}}')
        code, out, _ = run(["--json", "--config", str(cfg)], Net(reg)); r = rows(out)
        self.assertEqual(r[("custom", "a")]["verdict"], "POSSIBLY UNMAINTAINED")
        self.assertEqual(r[("custom", "b")]["verdict"], "OK"); self.assertEqual(code, 0)
        code, out, _ = run(["--json", "--config", str(cfg), "--stale-months", "120"], Net(reg))
        self.assertEqual(rows(out)[("custom", "a")]["verdict"], "OK")

    def test_missing_quiet_and_bad_file_is_error(self):
        empty = tempfile.mkdtemp()
        try:
            code, out, err = run(["--home", empty], Net()); self.assertEqual((code, err), (0, "")); self.assertIn("No MCP servers", out)
        finally: shutil.rmtree(empty)
        bad = Path(self.cwd) / "bad.toml"; bad.write_text("= not toml SECRET-CANARY")
        code, out, err = run(["--config", str(bad)], Net())
        self.assertEqual(code, 2); self.assertNotIn("SECRET-CANARY", out + err)


if __name__ == "__main__":
    unittest.main()
