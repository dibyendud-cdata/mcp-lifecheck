#!/usr/bin/env python3
"""mcp-lifecheck: flag npx/uvx-launched MCP servers that are deprecated or whose GitHub repo is archived.

Reads MCP configs (Claude Code, Cursor, Codex CLI). Values of env/headers/args are never printed or sent anywhere;
only package names, versions and owner/repo coordinates go to the npm registry, PyPI and the GitHub API.
`mcp_lifecheck.py check PACKAGE_OR_COMMAND` checks one package before it is installed."""
import argparse, json, os, re, shlex, sys, tomllib, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

TIMEOUT = 10          # seconds, every request
STALE_MONTHS = 24     # "possibly unmaintained" threshold (override: --stale-months)
FLAGGED = ("DEPRECATED", "ARCHIVED", "POSSIBLY UNMAINTAINED")
NO_REPL = "No maintained replacement verified. Check the service owner's docs or the official MCP Registry."
REMINDER = ("Deprecated/archived means unsupported, not malicious. Non-data servers (filesystem, browser automation) "
            "still need an owner: pick a maintained one or maintain your own.")
# Offline fallback: the npm packages built from modelcontextprotocol/servers-archived (README list + src/*/package.json,
# commit 9be4674, 2025-05-28), each also showing an npm `deprecated` message. Verified 2026-11-17.
ARCHIVED_REF = {f"@modelcontextprotocol/server-{s}" for s in (
    "aws-kb-retrieval", "brave-search", "everart", "gdrive", "github", "gitlab",
    "google-maps", "postgres", "puppeteer", "redis", "slack")}
# Python servers from the same archive (README list + src/*/pyproject.toml, commit 9be4674). They are absent from the
# active modelcontextprotocol/servers repo (checked 2026-11-23). PyPI also marks both "archived" (PEP 792, read live in
# check()); this list is the fallback when PyPI cannot be reached.
# mcp-server-git is deliberately NOT listed: it is still published and lives in the active repo.
PY_ARCHIVED_REF = {"mcp-server-sqlite", "mcp-server-sentry"}
LABEL = {"claude": "Claude Code", "cursor": "Cursor", "codex": "Codex CLI", "custom": "custom"}

SECRET = re.compile(r"token|key|secret|passw|auth|bearer|credential|cookie|session", re.I)
TOKEN_VAL = re.compile(r"^(gh[pousr]_|github_pat_|glpat-|sk-|xox[abprs]-|AKIA|npm_)", re.I)
URL_RE = re.compile(r"(\w[\w+.-]*://)([^/\s?#]*@)?([^/\s?#]*)\S*")
NAME_RE = re.compile(r"(@[a-z0-9._~-]+/)?[a-z0-9._~-]+", re.I)
GH_RE = re.compile(r"github\.com[:/]+([^/\s]+)/([^/\s#]+?)(?:\.git)?(?:[/#].*)?$")
VALUE_FLAGS = {"--registry", "--cache", "--prefix", "-c", "--call", "--userconfig", "--node-options"}
UV_VALUE_FLAGS = {"--python", "-p", "--with", "--with-requirements", "--index", "--directory", "--env-file"}
PY_SPEC = re.compile(r"([A-Za-z0-9][\w.-]*)(?:\[[^\]]*\])?(?:(?:@|==)([\w.+!-]+)|[<>!~]=?.*)?")


def clean(s, n=120):  # strip control chars from untrusted text before printing
    return re.sub(r"[^\x20-\x7e]", "?", str(s))[:n]


def redact(args):
    """Return args safe to display: secret-looking values, tokens and URL credentials/paths removed."""
    out, hide = [], False
    for a in map(str, args):
        a = URL_RE.sub(lambda m: m[1] + m[3] + "/...", a)  # first: drop URL credentials, paths, queries
        k, eq, _ = a.partition("=")
        if hide: out.append("<redacted>"); hide = False
        elif eq and SECRET.search(k): out.append((k if re.fullmatch(r"[\w.-]+", k) else "<redacted>") + "=<redacted>")
        elif SECRET.search(a) and ": " in a: out.append(a.split(":")[0] + ": <redacted>")
        elif a.startswith("-") and not eq and SECRET.search(a): out.append(a); hide = True
        elif TOKEN_VAL.match(a) or (re.fullmatch(r"[A-Za-z0-9+_=.-]{24,}", a) and re.search(r"\d", a) and re.search(r"[A-Za-z]", a)):
            out.append("<redacted>")
        else: out.append(a)
    return out


def classify(entry):
    """-> (kind, package, version, display). kind: npm | pypi | remote | other. Never guesses."""
    if not isinstance(entry, dict): return "other", None, None, "unrecognised entry"
    if entry.get("url") or str(entry.get("type", "")).lower() in ("http", "sse", "streamable-http"):
        host = urllib.parse.urlsplit(str(entry.get("url", ""))).hostname
        return "remote", None, None, "remote: " + clean(host or "?", 60)  # host only: no userinfo/path/query
    cmd = re.sub(r"\.(cmd|exe|bat)$", "", os.path.basename(str(entry.get("command", ""))).lower())
    args = [str(a) for a in entry.get("args") or []]
    shown = clean(" ".join([cmd] + redact(args)), 60)
    low = [a.lower() for a in args]
    if cmd == "cmd" and "/c" in low[:4] and low.index("/c") + 1 < len(args):  # Windows: cmd [/d] [/s] /c npx ...
        i = low.index("/c"); cmd, args = re.sub(r"\.(cmd|exe|bat)$", "", args[i + 1].lower()), args[i + 2:]
    if cmd == "pnpm" and args[:1] == ["dlx"]: cmd, args = "pnpm-dlx", args[1:]
    if cmd == "uv" and args[:2] == ["tool", "run"]: cmd, args = "uvx", args[2:]
    if cmd not in ("npx", "bunx", "pnpm-dlx", "uvx"): return "other", None, None, shown
    py = cmd == "uvx"
    pkg_flags, value_flags = (("--from",), UV_VALUE_FLAGS) if py else (("-p", "--package"), VALUE_FLAGS)
    spec, i = None, 0
    while i < len(args):
        a = args[i]
        if a in pkg_flags and i + 1 < len(args): spec = args[i + 1]; break
        if any(a.startswith(f + "=") for f in pkg_flags if f.startswith("--")): spec = a.split("=", 1)[1]; break
        if a in value_flags: i += 2; continue
        if not a.startswith("-"): spec = a; break
        i += 1
    if not spec: return "other", None, None, shown
    if py:  # PyPI spec: name, name@1.2.3, name==1.2.3, name>=1 (no version) ; git/url/path specs are not checked
        m = PY_SPEC.fullmatch(spec)
        if not m: return "other", None, None, shown
        return "pypi", re.sub(r"[-_.]+", "-", m[1]).lower(), (None if m[2] == "latest" else m[2]), shown
    name, _, ver = spec.rpartition("@") if spec.rfind("@") > 0 else (spec, "", "")
    if not NAME_RE.fullmatch(name): return "other", None, None, shown  # URL, git spec, path...
    return "npm", name, ver or None, shown


def get(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": "mcp-lifecheck", "Accept": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.load(r)


def gh_check(urls, name, get, found, errs):
    """GitHub `archived` for the first github.com URL in urls. Only owner/repo is sent; GITHUB_TOKEN only goes to GitHub."""
    m = next(filter(None, (GH_RE.search(str(u or "")) for u in urls)), None)
    if not m: return
    hdr = {"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"]} if os.environ.get("GITHUB_TOKEN") else {}
    try:
        if get(f"https://api.github.com/repos/{urllib.parse.quote(m[1])}/{urllib.parse.quote(m[2])}", hdr).get("archived"):
            found.append(("ARCHIVED", f"GitHub repo {clean(m[1], 40)}/{clean(m[2], 60)} is archived"))
    except Exception as e:
        errs.append(f"{name}: GitHub check failed ({getattr(e, 'code', type(e).__name__)}); set GITHUB_TOKEN if rate-limited")


def stale_check(times, months, found):
    try:
        last = datetime.fromisoformat(max(t for t in times if isinstance(t, str)).replace("Z", "+00:00"))
        if datetime.now(timezone.utc) - last > timedelta(days=months * 30.44):
            found.append(("POSSIBLY UNMAINTAINED", f"last publish {last:%Y-%m-%d}, over {months} months ago"))
    except ValueError: pass


def summarize(found, errs, v):
    verdict = next((o for o in FLAGGED if any(f[0] == o for f in found)), "OK")
    reason = "; ".join(r for _, r in sorted(found, key=lambda f: FLAGGED.index(f[0]))) or "no deprecation, archive or staleness signal"
    if errs and verdict == "OK": reason += "; GitHub archive status not checked"
    return {"verdict": verdict, "reason": reason, "checked_version": v}, errs


def check(name, ver, stale_months, offline, get=get, pypi=False):
    """-> (result dict, list of error strings) for one npm package (or PyPI package if pypi=True)."""
    ref, label = (PY_ARCHIVED_REF, "PyPI") if pypi else (ARCHIVED_REF, "npm")
    listed = "in built-in list of archived reference servers (modelcontextprotocol/servers-archived)"
    def fallback(why, errs):
        if name in ref: return {"verdict": "ARCHIVED", "reason": f"{why}; {listed}"}, errs
        return {"verdict": "NOT CHECKED", "reason": why + "; not in built-in list"}, errs
    if offline: return fallback("offline", [])
    url = "https://pypi.org/pypi/" + urllib.parse.quote(name) + "/json" if pypi else "https://registry.npmjs.org/" + urllib.parse.quote(name, safe="@")
    try: doc = get(url)
    except Exception as e:
        why = f"{label} lookup failed ({getattr(e, 'code', type(e).__name__)})"
        return fallback(why, [f"{name}: {why}"])
    found, errs = [], []
    if pypi:
        try:  # PEP 792 project status lives in the Simple API, not in the /json document
            st = (get("https://pypi.org/simple/" + urllib.parse.quote(name) + "/", {"Accept": "application/vnd.pypi.simple.v1+json"}).get("project-status") or {}).get("status")
        except Exception: st = None
        if st == "archived": found.append(("ARCHIVED", "PyPI: project status is archived"))
        elif name in ref: found.append(("ARCHIVED", listed))
        info, rels = doc.get("info") or {}, doc.get("releases") or {}
        v = ver if ver in rels else info.get("version")
        files = rels.get(v) or doc.get("urls") or []
        if files and all(f.get("yanked") for f in files):
            found.append(("DEPRECATED", "PyPI: release yanked" + (": " + clean(files[0]["yanked_reason"], 80) if files[0].get("yanked_reason") else "")))
        if "Development Status :: 7 - Inactive" in (info.get("classifiers") or []):
            found.append(("POSSIBLY UNMAINTAINED", "PyPI classifier: Development Status 7 - Inactive"))
        gh_check(list((info.get("project_urls") or {}).values()) + [info.get("home_page")], name, get, found, errs)
        stale_check([f.get("upload_time_iso_8601") for fs in rels.values() for f in fs], stale_months, found)
    else:
        tags, vers = doc.get("dist-tags") or {}, doc.get("versions") or {}
        v = ver if ver in vers else tags.get(ver or "latest") or tags.get("latest")
        meta = vers.get(v) or {}
        if meta.get("deprecated"): found.append(("DEPRECATED", "npm: " + clean(meta["deprecated"], 200)))
        repo = meta.get("repository") or doc.get("repository")
        gh_check([repo.get("url") if isinstance(repo, dict) else repo], name, get, found, errs)
        stale_check([t for k, t in (doc.get("time") or {}).items() if k not in ("created", "modified")], stale_months, found)
    return summarize(found, errs, v)


def find_configs(home, cwd):
    out = [("claude", home / ".claude.json"), ("cursor", home / ".cursor/mcp.json"), ("codex", home / ".codex/config.toml")]
    dirs = [cwd]
    try: dirs += [Path(p) for p in json.loads((home / ".claude.json").read_text()).get("projects", {})]
    except Exception: pass
    for d in dirs: out += [("claude", d / ".mcp.json"), ("cursor", d / ".cursor/mcp.json"), ("codex", d / ".codex/config.toml")]
    return list(dict.fromkeys(out))


def load_servers(tool, path):
    """Read ONLY the mcpServers / mcp_servers tables; nothing else in the file is touched."""
    raw = path.read_bytes()
    data = tomllib.loads(raw.decode()) if path.suffix == ".toml" else json.loads(raw)
    if not isinstance(data, dict): return []
    found = [data.get("mcpServers") or data.get("mcp_servers")]
    if tool in ("claude", "custom"):
        found += [p.get("mcpServers") for p in (data.get("projects") or {}).values() if isinstance(p, dict)]
    return [(n, e) for s in found if isinstance(s, dict) for n, e in s.items()]


def load_repl():
    try: return json.loads(Path(__file__).with_name("replacements.json").read_text())["replacements"], None
    except FileNotFoundError: return {}, None  # optional: without it, flagged rows say no replacement is verified
    except Exception as e: return {}, f"replacements.json unreadable ({type(e).__name__})"


def advise(r, repl):
    """Set r["next"] (full text) and r["short"] from the verified replacement hints."""
    hint = repl.get(r["name"]) if r["verdict"] in FLAGGED else None
    r["next"] = "-" if r["verdict"] not in FLAGGED else (
        f"Replace with {hint['replacement']} ({hint['source']}). {hint['note']}" if hint else NO_REPL)
    r["short"] = "-" if r["verdict"] not in FLAGGED else (f"Replace with {hint['replacement']}" if hint else "No verified replacement")


def check_main(argv):
    """Pre-install check: prints one JSON object. Exit 1 if DEPRECATED/ARCHIVED, 2 if the check failed, else 0."""
    ap = argparse.ArgumentParser(prog="mcp_lifecheck.py check", description=check_main.__doc__)
    ap.add_argument("target", nargs=argparse.REMAINDER, help='package (@scope/pkg[@1.2.3]) or a launch command, e.g. npx -y @scope/pkg, "uvx pkg", "claude mcp add x -- npx -y pkg". Put options before it.')
    ap.add_argument("--pypi", action="store_true", help="treat a bare package name as a PyPI package (default: npm)")
    ap.add_argument("--offline", action="store_true", help="no network; use the built-in archived list only")
    ap.add_argument("--stale-months", type=int, default=STALE_MONTHS)
    a = ap.parse_args(argv)
    if not a.target: ap.error("give a package or a launch command to check")
    try: words = shlex.split(" ".join(a.target))
    except ValueError: print(json.dumps({"verdict": "NOT CHECKED", "reason": "could not parse the command", "errors": ["unbalanced quotes"]})); return 2
    if words[:1] == ["claude"] and "--" in words: words = words[words.index("--") + 1:]
    if len(words) == 1 and re.sub(r"\.(cmd|exe|bat)$", "", os.path.basename(words[0]).lower()) not in ("npx", "bunx", "pnpm", "uvx", "uv", "cmd"):
        words = ["uvx" if a.pypi else "npx"] + words  # a single word is a bare package name; any other command goes to classify as-is
    kind, pkg, ver, _ = classify({"command": words[0], "args": words[1:]})
    r, errs = {"package": pkg, "name": pkg, "ecosystem": {"npm": "npm", "pypi": "PyPI"}.get(kind), "version": ver}, []
    if kind in ("npm", "pypi"): res, errs = check(pkg, ver, a.stale_months, a.offline, get, kind == "pypi"); r.update(res)
    else: r.update(verdict="NOT CHECKED", reason="remote (vendor-hosted), not checked" if kind == "remote" else "not checked in v1")
    repl, err = load_repl()
    errs += [err] if err else []
    advise(r, repl)
    print(json.dumps({k: v for k, v in r.items() if k not in ("short", "name")} | {"errors": errs}, indent=2))
    return 1 if r["verdict"] in ("DEPRECATED", "ARCHIVED") else 2 if errs else 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["check"]: return check_main(argv[1:])
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0], epilog="Pre-install check: mcp_lifecheck.py check --help")
    ap.add_argument("--config", action="append", default=[], metavar="PATH", help="scan only this file (.toml or JSON); repeatable")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--verbose", action="store_true", help="full table: tool, reason, replacement source")
    ap.add_argument("--offline", action="store_true", help="no network; use the built-in archived list only")
    ap.add_argument("--stale-months", type=int, default=STALE_MONTHS, help="possibly-unmaintained threshold (default 24)")
    ap.add_argument("--home", default=str(Path.home()), help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    errors, rows, scanned, seen = [], [], [], set()
    repl, err = load_repl()
    if err: errors.append(err)
    for tool, path in [("custom", Path(p)) for p in a.config] or find_configs(Path(a.home), Path.cwd()):
        try: servers = load_servers(tool, path)
        except FileNotFoundError:
            if tool == "custom": errors.append(f"{path}: not found")
            continue
        except (OSError, ValueError) as e:
            errors.append(f"{path}: could not parse ({type(e).__name__})"); continue
        scanned.append(str(path))
        for name, entry in servers:
            kind, pkg, ver, shown = classify(entry)
            row = {"tool": LABEL[tool], "server": clean(name, 40), "kind": kind, "package": shown if kind not in ("npm", "pypi") else f"{pkg}@{ver or 'unpinned'}",
                   "name": pkg, "version": ver}
            key = (row["tool"], row["server"], row["package"])
            if key not in seen: seen.add(key); rows.append(row)
    memo = {}
    def fetch(url, headers=None):  # one request per URL, failures included (no repeated timeouts)
        if url not in memo:
            try: memo[url] = (get(url, headers), None)
            except Exception as e: memo[url] = (None, e)
        if memo[url][1]: raise memo[url][1]
        return memo[url][0]
    cache = {}
    for r in rows:
        if r["kind"] in ("npm", "pypi"):
            k = (r["name"], r["version"], r["kind"] == "pypi")  # dedupe: one lookup per package@version
            if k not in cache: cache[k] = check(*k[:2], a.stale_months, a.offline, fetch, k[2])
            res, errs = cache[k]
            r.update(res); errors += [e for e in errs if e not in errors]
        else:
            r.update(verdict="NOT CHECKED", reason="remote (vendor-hosted), not checked" if r["kind"] == "remote" else "not checked in v1")
        advise(r, repl)
    if a.json:
        print(json.dumps({"results": [{k: v for k, v in r.items() if k != "short"} for r in rows], "errors": errors, "files_scanned": scanned, "reminder": REMINDER}, indent=2))
    else:
        print("Files scanned: " + (", ".join(scanned) or "none"))
        if rows:
            cols = ["tool", "server", "package", "verdict", "reason", "next"] if a.verbose else ["server", "package", "verdict", "next"]
            cell = lambda r, c: clean(r["short"] if c == "next" and not a.verbose else r[c], 70 if c == "reason" else 200 if a.verbose else 60)
            w = {c: max(len(c), *(len(cell(r, c)) for r in rows)) for c in cols[:-1]}
            fmt = lambda f: "  ".join(f(c).ljust(w[c]) for c in cols[:-1]) + "  " + f(cols[-1])
            print(fmt(str.upper)); [print(fmt(lambda c, r=r: cell(r, c))) for r in rows]
            print("\n" + REMINDER)
            if not a.verbose and any(r["verdict"] in FLAGGED for r in rows):
                if any(r["short"] == "No verified replacement" for r in rows): print(NO_REPL)
                print("Replacement sources, reasons and notes: run with --verbose, or see replacements.json.")
        else: print("No MCP servers found.")
        for e in errors: print("Could not check: " + clean(e, 200))  # stdout, so a pasted or redirected run never loses it
    if any(r["verdict"] in ("DEPRECATED", "ARCHIVED") for r in rows): return 1
    return 2 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
