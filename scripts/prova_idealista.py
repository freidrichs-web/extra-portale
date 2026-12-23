"""Prova: il motore idealista-scraper funziona dai server di GitHub su idealista.it?
Stampa le località trovate per alcune regioni e un estratto della prima pagina di ricerca."""
import json, subprocess, sys, time, urllib.parse, http.client, os

def get(path):
    c = http.client.HTTPConnection("127.0.0.1", 8000, timeout=120)
    c.request("GET", path)
    r = c.getresponse()
    return r.status, json.loads(r.read().decode("utf-8") or "{}")

proc = subprocess.Popen([sys.executable, "run.py"], cwd="idealista_engine")
for _ in range(60):
    try:
        if get("/health")[0] == 200: break
    except Exception: time.sleep(1)
print("server pronto", flush=True)
for q in ("Molise", "Campobasso", "Termoli", "Lombardia"):
    st, d = get(f"/locations/search?query={urllib.parse.quote(q)}&country=it")
    print(f"\n### locations/search {q}: HTTP {st}")
    print(json.dumps(d, ensure_ascii=False)[:1500])
    time.sleep(4)
for loc in ("molise", "campobasso-provincia", "termoli-campobasso"):
    st, d = get(f"/properties/search?location={loc}&country=it&operation=sale&property_type=homes&page=1")
    print(f"\n### properties/search {loc}: HTTP {st}")
    res = d.get("results") or []
    print("chiavi risposta:", list(d.keys()), "| risultati:", len(res), "| totale:", d.get("total") or d.get("count"), "| pagine:", d.get("total_pages"))
    tipi = {}
    for r in res:
        t = (r.get("advertiser") or {}).get("type"); tipi[t] = tipi.get(t, 0) + 1
    print("inserzionisti:", tipi)
    if res: print(json.dumps(res[0], ensure_ascii=False)[:1800])
    else: print(json.dumps(d, ensure_ascii=False)[:800])
    time.sleep(5)
proc.terminate()
