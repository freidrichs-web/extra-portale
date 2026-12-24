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
# campo in più che i risultati contengono e il motore non passa: box e posto auto
P=$(grep -rl '"heating": _clean(prop.get("ga4Heating")),' scraper_engine --include=parsers.py | head -1 || true)
if [ -n "$P" ]; then
  sed -i 's/^\( *\)"heating": _clean(prop.get("ga4Heating")),/&\n\1"garage": _clean(prop.get("ga4Garage")),/' "$P"
else
  echo "::warning::il motore è cambiato: box e posto auto non verranno salvati"
fi
# il filtro sul tipo di proprietà: il sito vuole ownershipTypes[], il motore manda un nome che il sito ignora
if grep -rq '"tipoProprieta\[\]"' scraper_engine --include=api.py; then
  grep -rl '"tipoProprieta\[\]"' scraper_engine --include=api.py | xargs sed -i 's/"tipoProprieta\[\]"/"ownershipTypes[]"/'
fi
pip install -q -r scraper_engine/requirements.txt requests
echo "MOTORE_VAR_PROXY=$(val var_proxy | head -1)" >> "$GITHUB_ENV"
