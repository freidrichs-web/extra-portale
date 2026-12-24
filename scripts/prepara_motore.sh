#!/usr/bin/env bash
# Scarica e installa il motore indicato in private_repo/config/motore.txt (righe chiave=valore:
# repo, var_proxy, nascondi). I valori "nascondi" vengono coperti nei log.
set -euo pipefail
CONF="${1:-private_repo/config/motore.txt}"
val() { sed -n "s/^$1=//p" "$CONF" | tr -d '\r'; }
while IFS= read -r v; do [ -n "$v" ] && echo "::add-mask::$v"; done < <(val nascondi)
REPO=$(val repo | head -1)
[ -n "$REPO" ] || { echo "::error::repo mancante in $CONF"; exit 1; }
gh repo clone "$REPO" scraper_engine -- --quiet --depth 1
pip install -q -r scraper_engine/requirements.txt requests playwright
if [ ! -d "$HOME/.cache/ms-playwright" ]; then
  python -m playwright install --with-deps chromium
fi
echo "MOTORE_VAR_PROXY=$(val var_proxy | head -1)" >> "$GITHUB_ENV"
