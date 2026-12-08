"""dockerfile-pin is installed at startup when missing (services/tools.py): verified by SHA-256, written whole or
not at all, and a failure never stops the backend."""
import hashlib
import io
import tarfile

import pytest

from app.services import tools


@pytest.fixture
def bin_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "TOOLS_BIN", tmp_path / "bin")
    monkeypatch.setattr(tools, "asset_name", lambda: "linux_amd64.tar.gz")
    return tmp_path / "bin"


def archive(content=b"#!/bin/sh\necho pin\n"):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("dockerfile-pin")
        info.size = len(content)
        tar.addfile(info, io.BytesIO(content))
    return buf.getvalue()


def test_installs_when_missing_and_the_hash_matches(bin_dir, monkeypatch):
    data = archive()
    monkeypatch.setitem(tools.SHA256, "linux_amd64.tar.gz", hashlib.sha256(data).hexdigest())
    monkeypatch.setattr(tools, "download", lambda asset: data)
    assert tools.ensure_dockerfile_pin().startswith("installed")
    exe = bin_dir / "dockerfile-pin"
    assert exe.read_bytes() == b"#!/bin/sh\necho pin\n" and exe.stat().st_mode & 0o111
    assert not list(bin_dir.glob("*.partial"))


def test_a_wrong_hash_installs_nothing_and_does_not_raise(bin_dir, monkeypatch):
    monkeypatch.setattr(tools, "download", lambda asset: archive(b"tampered"))
    assert tools.ensure_dockerfile_pin().startswith("not installed: sha256 mismatch")
    assert not (bin_dir / "dockerfile-pin").exists()


def test_offline_is_only_logged(bin_dir, monkeypatch):
    def offline(asset):
        raise OSError("network unreachable")

    monkeypatch.setattr(tools, "download", offline)
    assert tools.ensure_dockerfile_pin() == "not installed: network unreachable"


def test_nothing_is_downloaded_when_it_is_already_there(bin_dir, monkeypatch):
    bin_dir.mkdir()
    (bin_dir / "dockerfile-pin").write_text("x")
    monkeypatch.setattr(tools, "download", lambda asset: pytest.fail("should not download"))
    assert tools.ensure_dockerfile_pin() == "already installed"


def test_the_checks_look_where_it_is_installed():
    from app.services import tb_static_checks

    assert tools.TOOLS_BIN == tb_static_checks.TOOLS_BIN
