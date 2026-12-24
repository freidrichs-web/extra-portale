#!/usr/bin/env bash
# Giro rapido o completo di una regione dal PC, con caricamento nella repo dei dati. Lo avvia prova_locale.bat.
# Uso: REGIONE=Molise GIRO=rapido bash scripts/locale.sh   (dalla cartella del codice; senza GIRO lo chiede)
set -euo pipefail
{   # tra graffe: bash legge tutto il file prima di partire, così un aggiornamento durante il giro non lo disturba
if curl -s -m 5 -o /dev/null http://127.0.0.1:8000/health; then
  echo "C'è già un giro in corso in un'altra finestra: aspetta che finisca. Questa non fa niente."
  exit 1
fi
export PYTHONUTF8=1
DATI=private_repo
SEGNO=immobiliare/.da_salvare        # regione e commit di partenza di un giro non ancora caricato

for riga in private_repo/ immobiliare/ venv/; do
  grep -qxF "$riga" .git/info/exclude 2>/dev/null || echo "$riga" >> .git/info/exclude
done
if [ -f venv/Scripts/activate ] || [ -f venv/bin/activate ]; then :; else
  echo "Preparo Python..."
  if py -3 --version >/dev/null 2>&1; then py -3 -m venv venv
  elif python3 --version >/dev/null 2>&1; then python3 -m venv venv; else python -m venv venv; fi
fi
if [ -f venv/Scripts/activate ]; then . venv/Scripts/activate; else . venv/bin/activate; fi

if [ ! -d "$DATI/.git" ]; then
  echo "Scarico i dati (se si apre una finestra di GitHub, fai l'accesso)..."
  rm -rf "$DATI"
  git clone -q --depth 1 -c core.autocrlf=false -c core.longpaths=true "${REPO_DATI:-https://github.com/freidrichs-web/dati-extra-portale}" "$DATI"
fi
d() { git -C "$DATI" "$@"; }
# Git per Windows cambia i fine riga: nei dati devono restare identici, o ogni file risulterebbe modificato
if [ "$(d config --local core.autocrlf || true)" != false ]; then
  d config core.autocrlf false; d config core.longpaths true; rm -f "$DATI/.git/index"
fi
d config user.name "freidrichs-web"; d config user.email "$(git log -1 --format=%ae)"

allinea() { d fetch -q origin main && d reset -q --hard origin/main && d clean -fdq immobiliare; }

salva() {   # $1 regione, $2 commit di partenza
  local r="$1" base="$2" i t f
  for i in 1 2 3 4 5; do
    allinea || { echo "NON CARICATO: GitHub non risponde. Riapri il file e ci riprova."; return 1; }
    if ! d diff --quiet "$base" origin/main -- "immobiliare/Annunci/$r" "immobiliare/.rapido_$r.txt" "immobiliare/.stato_$r.txt" "immobiliare/.completo_$r.txt"; then
      echo "NON CARICATO: nel frattempo $r è stata aggiornata da un giro su GitHub. Restano validi quei dati."
      return 0
    fi
    # privati e aste non spariscono mai (al massimo diventano "Rimosso"): se ne manca anche uno, la copia sul PC è
    # incompleta. Le vecchie righe di agenzie invece il giro completo le toglie apposta.
    python - "$DATI/immobiliare/Annunci/$r" "immobiliare/Annunci/$r" <<'PY' || { echo "NON CARICATO: sul PC mancano annunci che ci sono nella repo."; rm -f "$SEGNO"; return 1; }
import csv, glob, os, sys
def leggi(c):
    out = {}
    for f in glob.glob(os.path.join(glob.escape(c), "**", "*.csv"), recursive=True):
        with open(f, encoding="utf-8-sig", newline="") as h:
            for r in csv.DictReader(h, delimiter=";"):
                out[r["ID"]] = r.get("Inserzionista") == "Privato" or r.get("Contratto") in ("Asta", "auction")
    return out
prima, dopo = leggi(sys.argv[1]), leggi(sys.argv[2])
persi = [k for k, da_tenere in prima.items() if k not in dopo and da_tenere]
print(f"Annunci: {len(prima)} prima, {len(dopo)} adesso, {len(dopo.keys() - prima.keys())} nuovi", flush=True)
sys.exit(1 if persi else 0)
PY
    rm -rf "$DATI/immobiliare/Annunci/$r"
    if [ -d "immobiliare/Annunci/$r" ]; then cp -r "immobiliare/Annunci/$r" "$DATI/immobiliare/Annunci/" || return 1; fi
    for t in stato id_giro completo rapido blocco; do
      f=".${t}_$r.txt"
      rm -f "$DATI/immobiliare/$f"
      if [ -f "immobiliare/$f" ]; then tr -d '\r' < "immobiliare/$f" > "$DATI/immobiliare/$f"; fi
    done
    d add immobiliare/
    if d diff --staged --quiet; then echo "Niente di nuovo da caricare."; return 0; fi
    d commit -q -m "Aggiornamento $r $(date +%Y-%m-%d) (dal PC)"
    if d push -q origin HEAD:main; then echo "CARICATO su GitHub: $r"; return 0; fi
    sleep 5
  done
  echo "NON CARICATO: GitHub non ha accettato il caricamento. Riapri il file e ci riprova."
  return 1
}

if [ -f "$SEGNO" ]; then
  { read -r r; read -r base; } < "$SEGNO"
  echo "Trovato un giro su $r non ancora caricato: lo carico adesso."
  salva "$r" "$base" || [ ! -f "$SEGNO" ] || exit 1      # se è solo da riprovare ci si ferma, altrimenti si va avanti
  rm -f "$SEGNO"
fi

REGIONE=$(python -c 'import sys; sys.path.insert(0, "scripts"); from turno import REGIONI; n = sys.argv[1].strip().casefold(); print(next((r for r in REGIONI if r.casefold() == n), ""))' "${REGIONE:-Molise}" | tr -d '\r')
[ -n "$REGIONE" ] || { echo "Regione non riconosciuta: scrivila per intero, ad esempio Friuli-Venezia Giulia."; exit 1; }

if [ -z "${GIRO:-}" ]; then
  echo; echo "R = rapido, solo annunci nuovi (circa mezz'ora)"
  echo "C = completo, tutti gli annunci, prezzi, rimossi, tipo di proprietà (da qualche ora a più giorni)"
  read -r -p "Quale giro? (Invio = rapido): " GIRO || true
fi
case "$(printf %s "${GIRO:-r}" | tr -d '\r ' | tr A-Z a-z)" in c*) GIRO=completo;; *) GIRO=rapido;; esac

# prepara_motore.sh usa "gh" solo per scaricare il motore, che è pubblico: basta git
gh() { git clone -q --depth 1 "https://github.com/$3" "$4"; }
export -f gh
rm -rf scraper_engine
GITHUB_ENV=/dev/null bash scripts/prepara_motore.sh > .git/motore.log 2>&1 || { cat .git/motore.log; echo "ERRORE: motore non installato."; exit 1; }

while :; do
  echo "Scarico gli ultimi dati di $REGIONE..."
  allinea
  rm -rf immobiliare; mkdir -p immobiliare/Annunci
  find "$DATI/immobiliare" -maxdepth 1 -type f -exec cp {} immobiliare/ \;
  if [ -d "$DATI/immobiliare/Annunci/$REGIONE" ]; then cp -r "$DATI/immobiliare/Annunci/$REGIONE" immobiliare/Annunci/; fi
  printf '%s\n%s\n' "$REGIONE" "$(d rev-parse HEAD)" > "$SEGNO"

  echo; echo "Avvio il giro $GIRO su: $REGIONE ($(date +%H:%M))"
  esito=0
  TARGET_AREA="$REGIONE" MODALITA="$GIRO" ${COMANDO_PROVA:-python -u scripts/aggiorna_annunci.py} || esito=$?
  echo; echo "Salvo i risultati..."
  salva "$REGIONE" "$(sed -n 2p "$SEGNO")"
  rm -f "$SEGNO"
  [ $esito = 0 ] || exit $esito
  # il completo si ferma ogni 5 ore e un quarto per salvare: se non ha finito riparte da solo, tranne che in pausa
  if [ "$GIRO" = rapido ] || [ ! -f "immobiliare/.stato_$REGIONE.txt" ]; then break; fi
  pausa=$(python -c 'import sys; sys.path.insert(0, "scripts"); from pausa import *; print(motivo_pausa(testi_blocco("immobiliare")) or "")')
  if [ -n "$pausa" ]; then echo "$pausa. Riapri il file più tardi: riprende da qui."; break; fi
  echo "Non ha ancora finito: continuo da dov'era."
done
exit 0
}
