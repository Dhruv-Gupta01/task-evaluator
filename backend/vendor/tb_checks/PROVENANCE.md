# Vendored: Terminal-Bench's AI-usage detection script

Source: https://github.com/harbor-framework/terminal-bench
Path: `scripts/checks/check_ai_detection.py`
Commit: `d67599388f60e132642ea8b428f31a2f7e3268cc` (2026-12-09); the file is byte-identical to the
earlier pin, `3ed8cf9397ba1fd5ae10968cfdc665427ce15c67` (2026-11-30).
License: Apache License 2.0 (see upstream repo's `LICENSE`)

This folder used to hold Terminal-Bench's 29 bash `check-*.sh` static checks (and their helpers
`check-cpu-threads.py` and `check-lockfiles.py`). Upstream replaced them with `harbor lint` rules on
2026-12-02 (`c409b20`, #2930), and the platform now runs those rules from `vendor/tb_lint/` (see
the PROVENANCE.md there, which also maps each old script to its rule). The scripts were removed
from here then. Upstream keeps `check_ai_detection.py` in `scripts/checks/`, so it stays.

`check_ai_detection.py` is Layer 3 of Terminal-Bench's own three-layer AI-usage detection (see
`docs/prompts/task-implementation.toml`'s `instruction_concision` criterion for Layer 2, run via the
platform's Rubric Check "TB" option). It is not wired into any of Terminal-Bench's own automatic CI
workflows: it's optional, enabled only by adding a step with a `GPTZERO_API_KEY` secret. It calls a
real third-party service (GPTZero, api.gptzero.me) to check `instruction.md` and `solution/solve.sh`
for AI-generated text (threshold 0.70 on `completely_generated_prob`), and no-ops (prints a warning,
exit 0) when `GPTZERO_API_KEY` isn't set -- behavior this platform's own wrapper
(`app/services/ai_detection.py`) relies on rather than reimplementing.

It is copied verbatim, unmodified, from the upstream repo at the commit above. To update: re-clone
the upstream repo, compare `scripts/checks/check_ai_detection.py` with the copy here, and update the
commit above.
