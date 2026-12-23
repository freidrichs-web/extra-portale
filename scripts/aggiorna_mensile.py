import os, re, sys, time, json, csv, gzip, shutil, socket, subprocess, threading, http.client
from concurrent.futures import ThreadPoolExecutor, as_completed

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "immobiliare")
ENGINE_DIR = os.path.join(BASE_DIR, "scraper_engine")
COMUNI_FILE = os.path.join(DATA_DIR, "tutti_i_comuni_immobiliare.txt")
ZONE_FILE = os.path.join(DATA_DIR, "tutte_le_zone_immobiliare.txt")
# vecchi file unici (letti solo per la conversione una tantum, poi tolti)
CSV_COMUNI = os.path.join(DATA_DIR, "storico_prezzi_italia.csv")
CSV_ZONE = os.path.join(DATA_DIR, "storico_prezzi_zone_italia.csv")
# storico prezzi al m2: immobiliare/Prezzi/<Regione>/<Provincia>/<Comune>.csv
# un file per comune con le righe del comune (Livello = comune) e delle sue macro/microzone
PREZZI_DIR = os.path.join(DATA_DIR, "Prezzi")
HEADER_PREZZI = ["Livello", "Zona", "Key", "Contratto", "Mese", "Prezzo_m2"]
REGIONE_DI = {}
for _reg, _prov in [
    ("Abruzzo", "Chieti,L'Aquila,Pescara,Teramo"),
    ("Basilicata", "Matera,Potenza"),
    ("Calabria", "Catanzaro,Cosenza,Crotone,Reggio Calabria,Vibo Valentia"),
    ("Campania", "Avellino,Benevento,Caserta,Naples,Napoli,Salerno"),
    ("Emilia-Romagna", "Bologna,Ferrara,Forli Cesena,Forlì-Cesena,Modena,Parma,Piacenza,Ravenna,Reggio Emilia,Rimini"),
    ("Friuli-Venezia Giulia", "Gorizia,Pordenone,Trieste,Udine"),
    ("Lazio", "Frosinone,Latina,Rieti,Rome,Roma,Viterbo"),
    ("Liguria", "Genoa,Genova,Imperia,La Spezia,Savona"),
    ("Lombardia", "Bergamo,Brescia,Como,Cremona,Lecco,Lodi,Mantua,Mantova,Milan,Milano,Monza e Brianza,Pavia,Sondrio,Varese"),
    ("Marche", "Ancona,Ascoli Piceno,Fermo,Macerata,Pesaro Urbino,Pesaro e Urbino"),
    ("Molise", "Campobasso,Isernia"),
    ("Piemonte", "Alessandria,Asti,Biella,Cuneo,Novara,Turin,Torino,Verbania,Vercelli"),
    ("Puglia", "Bari,Barletta-Andria-Trani,Brindisi,Foggia,Lecce,Taranto"),
    ("Sardegna", "Cagliari,Gallura Nord-Est Sardegna,Medio Campidano,Nuoro,Ogliastra,Oristano,Sassari,Sulcis Iglesiente"),
    ("Sicilia", "Agrigento,Caltanissetta,Catania,Enna,Messina,Palermo,Ragusa,Syracuse,Siracusa,Trapani"),
    ("Toscana", "Arezzo,Florence,Firenze,Grosseto,Leghorn,Livorno,Lucca,Massa Carrara,Pisa,Pistoia,Prato,Siena"),
    ("Trentino-Alto Adige", "Bolzano,Trento"),
    ("Umbria", "Perugia,Terni"),
    ("Valle d'Aosta", "Aosta"),
    ("Veneto", "Belluno,Padua,Padova,Rovigo,Treviso,Venice,Venezia,Verona,Vicenza"),
    ("San Marino", "San Marino"),
]:
    for _p in _prov.split(","):
        REGIONE_DI[_p] = _reg
tls = threading.local()
lock = threading.Lock()

def log(msg):
    print(msg, flush=True)

def start_scraper_server():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        if s.connect_ex(("127.0.0.1", 8000)) == 0:
            log("Server API gia attivo.")
            return None
    run_script = os.path.join(ENGINE_DIR, "run.py")
    env = dict(os.environ)
    if env.get("PROXY_ANNUNCI") and env.get("MOTORE_VAR_PROXY"):
        env[env["MOTORE_VAR_PROXY"]] = env["PROXY_ANNUNCI"]
    proc = subprocess.Popen([sys.executable, run_script], cwd=ENGINE_DIR, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(1)
            if s.connect_ex(("127.0.0.1", 8000)) == 0:
                log("Server API pronto!")
                return proc
        time.sleep(1)
    proc.terminate()
    raise RuntimeError("Timeout server API")

def api_get(path):
    for _ in range(2):
        try:
            if not hasattr(tls, "conn"):
                tls.conn = http.client.HTTPConnection("127.0.0.1", 8000, timeout=12)
            tls.conn.request("GET", path)
            resp = tls.conn.getresponse()
            raw = resp.read()
            return json.loads(raw.decode("utf-8")) if resp.status == 200 else None
        except Exception:
            tls.conn = http.client.HTTPConnection("127.0.0.1", 8000, timeout=12)
    return None

def decompress_csv(csv_path):
    gz = csv_path + ".gz"
    if not os.path.exists(csv_path) and os.path.exists(gz):
        with gzip.open(gz, "rb") as fi, open(csv_path, "wb") as fo: shutil.copyfileobj(fi, fo)

def compress_csv(csv_path):
    gz = csv_path + ".gz"
    if os.path.exists(csv_path):
        with open(csv_path, "rb") as fi, gzip.open(gz, "wb") as fo: shutil.copyfileobj(fi, fo)
        os.remove(csv_path)

def safe_name(s):
    return re.sub(r'[\\/*?:"<>|]', "_", (s or "Altro").strip()) or "Altro"

SENZA_REGIONE = set()

def file_prezzi(prov, comune):
    reg = REGIONE_DI.get(prov.strip())
    if reg is None:
        reg = "Altro"
        if prov not in SENZA_REGIONE:
            SENZA_REGIONE.add(prov)
            # provincia nuova: va aggiunta a REGIONE_DI, intanto i dati finiscono in Prezzi/Altro
            print(f"::warning::Provincia '{prov}' senza regione in REGIONE_DI: salvata in Prezzi/Altro", flush=True)
    return os.path.join(PREZZI_DIR, safe_name(reg), safe_name(prov), safe_name(comune) + ".csv")

def scrivi_prezzi(righe):
    """righe: (provincia, comune, livello, zona, key, contratto, mese, prezzo), aggiunte al file del comune."""
    per_file = {}
    for r in righe:
        per_file.setdefault(file_prezzi(r[0], r[1]), []).append(r[2:])
    for fp, rs in per_file.items():
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        nuovo = not os.path.exists(fp)
        with open(fp, "a", newline="", encoding="utf-8") as fo:
            w = csv.writer(fo, delimiter=";")
            if nuovo: w.writerow(HEADER_PREZZI)
            w.writerows(rs)

def leggi_prezzi():
    """chiavi gia presenti: {(key, contratto, mese)} e {(key, contratto)} senza dati"""
    presenti, nodata = set(), set()
    for root, _, files in os.walk(PREZZI_DIR):
        for fn in files:
            if not fn.endswith(".csv"): continue
            with open(os.path.join(root, fn), encoding="utf-8") as f:
                rd = csv.reader(f, delimiter=";")
                next(rd, None)
                for r in rd:
                    if len(r) < 6: continue
                    if r[4] in ("NO_DATA", "N/A"): nodata.add((r[2], r[3]))
                    else: presenti.add((r[2], r[3], r[4]))
    return presenti, nodata

def converti_vecchi_storici():
    """Una tantum: divide storico_prezzi_italia e storico_prezzi_zone_italia nei file per comune."""
    if os.path.isdir(PREZZI_DIR) and any(os.scandir(PREZZI_DIR)): return
    if not (os.path.exists(CSV_COMUNI + ".gz") or os.path.exists(CSV_ZONE + ".gz")): return
    log("0. Conversione dei vecchi storici in immobiliare/Prezzi/<Regione>/<Provincia>/<Comune>.csv ...")
    righe = []
    for gz, is_z in ((CSV_COMUNI + ".gz", False), (CSV_ZONE + ".gz", True)):
        if not os.path.exists(gz): continue
        with gzip.open(gz, "rt", encoding="utf-8-sig", newline="") as f:
            rd = csv.reader(f, delimiter=";")
            next(rd, None)
            for r in rd:
                if is_z and len(r) >= 8: righe.append((r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7]))
                elif not is_z and len(r) >= 6: righe.append((r[0], r[1], "comune", "", r[2], r[3], r[4], r[5]))
    righe.sort(key=lambda r: (r[0], r[1], r[2] != "comune", r[3], r[4], r[5], r[6]))
    scrivi_prezzi(righe)
    senza = sorted({r[0] for r in righe if r[0].strip() not in REGIONE_DI})
    if senza: log(f"   province senza regione (in Prezzi/Altro): {senza}")
    log(f"   -> {len(righe)} righe divise per comune")
    for gz in (CSV_COMUNI + ".gz", CSV_ZONE + ".gz"):
        if os.path.exists(gz): os.remove(gz)

def process_new_cities():
    log("1. Controllo nuovi comuni (2002530 -> 2002700)...")
    found = {}
    if os.path.exists(COMUNI_FILE):
        for l in open(COMUNI_FILE, encoding="utf-8"):
            p = tuple(x.strip() for x in l.split("|"))
            if len(p) == 4: found[p[3]] = p
    ids = [i for i in range(2002530, 2002701) if f"city:{i}" not in found]
    new_c, new_z = [], []
    def inspect(i):
        k = f"city:{i}"
        d = api_get(f"/locations/zones?location={k}")
        if isinstance(d, dict) and isinstance(d.get("place"), dict):
            pl = d["place"]
            cn = pl.get("name")
            if cn:
                cs = pl.get("slug") or cn.lower().replace(" ", "-")
                pr = next((x.get("name") for x in pl.get("parents", []) if x.get("type") == "province"), "Altro")
                co = next((x.get("id") for x in pl.get("parents", []) if x.get("type") == "country"), "IT")
                if co == "IT":
                    zl = []
                    for mz in d.get("zones", []):
                        mzn, mzk = mz.get("name", ""), mz.get("key", "")
                        if mzk: zl.append((pr, cn, "macrozone", mzn, mzk))
                        for mi in mz.get("microzones", []):
                            miname, mik = mi.get("name", ""), mi.get("key", "")
                            if mik: zl.append((pr, cn, "microzone", f"{mzn} > {miname}", mik))
                    return ((pr, cn, cs, k), zl)
        return None
    with ThreadPoolExecutor(max_workers=15) as ex:
        for r in ex.map(inspect, ids):
            if r:
                found[r[0][3]] = r[0]
                new_c.append(r[0])
                new_z.extend(r[1])
    if not new_c:
        log("   -> Nessun nuovo comune.")
        return
    log(f"   -> Trovati {len(new_c)} nuovi comuni e {len(new_z)} zone!")
    with open(COMUNI_FILE, "w", encoding="utf-8") as f:
        for v in sorted(found.values(), key=lambda x: (x[0], x[1])): f.write(" | ".join(v) + "\n")
    righe = []
    for pr, cn, cs, k in new_c:
        for c in ("sale", "rent"):
            d = api_get(f"/market/price_history?location={k}&contract={c}")
            sr = d.get("series", []) if isinstance(d, dict) else []
            if not sr: righe.append((pr, cn, "comune", "", k, c, "N/A", ""))
            else:
                for s in sr: righe.append((pr, cn, "comune", "", k, c, s.get("month"), s.get("average_per_m2")))
    scrivi_prezzi(righe)
    if new_z:
        az = set(tuple(x.strip() for x in l.split("|")) for l in open(ZONE_FILE, encoding="utf-8") if len(l.split("|")) == 5) if os.path.exists(ZONE_FILE) else set()
        az.update(new_z)
        with open(ZONE_FILE, "w", encoding="utf-8") as f:
            for z in sorted(az): f.write(" | ".join(z) + "\n")
        righe = []
        for pr, cn, zt, zn, zk in new_z:
            for c in ("sale", "rent"):
                d = api_get(f"/market/price_history?location={zk}&contract={c}")
                sr = d.get("series", []) if isinstance(d, dict) else []
                if not sr: righe.append((pr, cn, zt, zn, zk, c, "N/A", ""))
                else:
                    for s in sr: righe.append((pr, cn, zt, zn, zk, c, s.get("month"), s.get("average_per_m2")))
        scrivi_prezzi(righe)

def update_latest(tm):
    """Aggiunge il mese tm a comuni e zone che non ce l'hanno ancora (controllo per chiave e contratto)."""
    presenti, nodata = leggi_prezzi()
    tasks = []
    if os.path.exists(COMUNI_FILE):
        for l in open(COMUNI_FILE, encoding="utf-8"):
            p = [x.strip() for x in l.split("|")]
            if len(p) == 4:
                for c in ("sale", "rent"):
                    if (p[3], c, tm) not in presenti and (p[3], c) not in nodata:
                        tasks.append((p[0], p[1], "comune", "", p[3], c))
    if os.path.exists(ZONE_FILE):
        for l in open(ZONE_FILE, encoding="utf-8"):
            p = [x.strip() for x in l.split("|")]
            if len(p) == 5:
                for c in ("sale", "rent"):
                    if (p[4], c, tm) not in presenti and (p[4], c) not in nodata:
                        tasks.append((p[0], p[1], p[2], p[3], p[4], c))
    log(f"Aggiornamento prezzi {tm}: {len(tasks)} task...")
    def fetch(it):
        d = api_get(f"/market/price_history?location={it[4]}&contract={it[5]}")
        if isinstance(d, dict) and d.get("series"):
            last = d["series"][-1]
            m, pr = last.get("month"), last.get("average_per_m2")
            if m and (it[4], it[5], m) not in presenti:
                return it + (m, pr)
        return None
    buf, added = [], 0
    with ThreadPoolExecutor(max_workers=20) as ex:
        for idx, fut in enumerate(as_completed([ex.submit(fetch, t) for t in tasks]), 1):
            row = fut.result()
            if row:
                buf.append(row)
                added += 1
            if idx % 1000 == 0:
                # si salva a blocchi: se il job si interrompe, il mese riprende da dove era arrivato
                scrivi_prezzi(buf); buf = []
                log(f"   Avanzamento: {idx}/{len(tasks)} (+{added})")
    scrivi_prezzi(buf)
    log(f"   -> Aggiunte {added} nuove righe per {tm}.")

if __name__ == "__main__":
    proc = None
    try:
        converti_vecchi_storici()
        proc = start_scraper_server()
        process_new_cities()
        d = api_get("/market/price_history?location=city:6737&contract=sale")
        lm = d["series"][-1].get("month") if isinstance(d, dict) and d.get("series") else None
        log(f"Ultimo mese disponibile: {lm}")
        if lm:
            update_latest(lm)
    finally:
        if proc: proc.terminate()
