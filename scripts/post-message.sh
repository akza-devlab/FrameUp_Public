#!/usr/bin/env bash
# Put a message on the screen:  FRAME_URL=https://… FRAME_AGENT_TOKEN=… scripts/post-message.sh "Text" [low|normal|high]
set -euo pipefail
: "${FRAME_URL:?set FRAME_URL}" "${FRAME_AGENT_TOKEN:?set FRAME_AGENT_TOKEN}"
python3 - "$1" "${2:-normal}" <<'PY' | curl -sS -X POST "${FRAME_URL%/}/v1/messages" \
  -H "Authorization: Bearer $FRAME_AGENT_TOKEN" -H "Content-Type: application/json" --data-binary @-
import json, sys
print(json.dumps({"text": sys.argv[1], "priority": sys.argv[2], "source": "script"}))
PY
echo
