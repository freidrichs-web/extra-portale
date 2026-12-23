"""Sposta nella cartella giusta gli annunci finiti sotto un'altra regione (immobiliare/Annunci/<Regione>/...).
Se l'annuncio c'è già nella cartella giusta, la riga sbagliata si toglie (si tiene il primo avvistamento più vecchio).
Uso: python scripts/sistema_regioni.py <cartella immobiliare>"""
import csv, glob, os, re, sys, unicodedata

REGIONI = ["Abruzzo", "Basilicata", "Calabria", "Campania", "Emilia-Romagna", "Friuli-Venezia Giulia", "Lazio",
           "Liguria", "Lombardia", "Marche", "Molise", "Piemonte", "Puglia", "Sardegna", "Sicilia", "Toscana",
           "Trentino-Alto Adige", "Umbria", "Valle d'Aosta", "Veneto"]

def fold(t):
    t = unicodedata.normalize("NFKD", str(t or "")); t = "".join(c for c in t if not unicodedata.combining(c)).casefold()
    return " ".join(re.sub(r"[^0-9a-z]+", " ", t).split())

def regione_di(nome_api):
    a = fold(str(nome_api or "").split("/")[0])
    for r in REGIONI:
        b = fold(r)
        if a and (a == b or a.startswith(b) or b.startswith(a)):
            return r
    return None

def leggi(fp):
    if not os.path.exists(fp): return None, []
    with open(fp, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f, delimiter=";"))
    return (rows[0], rows[1:]) if rows else (None, [])

def scrivi(fp, head, rows):
    os.makedirs(os.path.dirname(fp), exist_ok=True)
    with open(fp, "w", newline="", encoding="utf-8-sig") as fo:
        w = csv.writer(fo, delimiter=";"); w.writerow(head); w.writerows(rows)

base = os.path.join(sys.argv[1] if len(sys.argv) > 1 else "immobiliare", "Annunci")
spostati = tolti = senza_regione = 0
for fp in sorted(glob.glob(os.path.join(base, "*", "**", "*.csv"), recursive=True)):
    rel = os.path.relpath(fp, base); cartella, resto = rel.split(os.sep, 1)
    head, rows = leggi(fp)
    if not head: continue
    c = {h: i for i, h in enumerate(head)}
    restano, via = [], {}
    for r in rows:
        giusta = regione_di(r[c["Regione"]]) if len(r) > c["Regione"] else None
        if giusta is None:
            senza_regione += 1; restano.append(r); continue
        if giusta == cartella: restano.append(r)
        else: via.setdefault(giusta, []).append(r)
    if not via: continue
    for giusta, righe in via.items():
        dest = os.path.join(base, giusta, resto)
        h2, esistenti = leggi(dest)
        h2 = h2 or head
        idx = {x[0]: x for x in esistenti}
        for r in righe:
            r = (r + [""] * len(h2))[:len(h2)]
            if r[0] in idx:
                p = c["Primo_Avvistamento"]
                if r[p] and (not idx[r[0]][p] or r[p] < idx[r[0]][p]): idx[r[0]][p] = r[p]
                tolti += 1
            else:
                esistenti.append(r); idx[r[0]] = r; spostati += 1
        scrivi(dest, h2, esistenti)
    if restano: scrivi(fp, head, restano)
    else: os.remove(fp)
print(f"spostati {spostati}, tolti perché già nella cartella giusta {tolti}, senza regione (lasciati) {senza_regione}")
