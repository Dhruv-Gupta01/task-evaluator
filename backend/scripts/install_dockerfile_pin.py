"""Install the dockerfile-pin CLI that the vendored check-image-digests.sh needs.

    uv run python scripts/install_dockerfile_pin.py [--archive FILE]

The backend already does this at startup when the program is missing (app/services/tools.py, AUTO_INSTALL_TOOLS).
Use this by hand to reinstall, or on a network that cuts off GitHub's release CDN: download the archive another way
and pass it with --archive; it is checked against the same sha256.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import tools  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--archive", type=Path, help="an already downloaded release archive for this machine")
    args = ap.parse_args()
    try:
        target = tools.install(args.archive.read_bytes() if args.archive else None)
    except ValueError as error:
        print(error)
        return 1
    print(f"installed dockerfile-pin {tools.VERSION} ({tools.asset_name()}, sha256 ok) to {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
