#!/bin/bash
set -euo pipefail
cat > /app/answer.md <<'MD'
# Why you see 429
The status 429 is the API telling you that you are calling it too often (rate limiting).

# Fix
- Read the `Retry-After` header on the 429 response. A value like `30` means wait 30 seconds; a date means wait
  until then.
- Retry only after that wait. Without the header, wait a little longer after each failure.
- Space your calls out so you stay under the limit.
MD
