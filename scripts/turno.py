"""Sceglie le regioni da fare e le scrive come output del workflow (regioni=[...]).
Uso: python scripts/turno.py rapido|completo <cartella immobiliare>
  rapido:   tutte quelle senza un giro rapido nelle ultime 20 ore, dalla più vecchia (girano una alla volta)
  completo: una regione per giro: prima quelle mai finite (nell'ordine di MAI_FINITE), poi i giri a metà,
            poi quella finita da più tempo, se sono passati almeno 14 giorni
REGIONE = una sola regione scelta a mano; OCCUPATE = regioni su cui sta lavorando il giro rapido (una per riga)."""
import json
import os
import sys

from datetime import date

from pausa import leggi_ora, motivo_pausa, ore_da, testi_blocco

REGIONI = ["Abruzzo", "Basilicata", "Calabria", "Campania", "Emilia-Romagna", "Friuli-Venezia Giulia", "Lazio",
           "Liguria", "Lombardia", "Marche", "Molise", "Piemonte", "Puglia", "Sardegna", "Sicilia", "Toscana",
           "Trentino-Alto Adige", "Umbria", "Valle d'Aosta", "Veneto"]
REGIONI_COMPLETO = 1      # una per giro, due giri al giorno
GIORNI_TRA_COMPLETI = 14
# le quasi finite, poi le piccole, poi le grandi (24/12/2026)
MAI_FINITE = ["Lazio", "Lombardia", "Valle d'Aosta", "Trentino-Alto Adige", "Molise", "Sardegna", "Umbria", "Veneto",
              "Toscana", "Piemonte", "Puglia", "Sicilia"]
ORE_TRA_RAPIDI = 20

# regioni senza il tipo di proprietà (le ultime 6 anche senza "a reddito"): prima quelle che farebbe il completo su GitHub
MIRATO = ["Umbria", "Veneto", "Toscana", "Friuli-Venezia Giulia", "Basilicata", "Marche", "Liguria", "Abruzzo", "Calabria",
          "Emilia-Romagna", "Campania", "Piemonte", "Puglia", "Sicilia"]


def da_fare_mirato(base, prima=""):
    """Quelle a cui manca ancora, a partire da `prima` se è tra loro. Un completo finito dopo il 24/12/2026 basta."""
    r = [x for x in MIRATO if "FATTO|" not in leggi(base, f".mirato_{x}.txt")
         and leggi(base, f".completo_{x}.txt").strip() <= "2026-12-24"]
    return sorted(r, key=lambda x: x != prima)


def leggi(base, nome):
    try:
        with open(os.path.join(base, nome), encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def ultimo_rapido(base, r):
    try:
        return leggi_ora(json.loads(leggi(base, f".rapido_{r}.txt") or "{}").get("fatto"))
    except ValueError:
        return None


def scegli(modalita, base, occupate=()):
    if modalita == "rapido":
        quando = {r: ultimo_rapido(base, r) for r in REGIONI}
        da_fare = [r for r in REGIONI if quando[r] is None or ore_da(quando[r]) >= ORE_TRA_RAPIDI]
        return sorted(da_fare, key=lambda r: quando[r].isoformat() if quando[r] else "")

    def priorita(r):
        finito = leggi(base, f".completo_{r}.txt").strip()
        if not finito:
            return (0, "", MAI_FINITE.index(r) if r in MAI_FINITE else 99)
        if leggi(base, f".stato_{r}.txt").count("\n") > 1:      # la prima riga è la versione
            return (1, finito, 0)
        try:
            giorni = (date.today() - date.fromisoformat(finito)).days
        except ValueError:
            giorni = 999
        return (2, finito, 0) if giorni >= GIORNI_TRA_COMPLETI else None
    return sorted((r for r in REGIONI if r not in occupate and priorita(r)), key=priorita)[:REGIONI_COMPLETO]


if __name__ == "__main__":
    modalita, base = sys.argv[1], sys.argv[2]
    motivo = motivo_pausa(testi_blocco(base))
    a_mano = os.environ.get("REGIONE", "").strip()
    if motivo:
        scelte = []
    elif a_mano in REGIONI:
        scelte = [a_mano]
    else:
        scelte = scegli(modalita, base, os.environ.get("OCCUPATE", "").splitlines())
    print(motivo or f"Regioni: {', '.join(scelte) or 'nessuna da fare'}", file=sys.stderr)
    print("regioni=" + json.dumps(scelte))
