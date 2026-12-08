"""Helper programs the checks need that are not Python packages, installed per machine.

dockerfile-pin (github.com/azu/dockerfile-pin) is what the vendored check-image-digests.sh runs. It is a compiled
program, different for each OS and CPU, so it is not in git (backend/.tools/ is ignored). The backend installs it
at startup when it is missing (AUTO_INSTALL_TOOLS, on by default): the version upstream CI uses, downloaded from
GitHub's release page and accepted only if its SHA-256 matches. A failed download is logged and the check stays
"not run", as before; startup is never held up. scripts/install_dockerfile_pin.py does the same by hand, and takes
an already downloaded archive for networks that block GitHub.
"""
import hashlib
import io
import logging
import platform
import tarfile
import threading
import urllib.request
import zipfile
from pathlib import Path

log = logging.getLogger(__name__)

VERSION = "v1.5.0"
SHA256 = {
    "darwin_amd64.tar.gz": "b8e3db0418aae0508af08fb99b9706f6ce73edba34ebc274829d523173e20c94",
    "darwin_arm64.tar.gz": "8e2dfd82c2eedeaf18ed8c9f833a51dce2f7f374906ba45e81515fc620d3890e",
    "linux_amd64.tar.gz": "88845bfbe4918596f00eb77ebeec8a0826026c9b24bcc83053cae48402e95ea6",
    "linux_arm64.tar.gz": "fc039f7aa19ba712cb419667d930e4a5052f33b5b6c9c408b1159c7adf585a36",
    "windows_amd64.zip": "6afcddc663062e1c873e485d2a2d7df83a74ae7a7821bf2a5eb27c27b0264827",
    "windows_arm64.zip": "9bc6a46426fe64cada7dae88629a7de2f849fb5146519817ae479c39fc0506fc",
}
TOOLS_BIN = Path(__file__).resolve().parents[2] / ".tools" / "bin"  # backend/.tools/bin, on the checks' PATH


def asset_name() -> str:
    system = {"Darwin": "darwin", "Linux": "linux", "Windows": "windows"}[platform.system()]
    machine = platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "amd64"
    return f"{system}_{arch}." + ("zip" if system == "windows" else "tar.gz")


def executable(asset: str | None = None) -> Path:
    return TOOLS_BIN / ("dockerfile-pin.exe" if (asset or asset_name()).endswith(".zip") else "dockerfile-pin")


def download(asset: str) -> bytes:
    url = f"https://github.com/azu/dockerfile-pin/releases/download/{VERSION}/dockerfile-pin_{asset}"
    with urllib.request.urlopen(url, timeout=120) as response:
        return response.read()


def install(data: bytes | None = None, asset: str | None = None) -> Path:
    """Verify the release archive (downloaded unless `data` is given) and put the program in TOOLS_BIN.
    Raises ValueError when the SHA-256 does not match; nothing is written then."""
    asset = asset or asset_name()
    data = download(asset) if data is None else data
    digest = hashlib.sha256(data).hexdigest()
    if digest != SHA256[asset]:
        raise ValueError(f"sha256 mismatch for {asset}: got {digest}, expected {SHA256[asset]}")
    target = executable(asset)
    if asset.endswith(".zip"):
        binary = zipfile.ZipFile(io.BytesIO(data)).read(target.name)
    else:
        binary = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz").extractfile(target.name).read()
    TOOLS_BIN.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".partial")  # a backend stopped mid-write leaves no broken program
    partial.write_bytes(binary)
    partial.chmod(0o755)
    partial.replace(target)
    return target


def ensure_dockerfile_pin() -> str:
    """Install dockerfile-pin if it is missing. Returns what happened; never raises."""
    if executable().is_file():
        return "already installed"
    try:
        target = install()
    except Exception as error:  # noqa: BLE001 - offline, GitHub blocked, unknown platform: the check stays "not run"
        log.warning("dockerfile-pin was not installed (check-image-digests stays 'not run'): %s", error)
        return f"not installed: {error}"
    log.info("installed dockerfile-pin %s to %s", VERSION, target)
    return f"installed {VERSION}"


def ensure_in_background() -> threading.Thread:
    thread = threading.Thread(target=ensure_dockerfile_pin, name="install-dockerfile-pin", daemon=True)
    thread.start()
    return thread
