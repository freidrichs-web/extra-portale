import os, sys, time, json, csv, gzip, shutil, socket, subprocess, threading, http.client
from concurrent.futures import ThreadPoolExecutor, as_completed

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "immobiliare")
ENGINE_DIR = os.path.join(BASE_DIR, "scraper_engine")
COMUNI_FILE = os.path.join(DATA_DIR, "tutti_i_comuni_immobiliare.txt")
ZONE_FILE = os.path.join(DATA_DIR, "tutte_le_zone_immobiliare.txt")
CSV_COMUNI = os.path.join(DATA_DIR, "storico_prezzi_italia.csv")
CSV_ZONE = os.path.join(DATA_DIR, "storico_prezzi_zone_italia.csv")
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
    proc = subprocess.Popen([sys.executable, run_script], cwd=ENGINE_DIR, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
    decompress_csv(CSV_COMUNI)
    with open(CSV_COMUNI, "a", newline="", encoding="utf-8-sig") as fo:
        w = csv.writer(fo, delimiter=";")
        for pr, cn, cs, k in new_c:
            for c in ("sale", "rent"):
                d = api_get(f"/market/price_history?location={k}&contract={c}")
                sr = d.get("series", []) if isinstance(d, dict) else []
                if not sr: w.writerow([pr, cn, k, c, "N/A", ""])
                else:
                    for s in sr: w.writerow([pr, cn, k, c, s.get("month"), s.get("average_per_m2")])
    compress_csv(CSV_COMUNI)
    if new_z:
        az = set(tuple(x.strip() for x in l.split("|")) for l in open(ZONE_FILE, encoding="utf-8") if len(l.split("|")) == 5) if os.path.exists(ZONE_FILE) else set()
        az.update(new_z)
        with open(ZONE_FILE, "w", encoding="utf-8") as f:
            for z in sorted(az): f.write(" | ".join(z) + "\n")
        decompress_csv(CSV_ZONE)
        with open(CSV_ZONE, "a", newline="", encoding="utf-8-sig") as fo:
            w = csv.writer(fo, delimiter=";")
            for pr, cn, zt, zn, zk in new_z:
                for c in ("sale", "rent"):
                    d = api_get(f"/market/price_history?location={zk}&contract={c}")
                    sr = d.get("series", []) if isinstance(d, dict) else []
                    if not sr: w.writerow([pr, cn, zt, zn, zk, c, "N/A", ""])
                    else:
                        for s in sr: w.writerow([pr, cn, zt, zn, zk, c, s.get("month"), s.get("average_per_m2")])
        compress_csv(CSV_ZONE)

def update_latest(src, csv_p, tm, is_z=False):
    if not os.path.exists(src): return
    decompress_csv(csv_p)
    ex_t, nodata, presenti = set(), set(), set()
    fe = os.path.exists(csv_p)
    if fe:
        with open(csv_p, encoding="utf-8-sig") as f:
            rd = csv.reader(f, delimiter=";")
            next(rd, None)
            for r in rd:
                if is_z and len(r) >= 7: k, c, m = r[4], r[5], r[6]
                elif not is_z and len(r) >= 5: k, c, m = r[2], r[3], r[4]
                else: continue
                if m in ("NO_DATA", "N/A"): nodata.add((k, c))
                else:
                    presenti.add((k, c, m))
                    if m == tm: ex_t.add((k, c))
    if tm and len(ex_t) > 1000:
        log(f"   -> {os.path.basename(csv_p)}: mese {tm} gia presente. Salto.")
        compress_csv(csv_p)
        return
    tasks = []
    for l in open(src, encoding="utf-8"):
        p = [x.strip() for x in l.split("|")]
        if is_z and len(p) == 5:
            for c in ("sale", "rent"):
                if (p[4], c) not in ex_t and (p[4], c) not in nodata: tasks.append((p[0], p[1], p[2], p[3], p[4], c))
        elif not is_z and len(p) == 4:
            for c in ("sale", "rent"):
                if (p[3], c) not in ex_t and (p[3], c) not in nodata: tasks.append((p[0], p[1], p[3], c))
    log(f"Aggiornamento {os.path.basename(csv_p)} ({tm}): {len(tasks)} task...")
    fo = open(csv_p, "a", newline="", encoding="utf-8-sig")
    w = csv.writer(fo, delimiter=";")
    if not fe:
        w.writerow(["Provincia","Comune","Livello","Zona","Key","Contratto","Mese","Prezzo_m2"] if is_z else ["Provincia","Comune","Key","Contratto","Mese","Prezzo_m2"])
    added = 0
    def fetch(it):
        k = it[4] if is_z else it[2]
        c = it[5] if is_z else it[3]
        d = api_get(f"/market/price_history?location={k}&contract={c}")
        if isinstance(d, dict) and d.get("series"):
            last = d["series"][-1]
            m, pr = last.get("month"), last.get("average_per_m2")
            if m and (k, c, m) not in presenti:
                return [it[0], it[1], it[2], it[3], k, c, m, pr] if is_z else [it[0], it[1], k, c, m, pr]
        return None
    with ThreadPoolExecutor(max_workers=20) as ex:
        for idx, fut in enumerate(as_completed([ex.submit(fetch, t) for t in tasks]), 1):
            row = fut.result()
            if row:
                with lock:
                    w.writerow(row)
                    added += 1
            if idx % 1000 == 0:
                fo.flush()
                log(f"   Avanzamento: {idx}/{len(tasks)} (+{added})")
    fo.close()
    log(f"   -> Aggiunte {added} nuove righe per {tm}.")
    compress_csv(csv_p)

if __name__ == "__main__":
    proc = None
    try:
        proc = start_scraper_server()
        process_new_cities()
        d = api_get("/market/price_history?location=city:6737&contract=sale")
        lm = d["series"][-1].get("month") if isinstance(d, dict) and d.get("series") else None
        log(f"Ultimo mese su Immobiliare.it: {lm}")
        if lm:
            update_latest(COMUNI_FILE, CSV_COMUNI, lm, False)
            update_latest(ZONE_FILE, CSV_ZONE, lm, True)
    finally:
        if proc: proc.terminate()
