# The separate verifier: the task's pinned base image plus Reward Kit, installed from the committed uv.lock.
FROM ghcr.io/laude-institute/t-bench/python-3-13:20250620@sha256:236734f0cafcce942ca09316d57236c2273a2b5411e116454a22cf6d718d95f5

ENV PYTHONDONTWRITEBYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never

COPY --from=ghcr.io/astral-sh/uv@sha256:95f2aa1fe59274951cfe9b0cbc7972e879ff1004bc8945d130a32eb0dbd85945 /uv /tmp/uv
COPY pyproject.toml uv.lock /tmp/deps/
RUN UV_PROJECT_ENVIRONMENT=/opt/rewardkit-env /tmp/uv sync --project /tmp/deps --locked --only-group rewardkit \
        --default-index https://pypi.org/simple \
    && rm -rf /tmp/uv /tmp/deps /root/.cache/uv

# Separate-mode verifiers own /tests themselves.
COPY . /tests/
RUN chmod +x /tests/test.sh && mkdir -p /app /logs/verifier
WORKDIR /app
