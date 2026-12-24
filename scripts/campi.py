"""Campi ricavati da quelli dei risultati."""
import re
from datetime import date

_NUM = r"(\d{1,4}(?:\s?(?:bis|ter|quater)\b|\s?[A-Za-z]\b)?(?:\s?[/–-]\s?(?:\d{1,4}[A-Za-z]?|[A-Za-z])\b)?)"
_DOPO_VIA = re.compile(r"\s*,?\s*(?:n\.?\s*)?" + _NUM + r"\s*(?=,|$)", re.I)
_VIA_VIRGOLA = re.compile(r",\s*(?:n\.?\s*)?" + _NUM + r"\s*(?=,|$)", re.I)
_VIA_FINE = re.compile(r"^(?:via|viale|piazza|piazzale|corso|vicolo|largo)\s.*\D\s(\d{1,3}[A-Za-z]?)$", re.I)


def civico(titolo, via):
    """Il sito non dà il civico a parte: nei privati è nel titolo dopo la via, nelle aste dentro la via."""
    titolo, via = str(titolo or ""), str(via or "").strip()
    if not via:
        return ""
    i = titolo.lower().find(via.lower())
    m = _DOPO_VIA.match(titolo, i + len(via)) if i >= 0 else None
    m = m or _VIA_VIRGOLA.search(via)
    if not m and not re.search(r"provincial|statale|\bkm\b", via, re.I):
        m = _VIA_FINE.match(via)
    return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""


def data_asta(caratteristiche):
    """Data dell'asta (AAAA-MM-GG) dalle caratteristiche del risultato. Il motore legge il sito in inglese:
    "02/03/2027" è il 3 febbraio. Vuota se l'asta non ha una data."""
    for c in caratteristiche or []:
        if isinstance(c, dict) and c.get("type") == "saleDate":
            m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", str(c.get("label") or ""))
            if m:
                mese, giorno, anno = map(int, m.groups())
                try:
                    return date(anno, mese, giorno).isoformat()
                except ValueError:
                    return ""
    return ""
