"""Prova: il motore idealista-scraper arriva a idealista.it dai server di GitHub, tramite i proxy pubblici
italiani di proxy_it.py (come notizie-portale)? Si cambia proxy solo se quello in uso non arriva al sito;
se il sito rifiuta (anti-bot) ci si ferma, senza provare altri proxy."""
import json, os, subprocess, sys, time, urllib.parse, http.client
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import proxy_it

def get(path, timeout=90):
    c = http.client.HTTPConnection("127.0.0.1", 8000, timeout=timeout)
    c.request("GET", path)
    r = c.getresponse()
    raw = r.read()
    try: return r.status, json.loads(raw.decode("utf-8") or "{}")
    except ValueError: return r.status, {"error": raw[:200].decode("utf-8", "replace")}

proc = None
def avvia(proxy):
    global proc
    if proc: proc.terminate(); proc.wait(timeout=15)
    env = dict(os.environ)
    if proxy: env["IDEALISTA_PROXY"] = proxy
    else: env.pop("IDEALISTA_PROXY", None)
    proc = subprocess.Popen([sys.executable, "run.py"], cwd="idealista_engine", env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(40):
        try:
            if get("/health", 3)[0] == 200: return
        except Exception: time.sleep(1)
    sys.exit("motore non partito")

def rifiuto(st, d):
    m = str(d).lower()
    return st == 503 or "blocked" in m or "anti-bot" in m

scelto = None
fisso = (os.environ.get("IDEALISTA_PROXY") or "").strip()
candidati = [fisso] if fisso else list(proxy_it.candidati(30))
for i, p in enumerate(candidati, 1):
    avvia(p)
    t = time.time()
    try: st, d = get("/locations/search?query=Molise&country=it")
    except Exception as e: st, d = 0, {"error": f"nessuna risposta dal motore: {e}"}
    print(f"[{i}] {p}: HTTP {st} in {time.time()-t:.0f}s  {json.dumps(d, ensure_ascii=False)[:160]}", flush=True)
    if st == 200:
        scelto = p; break
    if rifiuto(st, d):
        print("-> idealista rifiuta tramite proxy (anti-bot): mi fermo, non provo altri proxy.", flush=True)
        break
    proxy_it.scarta(p)

if scelto:
    print(f"\nPROXY OK: {scelto}", flush=True)
    for loc in ("molise", "campobasso-provincia", "termoli-campobasso"):
        time.sleep(6)
        st, d = get(f"/properties/search?location={loc}&country=it&operation=sale&property_type=homes&page=1")
        res = d.get("results") or []
        tipi = {}
        for r in res:
            k = (r.get("advertiser") or {}).get("type"); tipi[k] = tipi.get(k, 0) + 1
        print(f"\n### {loc}: HTTP {st} | chiavi {list(d.keys())} | risultati {len(res)} | totale {d.get('total') or d.get('count')} | pagine {d.get('total_pages')} | inserzionisti {tipi}")
        print(json.dumps(res[0] if res else d, ensure_ascii=False)[:1500])
        if rifiuto(st, d): print("-> rifiuto: mi fermo."); break
else:
    print("\nNESSUN PROXY HA FUNZIONATO", flush=True)
if proc: proc.terminate()
