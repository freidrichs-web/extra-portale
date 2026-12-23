import csv
import http.client
import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.parse
from datetime import date

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "immobiliare")
COMUNI_FILE = os.path.join(DATA_DIR, "tutti_i_comuni_immobiliare.txt")
ZONE_FILE = os.path.join(DATA_DIR, "tutte_le_zone_immobiliare.txt")
STATE_FILE = os.path.join(DATA_DIR, ".stato_italia.txt")
RUN_IDS_FILE = os.path.join(DATA_DIR, ".id_giro_corrente.txt")

CONTRATTI = ("sale", "rent")
CATEGORIE = ("residential", "land", "garages", "shops", "offices", "warehouses", "buildings")
OGGI = date.today().isoformat()
START_TIME = time.time()
MAX_RUNTIME_SEC = 5 * 3600 + 15 * 60

REGIONI = [
    ("Abruzzo", "region:abr"), ("Basilicata", "region:bas"), ("Calabria", "region:cal"),
    ("Campania", "region:cam"), ("Emilia-Romagna", "region:emr"), ("Friuli-Venezia Giulia", "region:fvg"),
    ("Lazio", "region:laz"), ("Liguria", "region:lig"), ("Lombardia", "region:lom"),
    ("Marche", "region:mar"), ("Molise", "region:mol"), ("Piemonte", "region:pie"),
    ("Puglia", "region:pug"), ("Sardegna", "region:sar"), ("Sicilia", "region:sic"),
    ("Toscana", "region:tos"), ("Trentino-Alto Adige", "region:taa"), ("Umbria", "region:umb"),
    ("Valle d'Aosta", "region:vda"), ("Veneto", "region:ven")
]

TARGET_AREA = os.environ.get("TARGET_AREA", "").strip()
if TARGET_AREA:
    match_reg = [r for r in REGIONI if r[0].lower() == TARGET_AREA.lower() or r[1].lower() == TARGET_AREA.lower()]
    if match_reg:
        REGIONI = match_reg
    else:
        city_key = None
        if os.path.exists(COMUNI_FILE):
            with open(COMUNI_FILE, encoding="utf-8") as f:
                for line in f:
                    p = [x.strip() for x in line.split("|")]
                    if len(p) == 4 and p[1].lower() == TARGET_AREA.lower():
                        city_key = p[3]
                        break
        REGIONI = [(TARGET_AREA, city_key or TARGET_AREA)]


HEADER = [
    "ID", "Contratto", "Categoria", "Tipologia", "Titolo", "Prezzo_EUR", "Storico_Prezzi",
    "Superficie_m2", "Locali", "Camere", "Bagni", "Piano", "Condizioni", "Regione",
    "Provincia", "Comune", "Macrozona", "Microzona", "Via", "Civico", "Latitudine",
    "Longitudine", "Telefoni", "Link", "Foto", "Stato", "Primo_Avvistamento", "Ultimo_Avvistamento"
]

conn = None


def safe_name(s):
    return re.sub(r'[\\/*?:"<>|]', "_", (s or "Altro").strip()) or "Altro"


def start_api_server():
    server_script = os.path.join(BASE_DIR, "scraper_engine", "run.py")
    if not os.path.exists(server_script):
        return None
    proc = subprocess.Popen(
        [sys.executable, server_script],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(30):
        try:
            c = http.client.HTTPConnection("127.0.0.1", 8000, timeout=2)
            c.request("GET", "/locations/autocomplete?query=Roma&limit=1")
            if c.getresponse().status == 200:
                print("Server API pronto!", flush=True)
                return proc
        except Exception:
            time.sleep(1)
    return proc
def api_get(path):
    global conn
    time.sleep(random.uniform(1.8, 3.5))
    for _ in range(2):
        try:
            if conn is None:
                conn = http.client.HTTPConnection("127.0.0.1", 8000, timeout=15)
            conn.request("GET", path)
            resp = conn.getresponse()
            raw = resp.read()
            data = json.loads(raw.decode("utf-8"))
            if resp.status == 200 and isinstance(data, dict):
                return data, False
            if "blocked" in str(data).lower() or resp.status in (403, 502):
                return None, True
        except Exception:
            conn = None
    return None, False


def load_lookups():
    cities_by_prov = {}
    if os.path.exists(COMUNI_FILE):
        with open(COMUNI_FILE, encoding="utf-8") as f:
            for line in f:
                p = [x.strip() for x in line.split("|")]
                if len(p) == 4:
                    cities_by_prov.setdefault(p[0], []).append((p[1], p[3]))

    zones_by_city = {}
    if os.path.exists(ZONE_FILE):
        with open(ZONE_FILE, encoding="utf-8") as f:
            for line in f:
                p = [x.strip() for x in line.split("|")]
                if len(p) == 5:
                    zones_by_city.setdefault(p[4].split("/")[0], []).append((p[3], p[4]))

    return cities_by_prov, zones_by_city


def save_results_grouped(results, run_ids, f_run):
    grouped = {}
    for it in results:
        aid = str(it.get("id", ""))
        if not aid:
            continue
        if aid not in run_ids:
            run_ids.add(aid)
            f_run.write(aid + "\n")
            f_run.flush()
        loc = it.get("location") or {}
        path = os.path.join(
            DATA_DIR,
            safe_name(loc.get("region")),
            safe_name(loc.get("province")),
            safe_name(loc.get("city")) + ".csv",
        )
        grouped.setdefault(path, []).append(it)

    nuovi = 0
    for path, items in grouped.items():
        os.makedirs(os.path.dirname(path), exist_ok=True)
        local_db = {}
        if os.path.exists(path):
            with open(path, encoding="utf-8-sig") as f:
                rd = csv.reader(f, delimiter=";")
                next(rd, None)
                for r in rd:
                    if r:
                        while len(r) < len(HEADER):
                            r.append("")
                        local_db[str(r[0])] = r[:len(HEADER)]

        for it in items:
            aid = str(it.get("id"))
            loc = it.get("location") or {}
            pr = it.get("price") or {}
            fl = it.get("floor") or {}
            ag = it.get("agent") or {}
            ph = ", ".join(x.get("number", "") for x in (ag.get("phones") or []) if isinstance(x, dict))
            new_p = str(pr.get("amount") or "")

            if aid in local_db:
                old_p = str(local_db[aid][5] or "")
                hist = str(local_db[aid][6] or old_p)
                if new_p and old_p and new_p != old_p:
                    hist = f"{hist} -> {new_p} ({OGGI})"
                primo = local_db[aid][26] or OGGI
            else:
                nuovi += 1
                hist = new_p
                primo = OGGI

            local_db[aid] = [
                aid, it.get("contract"), it.get("category"), it.get("property_type"),
                it.get("title"), new_p, hist, it.get("surface_m2"), it.get("rooms"),
                it.get("bedrooms"), it.get("bathrooms"), fl.get("label"), it.get("condition"),
                loc.get("region"), loc.get("province"), loc.get("city"), loc.get("macrozone"),
                loc.get("microzone"), loc.get("address"), loc.get("street_number"),
                loc.get("latitude"), loc.get("longitude"), ph, it.get("link"),
                it.get("photo"), "Attivo", primo, OGGI
            ]

        with open(path, "w", newline="", encoding="utf-8-sig") as fo:
            w = csv.writer(fo, delimiter=";")
            w.writerow(HEADER)
            w.writerows(local_db.values())

    return nuovi
def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    server_proc = start_api_server()
    cities_by_prov, zones_by_city = load_lookups()

    done_nodes = set(l.strip() for l in open(STATE_FILE, encoding="utf-8")) if os.path.exists(STATE_FILE) else set()
    f_state = open(STATE_FILE, "a", encoding="utf-8")

    run_ids = set(l.strip() for l in open(RUN_IDS_FILE, encoding="utf-8")) if os.path.exists(RUN_IDS_FILE) else set()
    f_run = open(RUN_IDS_FILE, "a", encoding="utf-8")

    interrupted = False

    def scrape_node(label, loc_key, contr, cat, level="region"):
        nonlocal interrupted
        if time.time() - START_TIME > MAX_RUNTIME_SEC:
            interrupted = True
            return 0

        node_id = f"{loc_key}|{contr}|{cat}"
        if node_id in done_nodes:
            return 0

        q1 = f"/properties/search?location={urllib.parse.quote(loc_key)}&contract={contr}&category={cat}&private_only=true&exclude_auctions=true&page=1"
        d1, blk = api_get(q1)
        if blk:
            print("PAUSA ANTI-BOT: salvataggio progressi parziali e chiusura pulita.", flush=True)
            interrupted = True
            return 0

        if not d1 or not d1.get("results"):
            f_state.write(node_id + "\n")
            f_state.flush()
            done_nodes.add(node_id)
            return 0

        tp = d1.get("total_pages") or 1
        if tp >= 80:
            sub = 0
            if level == "region" and d1.get("zones"):
                sub = sum(scrape_node(z["name"], (z.get("key") or z["name"]), contr, cat, "province") for z in d1["zones"])
            elif level == "province" and label in cities_by_prov:
                sub = sum(scrape_node(cn, ck, contr, cat, "city") for cn, ck in cities_by_prov[label])
            elif level == "city" and loc_key in zones_by_city:
                sub = sum(scrape_node(zn, zk, contr, cat, "zone") for zn, zk in zones_by_city[loc_key])

            if interrupted:
                return sub
            if sub > 0:
                f_state.write(node_id + "\n")
                f_state.flush()
                done_nodes.add(node_id)
                return sub

        n_new = save_results_grouped(d1["results"], run_ids, f_run)
        for pg in range(2, min(tp, 80) + 1):
            if time.time() - START_TIME > MAX_RUNTIME_SEC:
                interrupted = True
                return n_new
            qp = f"/properties/search?location={urllib.parse.quote(loc_key)}&contract={contr}&category={cat}&private_only=true&exclude_auctions=true&page={pg}"
            dp, blk = api_get(qp)
            if blk:
                print("PAUSA ANTI-BOT: salvataggio progressi parziali e chiusura pulita.", flush=True)
                interrupted = True
                return n_new
            if dp and dp.get("results"):
                n_new += save_results_grouped(dp["results"], run_ids, f_run)

        f_state.write(node_id + "\n")
        f_state.flush()
        done_nodes.add(node_id)
        return n_new

    try:
        print(f"Avvio aggiornamento annunci privati su {REGIONI} (già visti nel ciclo: {len(run_ids)})...", flush=True)
        for rname, rkey in REGIONI:
            for co in CONTRATTI:
                for ca in CATEGORIE:
                    if interrupted:
                        break
                    n = scrape_node(rname, rkey, co, ca, "region")
                    print(f"{rname} ({rkey}) [{co}/{ca}]: +{n} nuovi annunci", flush=True)
                if interrupted:
                    break
            if interrupted:
                break
    
    try:
        print(f"Avvio aggiornamento annunci privati (già visti nel ciclo: {len(run_ids)})...", flush=True)
        for rname, rkey in REGIONI:
            for co in CONTRATTI:
                for ca in CATEGORIE:
                    if interrupted:
                        break
                    n = scrape_node(rname, rkey, co, ca, "region")
                    if n > 0:
                        print(f"{rname} [{co}/{ca}]: +{n} nuovi annunci", flush=True)
                if interrupted:
                    break
            if interrupted:
                break

        f_state.close()
        f_run.close()

        if not interrupted:
            rimossi = 0
            for root, _, files in os.walk(DATA_DIR):
                for fn in files:
                    if not fn.endswith(".csv"):
                        continue
                    fp = os.path.join(root, fn)
                    with open(fp, encoding="utf-8-sig") as f:
                        rows = list(csv.reader(f, delimiter=";"))
                    changed = False
                    for r in rows[1:]:
                        if len(r) > 25 and r[0] not in run_ids and r[25] == "Attivo":
                            r[25] = f"Rimosso ({OGGI})"
                            rimossi += 1
                            changed = True
                    if changed:
                        with open(fp, "w", newline="", encoding="utf-8-sig") as fo:
                            w = csv.writer(fo, delimiter=";")
                            w.writerows(rows)

            if os.path.exists(STATE_FILE):
                os.remove(STATE_FILE)
            if os.path.exists(RUN_IDS_FILE):
                os.remove(RUN_IDS_FILE)
            print(f"GIRO COMPLETO TERMINATO! Attivi: {len(run_ids)} | Nuovi rimossi: {rimossi}", flush=True)
        else:
            print("Sessione salvata a metà ciclo: riprenderà automaticamente alla prossima esecuzione.", flush=True)
    finally:
        if server_proc:
            server_proc.terminate()


if __name__ == "__main__":
    main()

