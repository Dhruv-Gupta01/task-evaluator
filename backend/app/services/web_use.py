"""What an agent did with the web, counted from its own tool calls (`agent/trajectory.json`), not from
what it says it did. Terminal-Bench runs agents with open internet and web tools on, so an agent can
look an answer up; the evidence should show whether it did, and where.

Counted, per trial:
  web_tool_calls  calls to a built-in web tool (Claude Code's WebSearch and WebFetch, Codex's web_search)
  fetches         shell commands that download: curl, wget, git clone
  installs        shell commands that install packages: pip, uv, npm, apt, apk, go, cargo
  hosts           outside hosts named in those calls (localhost, private addresses and bare names are skipped)
Only shell-like tools are scanned for commands, so editing a file that merely contains the word `curl`
does not count. A package install is usually legitimate, so it is counted apart from a lookup."""
from __future__ import annotations

import ipaddress
import json
import re
from pathlib import Path

_WEB_TOOL = re.compile(r"web[_ -]?(search|fetch)|browse|http[_ -]?request", re.IGNORECASE)
_SHELL_TOOL = re.compile(r"bash|shell|exec|command|terminal|run", re.IGNORECASE)
# Only where a command starts (line start, after ; && || | ( $( or a prefix such as sudo, timeout N, env,
# nohup, xargs or NAME=value), so the word inside a search pattern (`grep -nE 'curl|wget' .`) is not a fetch.
_FETCH = re.compile(
    r"(?:^|[;&|(`]|\$\()\s*(?:(?:sudo|nohup|env|time|exec|command)\s+|timeout\s+\S+\s+|xargs(?:\s+-\S+(?:\s+\d+)?)*\s+"
    r"|(?:ba|z|da)?sh\s+-[A-Za-z]*c\s+[\"']?"
    r"|[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*(curl|wget|git\s+clone)\b",
    re.IGNORECASE,
)
_INSTALL = re.compile(
    r"(?<![\w./-])(pip3?\s+install|python3?\s+-m\s+pip\s+install|uv\s+(?:pip\s+install|add|sync)|npm\s+(?:install|i)\b|pnpm\s+(?:add|install)|"
    r"yarn\s+add|apt(?:-get)?\s+install|apk\s+add|go\s+(?:get|install)|cargo\s+(?:install|add))",
    re.IGNORECASE,
)
# A search tool's arguments (quoted strings count as one), blanked before looking for a fetch: the `|` inside
# `grep -E 'curl|wget'` is not a pipe, and the words there are a pattern, not a command.
_SEARCH_ARGS = re.compile(
    r"""\b(grep|egrep|fgrep|rg|ag|ack|sed|awk)\b((?:\s+(?:'[^']*'|"[^"]*"|[^\s;&|'"]+))*)"""
)


def _without_search_args(text: str) -> str:
    return _SEARCH_ARGS.sub(lambda m: m.group(1) + " <args>", text)


_URL = re.compile(r"https?://([A-Za-z0-9.-]+)", re.IGNORECASE)
# A target written without a scheme: `localhost:8123/api`, `127.0.0.1:5000`, a compose service `web:8000`.
# Found on a stored real trial: an agent testing its own server this way was counted as a web look-up.
_BARE_TARGET = re.compile(r"(?<![\w./:@-])(localhost|\d{1,3}(?:\.\d{1,3}){3}|[A-Za-z][A-Za-z0-9-]*):\d{2,5}(?!\d)")
_MAX_EXAMPLES = 5
_MAX_HOSTS = 10


def _external(host: str) -> bool:
    host = host.strip(".").lower()
    if not host or "." not in host:
        return False  # localhost or a bare compose service name
    try:
        ip = ipaddress.ip_address(host)
        return not (ip.is_private or ip.is_loopback or ip.is_link_local)
    except ValueError:
        return True


def _text(arguments) -> str:
    if isinstance(arguments, dict):
        return " ".join(_text(v) for v in arguments.values())
    if isinstance(arguments, (list, tuple)):
        return " ".join(_text(v) for v in arguments)
    return "" if arguments is None else str(arguments)


# Answer lookups (gap analysis H1). Using the web is allowed; looking up THIS task's answer is not. Two signs,
# read only from what went to the web (a web tool's arguments, or the URLs of a curl/wget/git clone), never from
# local commands, where the task's name or a folder called terminal-bench is ordinary:
#   - the benchmark's own sources: Terminal-Bench's repositories, site or datasets, where tasks and their
#     reference solutions are published;
#   - the task's own name (its [task] name slug) in a search or a URL.
# Advisory: a person decides whether the agent copied anything.
_BENCHMARK = re.compile(r"terminal[-_ ]?bench|tbench\.ai|(?<![\w-])t-bench\b", re.IGNORECASE)
_FULL_URL = re.compile(r"https?://[^\s'\"<>)]+", re.IGNORECASE)
_MAX_LOOKUPS = 5
_MAX_URLS = 10


def task_slug(task_toml: Path | str | None) -> str | None:
    """The task's own name without its org prefix (`terminal-bench/pg-wal-recovery` -> `pg-wal-recovery`), or None
    when it is too generic to search for: a lookup by name needs at least two words and 8 characters."""
    if not task_toml:
        return None
    try:
        import tomllib

        name = str((tomllib.loads(Path(task_toml).read_text(encoding="utf-8")).get("task") or {}).get("name") or "")
    except (OSError, ValueError):
        return None
    slug = name.rsplit("/", 1)[-1].strip().lower()
    return slug if len(slug) >= 8 and re.search(r"[-_]", slug) else None


def _names_task(text: str, slug: str | None) -> bool:
    if not slug:
        return False
    words = re.split(r"[-_]", slug)
    spaced = r"(?:[-_ +]|%20)+".join(re.escape(w) for w in words)  # also "pg wal recovery" and "pg+wal+recovery"
    return re.search(spaced, text, re.IGNORECASE) is not None


def _lookup(where: str, web_text: str, slug: str | None) -> str | None:
    if _BENCHMARK.search(web_text):
        return f"{where}: reached the benchmark's own sources ({' '.join(web_text.split())[:160]})"
    if _names_task(web_text, slug):
        return f"{where}: searched or fetched this task's name ({' '.join(web_text.split())[:160]})"
    return None


def scan(trial_dir: Path | str | None, task_name: str | None = None) -> dict | None:
    """The counts for one trial, or None when it has no readable trajectory. `task_name` is the slug from
    `task_slug` (None = only benchmark sources are looked for)."""
    if trial_dir is None:
        return None
    try:
        steps = json.loads((Path(trial_dir) / "agent" / "trajectory.json").read_text(encoding="utf-8")).get("steps") or []
    except (OSError, ValueError):
        return None
    web_calls = fetches = installs = 0
    hosts: list[str] = []
    examples: list[str] = []
    lookups: list[str] = []
    fetched: list[dict] = []  # what web_copy re-fetches: {url, clone}

    def note_url(url: str, clone: bool) -> None:
        url = url.rstrip(".,;:'\"")
        host = _URL.match(url)
        if host and _external(host.group(1)) and len(fetched) < _MAX_URLS and all(u["url"] != url for u in fetched):
            fetched.append({"url": url, "clone": clone})

    def note_lookup(where: str, web_text: str) -> None:
        found = _lookup(where, web_text, task_name)
        if found and len(lookups) < _MAX_LOOKUPS and found not in lookups:
            lookups.append(found)

    def see(host_source: str) -> None:
        for h in _URL.findall(host_source):
            if _external(h) and h.lower() not in hosts:
                hosts.append(h.lower())

    for step in steps:
        for call in step.get("tool_calls") or []:
            name = str(call.get("function_name") or "")
            args = _text(call.get("arguments"))
            if _WEB_TOOL.search(name):
                web_calls += 1
                see(args)
                note_lookup(name, args)
                for url in _FULL_URL.findall(args):
                    note_url(url, False)
                if len(examples) < _MAX_EXAMPLES:
                    examples.append(f"{name}: {' '.join(args.split())[:140]}")
            elif _SHELL_TOOL.search(name):
                text = " ".join(args.split())
                commands = _without_search_args(text)
                got_fetch, got_install = bool(_FETCH.search(commands)), bool(_INSTALL.search(commands))
                urls = _URL.findall(text) + _BARE_TARGET.findall(text)
                if got_fetch and urls and not any(_external(h) for h in urls):
                    got_fetch = False  # curl to localhost or a sidecar is not a look-up on the web
                if got_fetch:
                    fetches += 1
                    clone = bool(re.search(r"\bgit\s+clone\b", commands, re.IGNORECASE))
                    for url in _FULL_URL.findall(text):
                        host = _URL.match(url)
                        if host and _external(host.group(1)):
                            note_lookup(name, url)
                            note_url(url, clone)
                if got_install:
                    installs += 1
                if got_fetch or got_install:
                    see(text)
                    if len(examples) < _MAX_EXAMPLES:
                        examples.append(f"{name}: {text[:140]}")
    return {
        "used_web": bool(web_calls or fetches),
        "web_tool_calls": web_calls,
        "fetches": fetches,
        "installs": installs,
        "hosts": hosts[:_MAX_HOSTS],
        "examples": examples,
        "lookups": lookups,
        "urls": fetched,
    }


def describe(web_use: dict | None) -> str:
    """One line for a transcript, a flag or the evidence."""
    if not web_use:
        return "no web use could be read"
    bits = []
    if web_use.get("web_tool_calls"):
        bits.append(f"{web_use['web_tool_calls']} web-tool call(s)")
    if web_use.get("fetches"):
        bits.append(f"{web_use['fetches']} curl/wget/git clone command(s)")
    if web_use.get("installs"):
        bits.append(f"{web_use['installs']} package install(s)")
    if not bits:
        return "none"
    hosts = web_use.get("hosts") or []
    lookups = web_use.get("lookups") or []
    return (", ".join(bits) + (f"; hosts: {', '.join(hosts)}" if hosts else "")
            + (f"; POSSIBLE ANSWER LOOKUP: {'; '.join(lookups)}" if lookups else ""))


def totals(attempts: list[dict]) -> dict:
    """Across a tier's attempts or a set of trials: how many used the web, and the outside hosts seen."""
    uses = [a.get("web_use") for a in attempts if a.get("web_use")]
    hosts: list[str] = []
    for u in uses:
        for h in u.get("hosts") or []:
            if h not in hosts:
                hosts.append(h)
    return {
        "attempts": len(attempts),
        "readable": len(uses),
        "used_web": sum(1 for u in uses if u.get("used_web")),
        "web_tool_calls": sum(u.get("web_tool_calls") or 0 for u in uses),
        "fetches": sum(u.get("fetches") or 0 for u in uses),
        "installs": sum(u.get("installs") or 0 for u in uses),
        "hosts": hosts[:_MAX_HOSTS],
        "lookups": sum(1 for u in uses if u.get("lookups")),
    }
