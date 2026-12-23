"""Una tantum: traduce in italiano i CSV degli annunci già salvati (immobiliare/Annunci/**).
Uso: python scripts/traduci_annunci.py <cartella immobiliare>"""
import csv, glob, os, sys
from traduzioni import traduci_riga

base = sys.argv[1] if len(sys.argv) > 1 else "immobiliare"
n_file = n_righe = 0
for fp in glob.glob(os.path.join(base, "Annunci", "**", "*.csv"), recursive=True):
    with open(fp, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f, delimiter=";"))
    if not rows:
        continue
    col = {h: i for i, h in enumerate(rows[0])}
    nuove = [traduci_riga(list(r), col) for r in rows[1:]]
    if nuove != rows[1:]:
        n_righe += sum(1 for a, b in zip(nuove, rows[1:]) if a != b)
        with open(fp, "w", newline="", encoding="utf-8-sig") as fo:
            w = csv.writer(fo, delimiter=";")
            w.writerow(rows[0]); w.writerows(nuove)
        n_file += 1
print(f"tradotte {n_righe} righe in {n_file} file")
