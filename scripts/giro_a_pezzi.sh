#!/usr/bin/env bash
# Giro completo su GitHub con gli stessi criteri del PC (locale.sh): 25-35 pagine, 2-6 minuti di pausa, e avanti finché
# la regione è finita. Al primo rifiuto del sito si ferma e non riprova. Un job dura al massimo 6 ore: l'ultimo pezzo
# parte entro 4 ore e mezza, il resto lo fa il turno dopo, dalla stessa pagina.
# Uso: TARGET_AREA=Molise bash scripts/giro_a_pezzi.sh
set -euo pipefail
a_caso() { echo $(( $1 + RANDOM % ($2 - $1 + 1) )); }
avanzamento() { { cat "immobiliare/.stato_$TARGET_AREA.txt" "immobiliare/.id_giro_$TARGET_AREA.txt" 2>/dev/null || true; } | cksum; }
blocco() { cat "immobiliare/.blocco_$TARGET_AREA.txt" 2>/dev/null || true; }
SECONDI_MAX=${SECONDI_MAX:-16200}
prima=$(blocco)
ultima=$(avanzamento)
while :; do
  PAGINE_MAX=$(a_caso 25 35); export PAGINE_MAX
  echo "Questo pezzo: $PAGINE_MAX pagine"
  MODALITA=completo ${COMANDO_PROVA:-python -u scripts/aggiorna_annunci.py}
  if [ "$(blocco)" != "$prima" ]; then echo "Il sito ha rifiutato: mi fermo, $TARGET_AREA riprende al prossimo turno."; break; fi
  if [ ! -f "immobiliare/.stato_$TARGET_AREA.txt" ]; then echo "$TARGET_AREA: giro completo FINITO o turno saltato."; break; fi
  # il pezzo non ha letto niente (raccolta ferma, motore non partito): inutile insistere
  impronta=$(avanzamento)
  if [ "$impronta" = "$ultima" ]; then echo "Nessun avanzamento: mi fermo."; break; fi
  ultima=$impronta
  attesa=$(a_caso "${PAUSA_DA:-120}" "${PAUSA_A:-360}")
  if [ $((SECONDS + attesa)) -gt "$SECONDI_MAX" ]; then echo "Tempo del turno finito: $TARGET_AREA riprende da qui al prossimo."; break; fi
  echo "Pausa di $(( (attesa + 30) / 60 )) minuti..."
  sleep "$attesa"
done
