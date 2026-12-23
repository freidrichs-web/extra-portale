"""Copia per le statistiche di tutti gli annunci salvati (agenzie comprese), con i soli dati utili ai calcoli:
niente nomi, telefoni, foto, link, titolo, via o civico; coordinate arrotondate a circa 100 m.
Scrive immobiliare/Statistiche/<AAAA-MM>/<Regione>.csv.gz; rilanciata nello stesso mese aggiunge i nuovi ID.
Uso: python scripts/copia_statistiche.py <cartella immobiliare>"""
import csv, glob, gzip, io, os, sys
from datetime import date

base = sys.argv[1] if len(sys.argv) > 1 else "immobiliare"
CAMPI = ["ID", "Contratto", "Categoria", "Tipologia", "Prezzo_EUR", "Superficie_m2", "Locali", "Camere", "Bagni", "Piano",
         "Condizioni", "Regione", "Provincia", "Comune", "Macrozona", "Microzona", "Lat", "Lon", "Inserzionista",
         "Riscaldamento", "Dotazioni", "Anno_costruzione", "Anno_ristrutturazione",
         "Primo_Avvistamento", "Ultimo_Avvistamento"]
dest = os.path.join(base, "Statistiche", date.today().strftime("%Y-%m"))
os.makedirs(dest, exist_ok=True)
tot = 0
for cart in sorted(glob.glob(os.path.join(base, "Annunci", "*"))):
    if not os.path.isdir(cart): continue
    fp_out = os.path.join(dest, os.path.basename(cart) + ".csv.gz")
    righe = {}
    if os.path.exists(fp_out):
        with gzip.open(fp_out, "rt", encoding="utf-8", newline="") as f:
            righe = {r["ID"]: r for r in csv.DictReader(f, delimiter=";")}
    for fp in glob.glob(os.path.join(cart, "**", "*.csv"), recursive=True):
        with open(fp, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f, delimiter=";"):
                x = {k: r.get(k) or "" for k in CAMPI}
                for a, b in (("Lat", "Latitudine"), ("Lon", "Longitudine")):
                    try: x[a] = f"{float(r[b]):.3f}"
                    except (KeyError, TypeError, ValueError): x[a] = ""
                righe[r["ID"]] = x
    buf = io.StringIO()
    w = csv.DictWriter(buf, CAMPI, delimiter=";"); w.writeheader()
    w.writerows(righe[k] for k in sorted(righe))
    with open(fp_out, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as g:
        g.write(buf.getvalue().encode("utf-8"))
    tot += len(righe)
print(f"{tot} annunci in {dest}")
