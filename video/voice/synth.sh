#!/usr/bin/env bash
# Synthesise each narration line with Gemini TTS, one request per line, rotating keys.
# Usage: voice/synth.sh <keys-file> [line-id ...]   (run from video/)
# Keys are read one per line and only ever passed through the environment.
set -euo pipefail
KEYS_FILE="$1"; shift
ENGINE="$HOME/.claude/skills/media-use/audio/scripts/audio.mjs"
KEYS=(); while IFS= read -r line || [ -n "$line" ]; do [ -n "$line" ] && KEYS+=("$line"); done < "$KEYS_FILE"
if [ $# -gt 0 ]; then IDS=("$@"); else IDS=($(node -e 'for (const l of require("./voice/lines.json").lines) console.log(l.id)')); fi
k=0
for id in "${IDS[@]}"; do
  node -e '
    const s = require("./voice/lines.json"); const l = s.lines.find(x => x.id === process.argv[1]);
    if (!l) { console.error("no line " + process.argv[1]); process.exit(1); }
    require("fs").writeFileSync("voice/request.json", JSON.stringify({ provider: "gemini", tts_model: "gemini-3.8-flash-tts", voice: "Despina", lang: "en", style: s.style, lines: [l], bgm: { mode: "none" } }, null, 2));
  ' "$id"
  ok=0
  for attempt in 1 2 3 4 5 6; do
    rm -f "assets/voice/$id.wav"
    if GEMINI_API_KEY="${KEYS[$((k % ${#KEYS[@]}))]}" node "$ENGINE" --request voice/request.json --hyperframes . --out "voice/meta-$id.json" --only tts > "voice/log-$id.txt" 2>&1 && [ -s "assets/voice/$id.wav" ]; then ok=1; fi
    k=$((k + 1))
    sed -E 's/(AQ\.|AIza)[A-Za-z0-9_.-]+/<redacted>/g' "voice/log-$id.txt" | tail -2
    [ $ok -eq 1 ] && break
    sleep 12
  done
  [ $ok -eq 1 ] && echo "ok $id" || echo "FAILED $id"
  sleep 6
done
rm -f voice/request.json
