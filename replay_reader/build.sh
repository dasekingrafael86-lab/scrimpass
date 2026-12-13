#!/usr/bin/env bash
# Baut den Replay-Leser aus dem Quellcode (für den Render-Build und lokal).
# Ergebnis: replay_reader/out/ScrimpassReplayReader (eine Datei, ohne installiertes .NET lauffähig).
set -euo pipefail
cd "$(dirname "$0")"
RID="${1:-linux-x64}"
DOTNET="${DOTNET:-$HOME/.dotnet/dotnet}"
if [ ! -x "$DOTNET" ]; then
  curl -fsSL https://dot.net/v1/dotnet-install.sh -o /tmp/dotnet-install.sh
  bash /tmp/dotnet-install.sh --channel 10.0 --install-dir "$HOME/.dotnet"
fi
"$DOTNET" publish -c Release -r "$RID" -o out
