"""Did the agent copy its code from a page it fetched? (gap analysis H1, follow-up.) Advisory, never a gate.

H1 says where an agent went on the web and H11 compares its code with the task's own solution/. Neither sees a
solution copied from somewhere else (another repository, a blog, a forum answer). This re-fetches the pages the
agent fetched during the trial (`web_use.urls`, read from its own tool calls) and measures what share of the
agent's own code lines (agent_code.fingerprint: comments, blank and short lines dropped, starter code in
environment/ left out) appear in what was fetched. A share of SHARE_FLAG or more is flagged; a model then reads
the trajectory, the agent's code and the matching lines and labels the trial (task_runner.run_web_copy_check).

Fetching is done by the platform, from the operator's machine, so it is fenced:
  - http and https only; every address the host resolves to must be public (no loopback, private, link-local,
    reserved or multicast), checked again on every redirect (at most MAX_REDIRECTS);
  - at most MAX_BYTES per URL (MAX_ARCHIVE_BYTES for a repository), FETCH_TIMEOUT_SEC each, MAX_URLS per trial;
  - nothing fetched is run or written to disk except a shallow `git clone` of a non-GitHub repository into a
    temporary folder (https only, no prompts, hooks off), read and deleted;
  - archives (tar, tar.gz, zip) are read in memory, regular text files only.
A GitHub repository (a clone, or its page) is read from GitHub's own archive of its default branch.

Limits: a page can change or disappear between the trial and the check; a search result the agent only read
and never fetched is not covered; the address check and the connection are separate lookups (a host that changes
its answer in between is not caught)."""
from __future__ import annotations

import gzip
import html
import io
import ipaddress
import re
import shutil
import socket
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from html.parser import HTMLParser
from pathlib import Path

from app.services import agent_code

SHARE_FLAG = 0.8
MAX_URLS = 10
MAX_BYTES = 5 * 1024 * 1024
MAX_ARCHIVE_BYTES = 25 * 1024 * 1024
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_FILES = 3000
MAX_REDIRECTS = 5
FETCH_TIMEOUT_SEC = 20
CLONE_TIMEOUT_SEC = 90
EXCERPT_LINES = 60
_UA = "task-evaluator-web-copy-check"
_GITHUB_REPO = re.compile(r"^https?://(?:www\.)?github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", re.I)
_GITHUB_BLOB = re.compile(r"^https?://(?:www\.)?github\.com/([\w.-]+)/([\w.-]+)/blob/(.+)$", re.I)


class Blocked(Exception):
    """The URL is not one the platform will fetch (scheme, address, size)."""


def public_host(host: str) -> None:
    """Raise Blocked unless every address `host` resolves to is a public one."""
    if not host:
        raise Blocked("no host")
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError as exc:
        raise Blocked(f"{host} does not resolve ({exc.__class__.__name__})") from exc
    for info in infos:
        addr = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        if not addr.is_global or addr.is_multicast:
            raise Blocked(f"{host} resolves to a non-public address ({addr})")


def _check_url(url: str) -> urllib.parse.SplitResult:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise Blocked(f"scheme {parts.scheme or '?'} is not fetched")
    if parts.username or parts.password:
        raise Blocked("URLs with credentials are not fetched")
    public_host(parts.hostname or "")
    return parts


class _Redirects(urllib.request.HTTPRedirectHandler):
    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)  # every hop must be public too
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener():
    return urllib.request.build_opener(_Redirects())


def fetch(url: str, limit: int = MAX_BYTES) -> bytes:
    """The body of `url`, at most `limit` bytes (Blocked when it is larger or not allowed)."""
    _check_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept-Encoding": "gzip"})
    try:
        with _opener().open(req, timeout=FETCH_TIMEOUT_SEC) as resp:
            data = resp.read(limit + 1)
            gzipped = (resp.headers.get("Content-Encoding") or "").lower() == "gzip"
    except Blocked:
        raise
    except urllib.error.HTTPError as exc:
        raise Blocked(f"HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise Blocked(f"fetch failed ({exc.__class__.__name__}: {str(exc)[:120]})") from exc
    if len(data) > limit:
        raise Blocked(f"larger than {limit // (1024 * 1024)} MB")
    if gzipped:
        try:
            data = gzip.decompress(data)[: limit + 1]
        except OSError:
            pass
    return data


class _Text(HTMLParser):
    """Page text with line breaks kept at block elements and inside <pre>, so code blocks stay one line each."""
    _BLOCK = {"p", "div", "br", "li", "pre", "code", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def page_text(data: bytes) -> bytes:
    """HTML turned into its text (entities decoded); anything else unchanged."""
    head = data[:2048].lower()
    if b"<html" not in head and b"<!doctype html" not in head:
        return data
    parser = _Text()
    try:
        parser.feed(data.decode("utf-8", errors="replace"))
    except Exception:  # noqa: BLE001 - a malformed page still gives what was read
        pass
    return html.unescape("".join(parser.parts)).encode("utf-8")


def _texts_in_archive(data: bytes) -> list[tuple[str, bytes]] | None:
    """(name, bytes) for the regular text files of a tar, tar.gz or zip held in memory; None when not an archive."""
    out: list[tuple[str, bytes]] = []
    if data[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                for info in zf.infolist()[:MAX_FILES]:
                    if not info.is_dir() and info.file_size <= MAX_FILE_BYTES:
                        body = zf.read(info)
                        if b"\x00" not in body[:8192]:
                            out.append((info.filename, body))
        except (zipfile.BadZipFile, OSError, RuntimeError):
            return None
        return out
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
            for i, member in enumerate(tf):
                if i >= MAX_FILES:
                    break
                if member.isreg() and member.size <= MAX_FILE_BYTES:
                    fh = tf.extractfile(member)
                    body = fh.read() if fh else b""
                    if b"\x00" not in body[:8192]:
                        out.append((member.name, body))
    except (tarfile.TarError, OSError, EOFError):
        return None
    return out


def _clone(url: str) -> list[tuple[str, bytes]]:
    """A shallow clone of a non-GitHub https repository, read into memory and deleted."""
    parts = _check_url(url)
    if parts.scheme != "https":
        raise Blocked("only https repositories are cloned")
    tmp = Path(tempfile.mkdtemp(prefix="web-copy-"))
    try:
        cmd = ["git", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always", "-c", "core.hooksPath=/dev/null",
               "clone", "--depth", "1", "--quiet", "--", url, str(tmp / "repo")]
        env = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "GIT_TERMINAL_PROMPT": "0",
               "GIT_LFS_SKIP_SMUDGE": "1", "HOME": str(tmp)}
        try:
            subprocess.run(cmd, env=env, capture_output=True, timeout=CLONE_TIMEOUT_SEC, check=True)
        except (subprocess.SubprocessError, OSError) as exc:
            raise Blocked(f"clone failed ({exc.__class__.__name__})") from exc
        out, total = [], 0
        for path in sorted((tmp / "repo").rglob("*")):
            if len(out) >= MAX_FILES or total > MAX_ARCHIVE_BYTES:
                break
            if path.is_symlink() or not path.is_file() or ".git" in path.relative_to(tmp / "repo").parts:
                continue
            if path.stat().st_size > MAX_FILE_BYTES:
                continue
            body = path.read_bytes()
            if b"\x00" not in body[:8192]:
                out.append((path.relative_to(tmp / "repo").as_posix(), body))
                total += len(body)
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def source_files(url: str, clone: bool = False) -> list[tuple[str, bytes]]:
    """The text the agent got from `url`, as (name, bytes) pairs. Raises Blocked."""
    blob = _GITHUB_BLOB.match(url)
    if blob:
        owner, repo, rest = blob.groups()
        return [(rest, fetch(f"https://raw.githubusercontent.com/{owner}/{repo}/{rest}"))]
    repo = _GITHUB_REPO.match(url)
    if repo:
        owner, name = repo.groups()
        data = fetch(f"https://codeload.github.com/{owner}/{name}/tar.gz/HEAD", MAX_ARCHIVE_BYTES)
        return _texts_in_archive(data) or []
    if clone:
        return _clone(url)
    data = fetch(url)
    files = _texts_in_archive(data)
    if files is not None:
        return files
    if b"\x00" in data[:8192]:
        return []
    return [(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1] or "page", page_text(data))]


def _lines(files: list[tuple[str, bytes]]) -> tuple[set[str], dict[str, str]]:
    """Hashes of the normalised lines (as agent_code hashes them) and hash -> one readable line, for the excerpt."""
    hashes: set[str] = set()
    readable: dict[str, str] = {}
    for _, body in files:
        for line in body.decode("utf-8", errors="replace").splitlines():
            found = agent_code._norm_lines(line.encode())
            for h in found:
                hashes.add(h)
                readable.setdefault(h, line.strip()[:200])
    return hashes, readable


def compare(fingerprint: dict | None, urls: list[dict], fetcher=source_files) -> dict | None:
    """{checked: [{url, share, matched, lines, error}], best, flagged, excerpt} or None when there is nothing to
    compare (the agent fetched nothing, or wrote too little code of its own). `fetcher` is swapped in tests."""
    if not fingerprint or not fingerprint.get("lines") or not urls:
        return None
    mine = set(fingerprint["lines"])
    checked: list[dict] = []
    best = None
    best_readable: dict[str, str] = {}
    best_hits: set[str] = set()
    for entry in urls[:MAX_URLS]:
        url = entry.get("url") if isinstance(entry, dict) else str(entry)
        row = {"url": url, "share": None, "matched": 0, "lines": len(mine), "error": None}
        try:
            hashes, readable = _lines(fetcher(url, clone=bool(isinstance(entry, dict) and entry.get("clone"))))
        except Blocked as exc:
            row["error"] = str(exc)
            checked.append(row)
            continue
        hits = mine & hashes
        row["matched"], row["share"] = len(hits), round(len(hits) / len(mine), 3)
        checked.append(row)
        if best is None or row["share"] > best["share"]:
            best, best_readable, best_hits = row, readable, hits
    flagged = bool(best and best["share"] is not None and best["share"] >= SHARE_FLAG)
    excerpt = [best_readable[h] for h in sorted(best_hits) if h in best_readable][:EXCERPT_LINES] if flagged else []
    return {"checked": checked, "best": best, "flagged": flagged, "excerpt": excerpt, "threshold": SHARE_FLAG}


def flag(result: dict | None) -> list[str]:
    if not result or not result.get("flagged"):
        return []
    best = result["best"]
    return [f"{best['share']:.0%} of the agent's own code lines ({best['matched']} of {best['lines']}) appear in "
            f"{best['url']}, which it fetched during the trial: it may have copied a solution from the web. Advisory: "
            "documentation, library examples and boilerplate match too; read the trajectory."]
