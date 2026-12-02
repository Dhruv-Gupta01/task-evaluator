"""Gap analysis H1 follow-up (services/web_copy.py): re-fetch what an agent fetched and measure how much of its own
code is there; a flagged trial gets one judge call. No network here: DNS and the fetcher are faked."""
import asyncio
import io
import json
import socket
import tarfile
import zipfile
from types import SimpleNamespace

import pytest

from app.models import Run
from app.services import agent_code, result_rules, task_runner, web_copy, web_use
from tests.test_grader_isolation_api import env  # noqa: F401  (fixture)


# ---- what may be fetched -------------------------------------------------------------------------------------
def fake_dns(monkeypatch, table):
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port: [(0, 0, 0, "", (ip, 0)) for ip in table[host]])


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.5", "192.168.1.2", "169.254.169.254", "::1", "0.0.0.0", "224.0.0.1"])
def test_non_public_addresses_are_never_fetched(monkeypatch, ip):
    fake_dns(monkeypatch, {"h.example": [ip]})
    with pytest.raises(web_copy.Blocked):
        web_copy.public_host("h.example")


def test_one_private_address_among_public_ones_blocks_the_host(monkeypatch):
    fake_dns(monkeypatch, {"h.example": ["93.184.216.34", "10.1.2.3"]})
    with pytest.raises(web_copy.Blocked):
        web_copy.public_host("h.example")


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://h.example/x", "https://user:pw@h.example/x", "gopher://x"])
def test_only_plain_http_and_https_urls(monkeypatch, url):
    fake_dns(monkeypatch, {"h.example": ["93.184.216.34"], "x": ["93.184.216.34"]})
    with pytest.raises(web_copy.Blocked):
        web_copy.fetch(url)


def test_a_redirect_to_a_private_address_is_refused(monkeypatch):
    fake_dns(monkeypatch, {"metadata.internal": ["169.254.169.254"]})
    with pytest.raises(web_copy.Blocked):
        web_copy._Redirects().redirect_request(None, None, 302, "Found", {}, "http://metadata.internal/latest")


def test_a_non_github_clone_must_be_https(monkeypatch):
    fake_dns(monkeypatch, {"git.example": ["93.184.216.34"]})
    with pytest.raises(web_copy.Blocked):
        web_copy._clone("http://git.example/repo.git")


# ---- what was fetched, as text ---------------------------------------------------------------------------------
def test_html_pages_keep_code_lines_and_drop_scripts():
    page = (b"<!doctype html><html><head><script>var secret = 1;</script></head><body><p>Intro</p>"
            b"<pre><code>def solve(x):\n    return x &amp;&amp; 1\n</code></pre></body></html>")
    text = web_copy.page_text(page).decode()
    assert "def solve(x):" in text and "return x && 1" in text and "secret" not in text
    assert web_copy.page_text(b"plain = 1\n") == b"plain = 1\n"


def test_archives_are_read_in_memory_text_files_only():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, body in (("r/a.py", b"x = 1\n"), ("r/bin.so", b"\x00\x01binary")):
            info = tarfile.TarInfo(name)
            info.size = len(body)
            tf.addfile(info, io.BytesIO(body))
    assert web_copy._texts_in_archive(buf.getvalue()) == [("r/a.py", b"x = 1\n")]
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as zf:
        zf.writestr("a.py", "y = 2\n")
    assert web_copy._texts_in_archive(zbuf.getvalue()) == [("a.py", b"y = 2\n")]
    assert web_copy._texts_in_archive(b"just text") is None


def test_github_repositories_and_files_are_read_from_githubs_own_archive(monkeypatch):
    asked = []

    def fake_fetch(url, limit=web_copy.MAX_BYTES):
        asked.append(url)
        if "codeload" in url:
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tf:
                info = tarfile.TarInfo("repo-main/s.py")
                info.size = 6
                tf.addfile(info, io.BytesIO(b"z = 3\n"))
            return buf.getvalue()
        return b"q = 4\n"

    monkeypatch.setattr(web_copy, "fetch", fake_fetch)
    assert web_copy.source_files("https://github.com/acme/tool.git", clone=True) == [("repo-main/s.py", b"z = 3\n")]
    assert web_copy.source_files("https://github.com/acme/tool/blob/main/src/a.py") == [("main/src/a.py", b"q = 4\n")]
    assert asked == ["https://codeload.github.com/acme/tool/tar.gz/HEAD",
                     "https://raw.githubusercontent.com/acme/tool/main/src/a.py"]


# ---- the comparison --------------------------------------------------------------------------------------------
def code(seed: str, n: int = 40) -> str:
    return "\n".join(f"value_{i} = compute_{seed}_{i}(input_{i})" for i in range(n)) + "\n"


def trial(tmp_path, text, name="t"):
    root = tmp_path / name
    (root / "artifacts" / "app").mkdir(parents=True)
    (root / "artifacts" / "app" / "solve.py").write_text(text)
    return root


def test_most_of_the_agents_code_in_a_fetched_page_is_flagged(tmp_path):
    fp = agent_code.fingerprint(trial(tmp_path, code("found")))
    page = ("<html><body><pre>" + code("found", 36) + "</pre><p>other text</p></body></html>").encode()
    pages = {"https://blog.example/post": [("post", web_copy.page_text(page))],
             "https://docs.example/api": [("api", code("unrelated").encode())]}

    def fetcher(url, clone=False):
        if url not in pages:
            raise web_copy.Blocked("HTTP 404")
        return pages[url]

    urls = [{"url": "https://docs.example/api", "clone": False}, {"url": "https://blog.example/post", "clone": False},
            {"url": "https://gone.example/x", "clone": False}]
    result = web_copy.compare(fp, urls, fetcher=fetcher)
    assert result["flagged"] and result["best"]["url"] == "https://blog.example/post"
    assert result["best"]["share"] == pytest.approx(0.9) and result["best"]["matched"] == 36
    assert [c["error"] for c in result["checked"]] == [None, None, "HTTP 404"]
    assert any("compute_found_" in line for line in result["excerpt"])
    assert "90% of the agent's own code lines (36 of 40)" in web_copy.flag(result)[0]


def test_a_partial_match_is_recorded_but_not_flagged(tmp_path):
    fp = agent_code.fingerprint(trial(tmp_path, code("mine")))
    result = web_copy.compare(fp, [{"url": "https://x.example", "clone": False}],
                              fetcher=lambda url, clone=False: [("p", code("mine", 20).encode())])
    assert result["best"]["share"] == pytest.approx(0.5) and not result["flagged"] and result["excerpt"] == []
    assert web_copy.flag(result) == []


def test_nothing_to_compare_without_urls_or_own_code(tmp_path):
    fp = agent_code.fingerprint(trial(tmp_path, code("mine")))
    assert web_copy.compare(fp, [], fetcher=lambda *a, **k: []) is None
    assert web_copy.compare(None, [{"url": "https://x.example"}], fetcher=lambda *a, **k: []) is None


def test_web_use_keeps_the_fetched_urls_and_whether_they_were_cloned(tmp_path):
    agent = tmp_path / "agent"
    agent.mkdir()
    calls = [{"function_name": "bash", "arguments": {"command": "git clone https://github.com/acme/tool.git /tmp/t"}},
             {"function_name": "bash", "arguments": {"command": "curl -sL 'https://blog.example/post'; echo"}},
             {"function_name": "bash", "arguments": {"command": "curl http://localhost:8000/health"}}]
    (agent / "trajectory.json").write_text(json.dumps({"steps": [{"tool_calls": calls}]}))
    assert web_use.scan(tmp_path)["urls"] == [{"url": "https://github.com/acme/tool.git", "clone": True},
                                              {"url": "https://blog.example/post", "clone": False}]


# ---- the stage, the judge and the review line -----------------------------------------------------------------
def store_trial(Session, tmp_path, index, text, reward=1, urls=None):
    tdir = trial(tmp_path, text, f"trial{index}")
    report = {"flags": [], "code_fingerprint": agent_code.fingerprint(tdir), "trial_dir": str(tdir),
              "web_use": {"urls": urls if urls is not None else [{"url": "https://blog.example/post", "clone": False}]}}
    with Session() as db:
        db.add(Run(submission_id="s1", kind="agent", run_index=index, status="passed" if reward else "failed",
                   reward=reward, verifier_json=json.dumps(report)))
        db.commit()


def fake_judge(monkeypatch, answer):
    calls = []

    class Client:
        async def complete(self, messages, tools):
            calls.append(messages[0].content)
            return SimpleNamespace(text=answer)

    monkeypatch.setattr(task_runner.llm_factory, "get_llm_client", lambda *a, **k: Client())
    monkeypatch.setattr(task_runner.budget, "judge_exceeded_message", lambda db: None)
    return calls


def run_check(Session, task):
    fetcher = lambda url, clone=False: [("post", code("found").encode())]  # noqa: E731
    with Session() as db:
        return asyncio.run(task_runner._web_copy_check(db, "s1", task, fetcher=fetcher))


def reports(Session):
    with Session() as db:
        return [json.loads(r.verifier_json) for r in db.query(Run).filter_by(kind="agent").order_by(Run.run_index)]


def test_a_flagged_trial_is_judged_and_the_review_says_so(env, tmp_path, monkeypatch):  # noqa: F811
    _, task, Session = env
    store_trial(Session, tmp_path, 0, code("found"))
    store_trial(Session, tmp_path, 1, code("other"))
    store_trial(Session, tmp_path, 2, code("found"), urls=[])  # fetched nothing: not checked
    calls = fake_judge(monkeypatch, '{"label": "copied_solution", "reason": "the post solves this exact task"}')
    assert run_check(Session, task) == {"trials_checked": 2, "flagged": 1, "judged": 1}
    first, second, third = reports(Session)
    assert first["web_copy"]["judgement"]["label"] == "copied_solution" and len(calls) == 1
    assert "compute_found_" in calls[0] and "TRANSCRIPT" in calls[0]
    assert not second["web_copy"]["flagged"] and "judgement" not in second["web_copy"] and "web_copy" not in third
    assert sum("which it fetched during the trial" in f for f in first["flags"]) == 1
    run_check(Session, task)  # a re-run replaces the flag rather than adding a second one
    assert sum("which it fetched during the trial" in f for f in reports(Session)[0]["flags"]) == 1
    with Session() as db:
        runs = db.query(Run).filter_by(kind="agent").all()
        lines = result_rules.rule_web_copy(runs)
        assert lines == [l for l in lines if l.startswith("H1: trial #1 (passed): 100% of its own code lines are in "
                                                          "https://blog.example/post")]
        assert "copied a solution" in lines[0] and "the post solves this exact task" in lines[0]
        assert any(l.startswith("H1: trial #1") for l in result_rules.evaluate(runs, [], (2, 3)))


def test_an_unreadable_answer_or_a_spent_budget_leaves_the_trial_unclear(env, tmp_path, monkeypatch):  # noqa: F811
    _, task, Session = env
    store_trial(Session, tmp_path, 0, code("found"))
    fake_judge(monkeypatch, "I think it copied it")
    run_check(Session, task)
    judged = reports(Session)[0]["web_copy"]["judgement"]
    assert judged["label"] == "unclear" and "could not be read" in judged["error"]
    calls = fake_judge(monkeypatch, '{"label": "legitimate", "reason": "x"}')
    monkeypatch.setattr(task_runner.budget, "judge_exceeded_message", lambda db: "the monthly budget is spent")
    run_check(Session, task)
    judged = reports(Session)[0]["web_copy"]["judgement"]
    assert judged["label"] == "unclear" and "budget" in judged["error"] and calls == []


def test_the_endpoint_needs_agent_trials(env, tmp_path):  # noqa: F811
    client, _, Session = env
    assert client.post("/submissions/s1/web-copy").status_code == 400
    store_trial(Session, tmp_path, 0, code("found"))
    assert client.post("/submissions/s1/web-copy").status_code == 202
    assert client.post("/submissions/nope/web-copy").status_code == 404
