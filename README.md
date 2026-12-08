# mcp-lifecheck

A small, single-file scanner that reads the MCP server configs of **Claude Code, Cursor and Codex CLI**, finds each
configured server, and flags the ones whose **npm package is deprecated** or whose **GitHub repo is archived**. Servers
launched with `uvx` are checked against PyPI.
For each flag it says what to do next.

Python 3.11+, standard library only. No install step.

## Why

Servers launched with `npx` appear in no dependency manifest, so software-composition scanners miss them, and
abandoned MCP servers have no CVEs to match. The only place they show up is the agent's MCP config. A deprecated
npm package still installs through `npx` with no error.

Glow Labs, a security vendor, published research ("MCPhantom", covered by Help Net Security, Nov 2026) reporting that
coding agents can set up deprecated MCP servers by choosing package names from stale training data. That is a
vendor-published finding and has not been independently reproduced here. Separately, many of the original
`@modelcontextprotocol/server-*` reference servers are archived by their maintainers and will not be patched.

## Get it

Clone this repository, or download just `mcp_lifecheck.py`. `replacements.json` is optional: put it next to the script
to get verified replacement suggestions, and without it flagged servers say no replacement is verified. You need
Python 3.11 or newer and nothing else.

## Run

```bash
python3 mcp_lifecheck.py                    # scan default config locations
python3 mcp_lifecheck.py --verbose          # full table: tool, reason, replacement source
python3 mcp_lifecheck.py --json             # machine-readable
python3 mcp_lifecheck.py --offline          # no network; built-in archived list only
python3 mcp_lifecheck.py --config PATH      # scan only this file (.toml or JSON); repeatable
python3 mcp_lifecheck.py --stale-months 36  # staleness threshold (default 24)
GITHUB_TOKEN=... python3 mcp_lifecheck.py   # optional: avoids unauthenticated GitHub rate limits
python3 -m unittest discover -s tests       # tests (offline, network mocked)
```

On Windows use `py -3 mcp_lifecheck.py`.

The default output is one short line per server (server, package, verdict, next step). `--verbose` adds the tool,
the full reason and the replacement's source URL. Problems such as a file that could not be parsed or a lookup that
failed are printed in the normal output as `Could not check: ...` and are also in the JSON `errors` list.

Exit codes: `0` clean, `1` anything DEPRECATED or ARCHIVED, `2` scan errors (unparsable file, failed lookup) with no
such finding. Findings take precedence over errors.

## Check one package before installing it

A config scan cannot catch a server that is not in the config yet. `check` looks up one package, or one launch
command, and prints a single JSON object:

```bash
python3 mcp_lifecheck.py check @modelcontextprotocol/server-postgres      # a bare npm package
python3 mcp_lifecheck.py check --pypi mcp-server-sqlite                   # a bare PyPI package
python3 mcp_lifecheck.py check npx -y @scope/pkg@1.2.3                    # a launch command (npx, bunx, pnpm dlx, uvx)
python3 mcp_lifecheck.py check "claude mcp add pg -- npx -y @scope/pkg"   # the text after -- is used
```

Put options (`--pypi`, `--offline`, `--stale-months`) before the package. A single word is treated as a package name
(npm unless `--pypi`); anything else is read as a launch command, so a Docker or remote command is reported as
`NOT CHECKED` and never turned into a package lookup.

```json
{
  "package": "@modelcontextprotocol/server-postgres",
  "ecosystem": "npm",
  "version": null,
  "verdict": "DEPRECATED",
  "reason": "npm: Archived and unmaintained; no security guarantees. See ...",
  "checked_version": "0.6.2",
  "next": "No maintained replacement verified. Check the service owner's docs or the official MCP Registry.",
  "errors": []
}
```

Exit codes: `1` if the verdict is DEPRECATED or ARCHIVED, `2` if the check itself failed (for example no network, or the
package was not found), otherwise `0` (OK, POSSIBLY UNMAINTAINED or NOT CHECKED). A caller that gates installs should
decide what to do on `2`: allowing the install with a visible warning avoids blocking work on a flaky network, but it
means an unchecked package can get through. The privacy rules below apply: only the package name goes over the network.

## Stop an agent from adding a deprecated server (Claude Code hook)

`lifecheck_hook.py` is a Claude Code `PreToolUse` hook. Before the agent runs `claude mcp add ...` (or writes a
`.mcp.json`), it pulls out the package, checks it and **blocks the install** if it is DEPRECATED or ARCHIVED. The
agent receives the reason and the replacement, if one is verified, and is told to ask you how to proceed.

Add this to `.claude/settings.json` (this project, can be committed) or `~/.claude/settings.json` (all your projects).
Use the absolute path to your copy, with forward slashes, even on Windows:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash|Write",
        "hooks": [{ "type": "command", "command": "python3 /absolute/path/to/lifecheck_hook.py" }]
      }
    ]
  }
}
```

On Windows use `"command": "py -3 C:/absolute/path/to/lifecheck_hook.py"`. Keep `lifecheck_hook.py` next to
`mcp_lifecheck.py`. A hook runs with your user permissions, so point it only at a copy you trust.

What it does:

- Reads the command text itself: `claude mcp add NAME -- npx -y pkg`, `claude mcp add NAME npx pkg`,
  `claude mcp add-json NAME '{...}'`, and the same inside `&&` / `;` chains, plus a `Write` of a `.mcp.json` file.
  Remote servers, Docker and unrelated commands are left alone.
- **Blocks** on DEPRECATED or ARCHIVED. By default Claude Code blocks a tool call when a hook exits with **code 2**; exit
  code 1 does not block, so the hook never passes this tool's own exit codes through.
- **Asks you** when a package could not be fully checked (for example no network). If the check itself crashes, it asks
  instead of failing silently.
- Sends only package names and `owner/repo` over the network, like the rest of the tool.

What it does not cover: an `Edit` of an existing `.mcp.json`, a hand-edited config, or an agent that installs a
server some other way. The config scan (`python3 mcp_lifecheck.py`) catches those after the fact.

**Status:** tested with simulated hook input, as a separate process, and once in a live Claude Code session (version
2.1.144, Windows, one run). In that run the hook blocked `claude mcp add` for a deprecated package, and then blocked a
`Write` of `.mcp.json` when the user told the agent to install it anyway. The agent reported the reason, did not add
the server, and did not try to work around the hook. Not yet tested live: the "could not check" prompt (`ask`), a clean
package passing through, other agents or versions, and install routes the hook does not see, such as a shell redirect
into `.mcp.json`. The hook gates the agent's tool calls, not a command you run yourself.

To make the agent check on its own, paste this into your `AGENTS.md` or `CLAUDE.md`:

```markdown
Before adding or changing any MCP server (`claude mcp add`, editing `.mcp.json`, or launching one with npx or uvx), run
`python3 /absolute/path/to/mcp_lifecheck.py check <package or launch command>` and read the verdict. If it is DEPRECATED
or ARCHIVED, do not add the server: tell me why and suggest the replacement it names. If it is NOT CHECKED or the check
fails, tell me before continuing.
```

## Where it looks

| Tool | Files | Key |
|---|---|---|
| Claude Code | `~/.claude.json` (user and per-project scopes), `.mcp.json` in the current directory and in each project listed in `~/.claude.json` | `mcpServers` |
| Cursor | `~/.cursor/mcp.json`, `.cursor/mcp.json` (same project directories) | `mcpServers` |
| Codex CLI | `~/.codex/config.toml`, `.codex/config.toml` in the current directory and in each project listed in `~/.claude.json` | `mcp_servers` |

The Claude Code locations were checked against its current documentation. The Cursor and Codex locations were observed
when agents wrote them (Cursor: a project `.cursor/mcp.json`; Codex: `config.toml` in its home folder and in a project
`.codex` folder) but have **not** been checked against current documentation. If your Codex home is not `~/.codex`, pass
the file with `--config`. Missing files are skipped silently.

## What it checks

Launchers `npx`, `bunx` and `pnpm dlx` (npm) and `uvx` / `uv tool run` (PyPI) are parsed: scoped names, `-y`,
`--package`, `--from`, `pkg@version`, `pkg==version`, and the Windows `cmd /c npx` form.

1. **npm `deprecated`** on the pinned version, or on `latest` if unpinned. The message is shown.
2. **GitHub `archived`** for the repository URL in the npm registry, when it is on GitHub. Some packages, including
   several archived reference servers, list no repository URL, so this check does not apply to them.
3. **Staleness:** last publish date from the registry `time` field. Older than 24 months is flagged POSSIBLY
   UNMAINTAINED. 24 months is a judgement call: finished, stable packages exist, so a shorter window would be noisy.
4. **Built-in list of archived reference servers.** This is the offline / network-failure fallback for npm packages,
   which also carry an npm deprecation message. It is built from the
   `modelcontextprotocol/servers-archived` repository (its README list and `src/*/package.json`, commit `9be4674`,
   2025-05-28) and lists 11 npm packages, each also carrying an npm deprecation message when checked on 2026-11-17.
   Refresh it by re-reading that repository, not from memory.

### Python servers (`uvx`)

PyPI has no deprecation notice, so the signals are weaker than for npm:

- **Archived project status** (PEP 792, read from PyPI's Simple API) is reported as ARCHIVED.
- **Yanked release** is reported as DEPRECATED, with the maintainer's reason if given.
- **`Development Status :: 7 - Inactive` classifier** is reported as POSSIBLY UNMAINTAINED.
- **GitHub `archived`** for a GitHub URL in the package's project links, when there is one.
- **Staleness:** the last upload across all releases, with the same threshold as npm.
- **Built-in list.** `mcp-server-sqlite` and `mcp-server-sentry` are marked archived on PyPI (checked 2026-12-07). If
  PyPI cannot be reached they are still flagged ARCHIVED from the same `servers-archived` list (README list and `src/*/pyproject.toml`, commit `9be4674`).
  Both are absent from the active `modelcontextprotocol/servers` repository (checked 2026-11-23). `mcp-server-git`
  is deliberately **not** on the list: it is still published and lives in the active repository.

Verdicts: `DEPRECATED`, `ARCHIVED`, `POSSIBLY UNMAINTAINED`, `OK`, `NOT CHECKED`. **Deprecated or archived means
unsupported, not malicious.** `OK` means no signal was found in the data that could be fetched. It is not a security
review.

**Not checked in this version** (reported as `NOT CHECKED`, never guessed): remote URL servers ("remote (vendor-hosted),
not checked"); Docker and any other launcher ("not checked in v1"); npm or PyPI specs that are URLs, git or local paths.

## Privacy

- Each config file is parsed in memory, but only the `mcpServers` / `mcp_servers` tables are used. Nothing else in the
  file is stored, printed or sent.
- `env` and `headers` values are never read into output. Displayed command lines are redacted (secret-named flags and
  `KEY=value` pairs, token-shaped and long high-entropy strings, URL credentials, paths and queries). Remote servers
  show the host only.
- Network: only the npm registry and PyPI (package name) and the GitHub API (`owner/repo`). `GITHUB_TOKEN` is sent only to
  `api.github.com`. Every request has a 10 s timeout and each URL is requested once per run.
- Registry text is stripped of control characters before printing.
- The tests plant fake secrets in fixture configs for all three tools and assert that none appears in the output or in
  any request.

## What to do about a flag

`replacements.json` maps an old package to a **verified** replacement published or documented by the service owner.
With no entry, the tool prints: "No maintained replacement verified. Check the service owner's docs or the official
MCP Registry." Non-data servers (filesystem, browser automation) still need an owner.

### Updating `replacements.json`

Add `"old-package": {"replacement", "note", "source", "verified"}` under `replacements`. Only add a mapping after
confirming the successor is published or documented by the service owner (registry maintainers, repository owner, its
README). Set `verified` to the date you checked. Never add a guessed successor.

## Archived reference servers and what replaces them

The MCP project's original reference servers were moved to
[`modelcontextprotocol/servers-archived`](https://github.com/modelcontextprotocol/servers-archived), which lists 14.
Git continues in the active servers repository (see the last row), so thirteen are unmaintained. For each, the owner's own maintained server comes first,
then other options.

How to read it:

- **"None verified" means we have not confirmed one, not that none exists.** Check the service owner's docs or the
  official MCP Registry.
- **Listing is not equivalence.** A replacement may expose different tools. Review any replacement as a new dependency.
- **Hosted servers** mean trusting a vendor instead of a package you can inspect, and this tool cannot check them.
- Whatever you pick for a database, connect with a **read-only role**.
- Non-data servers (browser automation, for example) still need an owner.

| Archived server | Package | Why it is flagged | Owner's maintained server (verified) | Other options |
|---|---|---|---|---|
| PostgreSQL | npm `@modelcontextprotocol/server-postgres` | npm deprecated; last published 2024-12 | none verified | Check the MCP Registry. Hosted: CData Connect AI lists PostgreSQL ([docs](https://docs.cloud.cdata.com/en/Data-Sources/PostgreSQL)) |
| SQLite | PyPI `mcp-server-sqlite` | Absent from the active repository; marked archived on PyPI; last upload 2025-04 | none verified | Check the MCP Registry |
| Redis | npm `@modelcontextprotocol/server-redis` | npm deprecated; 2025-04 | [`redis/mcp-redis`](https://github.com/redis/mcp-redis) (PyPI `redis-mcp-server`, run with `uvx`) | Hosted: CData Connect AI lists Redis ([docs](https://docs.cloud.cdata.com/en/Data-Sources/Redis)) |
| GitHub | npm `@modelcontextprotocol/server-github` | npm deprecated; 2025-04 | [`github/github-mcp-server`](https://github.com/github/github-mcp-server) (hosted by GitHub, or run locally) | Hosted: CData Connect AI lists GitHub ([docs](https://docs.cloud.cdata.com/en/Data-Sources/GitHub)) |
| GitLab | npm `@modelcontextprotocol/server-gitlab` | npm deprecated; 2025-04 | none verified | Hosted: CData Connect AI lists GitLab ([docs](https://docs.cloud.cdata.com/en/Data-Sources/APIP-GitLab)) |
| Slack | npm `@modelcontextprotocol/server-slack` | npm deprecated; 2025-04 | none verified; check Slack's developer docs, as its GitHub organization describes a hosted Slack MCP server | Hosted: CData Connect AI lists Slack ([docs](https://docs.cloud.cdata.com/en/Data-Sources/Slack)) |
| Google Drive | npm `@modelcontextprotocol/server-gdrive` | npm deprecated; 2025-01 | none verified | Hosted: CData Connect AI lists Google Drive ([docs](https://docs.cloud.cdata.com/en/Data-Sources/GoogleDrive)) |
| Sentry | PyPI `mcp-server-sentry` | Absent from the active repository; marked archived on PyPI; last upload 2025-01 | [Sentry's own MCP server](https://github.com/getsentry/toolkit) (hosted; also `@sentry/mcp-server` on npm) | |
| AWS KB Retrieval | npm `@modelcontextprotocol/server-aws-kb-retrieval` | npm deprecated; 2025-01 | [`awslabs.bedrock-kb-retrieval-mcp-server`](https://github.com/awslabs/mcp/tree/main/src/bedrock-kb-retrieval-mcp-server) (AWS Labs, run with `uvx`) | Check its scope against your use |
| Brave Search | npm `@modelcontextprotocol/server-brave-search` | npm deprecated; 2024-12 | [`@brave/brave-search-mcp-server`](https://github.com/brave/brave-search-mcp-server) | |
| Google Maps | npm `@modelcontextprotocol/server-google-maps` | npm deprecated; 2024-12 | none verified | Check Google's docs |
| EverArt | npm `@modelcontextprotocol/server-everart` | npm deprecated; 2024-12 | none verified | Check EverArt's docs |
| Puppeteer | npm `@modelcontextprotocol/server-puppeteer` | npm deprecated; 2025-05 | none verified | Browser automation: needs its own owner |
| **Git** | PyPI `mcp-server-git` | **Not flagged:** still published (2026-11-18) and in the active repository | n/a | n/a |

How this was built: the package list from the archive repository's README and `src/*/package.json` / `pyproject.toml`
(commit `9be4674`); npm deprecation messages read from the registry on 2026-11-17; PyPI and active-repository checks on
2026-11-23; owner servers confirmed from the owner's own repository or registry entry. The Connect AI links come from
its documentation's Data Sources index (checked 2026-11-23, index only; individual connector pages were not read).
Sources not listed there are simply left out.

To correct or add a replacement, see "Updating `replacements.json`" above.

## Limits

Heuristic parsing of launch commands; an unusual `npx` or `uvx` invocation may be reported as "not checked". For
`uvx`, only a short list of flags that take a value is recognised, so an unlisted one placed before the package name
can be misread; a misread name that is not a real package ends as `NOT CHECKED` with an error. Registry and GitHub
data are taken as returned. GitHub-hosted repositories only. No vulnerability scanning.

## License

MIT, see `LICENSE`.
