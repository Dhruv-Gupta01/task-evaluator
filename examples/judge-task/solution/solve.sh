#!/bin/bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
case "${SOLUTION:-1}" in
  1) bash "$here/solve_1.sh" ;;
  2) bash "$here/solve_2.sh" ;;
  *) echo "unknown SOLUTION" >&2; exit 2 ;;
esac
