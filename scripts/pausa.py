"""Quando non si fanno richieste: fermo deciso a mano e pausa dopo un rifiuto del sito."""
import os
from datetime import datetime, timezone

FERMO_FINO = datetime(2026, 12, 25, 10, 40, tzinfo=timezone.utc)     # 25/12 alle 11:40 in Italia; vale solo su GitHub
ORE_PAUSA_BLOCCO = 6      # dopo un rifiuto, in qualunque regione, si fermano tutte per queste ore


def leggi_ora(testo):
    try:
        t = datetime.fromisoformat((testo or "").strip())
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def ore_da(t):
    return (datetime.now(timezone.utc) - t).total_seconds() / 3600


def motivo_pausa(testi_blocco):
    """testi_blocco: contenuto dei file .blocco_*.txt. Restituisce il motivo della pausa, o None."""
    if os.environ.get("GITHUB_ACTIONS") == "true" and datetime.now(timezone.utc) < FERMO_FINO:
        return f"Raccolta ferma fino al {FERMO_FINO:%d/%m/%Y %H:%M} UTC"
    ultimi = [t for t in map(leggi_ora, testi_blocco) if t]
    if ultimi and ore_da(max(ultimi)) < ORE_PAUSA_BLOCCO:
        return f"Il sito ha rifiutato le richieste {ore_da(max(ultimi)):.1f} ore fa: pausa di {ORE_PAUSA_BLOCCO} ore"
    return None


def testi_blocco(cartella):
    out = []
    for fn in os.listdir(cartella):
        if fn.startswith(".blocco") and fn.endswith(".txt"):
            with open(os.path.join(cartella, fn), encoding="utf-8") as f:
                out.append(f.read())
    return out
