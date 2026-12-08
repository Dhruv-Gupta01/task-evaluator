#!/bin/bash
set -euo pipefail
cat > /app/answer.md <<'MD'
HTTP 429 means "Too Many Requests": your script sent more requests than the API allows in a given time, so the
server is refusing for now. It is a rate limit, not a bug in the request itself.

What to do: when you get a 429, stop and wait before retrying. If the response has a `Retry-After` header, wait
that long (it is either a number of seconds or an HTTP date). If it is missing, back off exponentially (1s, 2s,
4s, ...) with some random jitter, and cap the number of retries. Also slow your normal request rate.
MD
