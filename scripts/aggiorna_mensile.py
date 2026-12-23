import os, sys, time, json, csv, gzip, shutil, socket, subprocess, threading, http.client
from concurrent.futures import ThreadPoolExecutor, as_completed

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, 'data')
ENGINE_DIR = os.path.join(BASE_DIR, 'scraper_engine')

COMUNI_FILE = os.path.join(DATA_DIR, 'tutti_i_comuni_immobiliare.txt')
ZONE_FILE = os.path.join(DATA_DIR, 'tutte_le_zone_immobiliare.txt')
CSV_COMUNI = os.path.join(DATA_DIR, 'storico_prezzi_italia.csv')
CSV_ZONE = os.path.join(DATA_DIR, 'storico_prezzi_zone_italia.csv')

tls = threading.local()
lock = threading.Lock()

def is_port_open(host='127.0.0.1', port=8000):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        return s.connect_ex((host, port)) == 0

def start_scraper_server():
    if is_port_open(): return None
    run_script = os.path.join(ENGINE_DIR, 'run.py')
    proc = subprocess.Popen([sys.executable, run_script], cwd=ENGINE_DIR, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(30):
        if is_port_open(): return proc
        time.sleep(1)
    proc.terminate()
    raise RuntimeError('Timeout avvio server API')

def get_conn():
    if not hasattr(tls, 'conn'):
        tls.conn = http.client.HTTPConnection('127.0.0.1', 8000, timeout=15)
    return tls.conn

def api_get(path):
    for _ in range(2):
        try:
            conn = get_conn()
            conn.request('GET', path)
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status == 200: return json.loads(raw.decode('utf-8'))
            return None
        except Exception:
            tls.conn = http.client.HTTPConnection('127.0.0.1', 8000, timeout=15)
    return None

def check_new_cities():
    found = {}
    if os.path.exists(COMUNI_FILE):
        with open(COMUNI_FILE, encoding='utf-8') as f:
            for line in f:
                parts = [x.strip() for x in line.split('|')]
                if len(parts) == 4: found[parts[3]] = tuple(parts)
    initial_count = len(found)
    ids_to_check = [i for i in range(2002530, 2002651) if f'city:{i}' not in found]
    def check_id(i):
        key = f'city:{i}'
        data = api_get(f'/locations/zones?location={key}')
        if isinstance(data, dict) and isinstance(data.get('place'), dict):
            place = data['place']
            cname = place.get('name')
            if cname:
                cslug = place.get('slug') or cname.lower().replace(' ', '-')
                parents = place.get('parents', [])
                prov = next((p.get('name') for p in parents if p.get('type') == 'province'), 'Altro')
                country = next((p.get('id') for p in parents if p.get('type') == 'country'), 'IT')
                if country == 'IT': return (prov, cname, cslug, key)
        return None
    with ThreadPoolExecutor(max_workers=10) as ex:
        for res in ex.map(check_id, ids_to_check):
            if res: found[res[3]] = res
    if len(found) > initial_count:
        with open(COMUNI_FILE, 'w', encoding='utf-8') as f:
            for prov, cname, cslug, cid in sorted(found.values(), key=lambda x: (x[0], x[1])):
                f.write(f'{prov} | {cname} | {cslug} | {cid}\n')

def update_csv_history(source_file, csv_path, is_zone=False):
    if not os.path.exists(source_file): return
    gz_path = csv_path + '.gz'
    if not os.path.exists(csv_path) and os.path.exists(gz_path):
        with gzip.open(gz_path, 'rb') as f_in, open(csv_path, 'wb') as f_out:
            shutil.copyfileobj(f_in, f_out)
    existing = set()
    file_exists = os.path.exists(csv_path)
    if file_exists:
        with open(csv_path, encoding='utf-8-sig') as f:
            reader = csv.reader(f, delimiter=';')
            next(reader, None)
            for row in reader:
                if is_zone and len(row) >= 7: existing.add((row[4], row[5], row[6]))
                elif not is_zone and len(row) >= 5: existing.add((row[2], row[3], row[4]))
    tasks = []
    with open(source_file, encoding='utf-8') as f:
        for line in f:
            parts = [x.strip() for x in line.split('|')]
            if is_zone and len(parts) == 5:
                for c in ('sale', 'rent'): tasks.append((parts[0], parts[1], parts[2], parts[3], parts[4], c))
            elif not is_zone and len(parts) == 4:
                for c in ('sale', 'rent'): tasks.append((parts[0], parts[1], parts[3], c))
    f_out = open(csv_path, 'a', newline='', encoding='utf-8-sig')
    writer = csv.writer(f_out, delimiter=';')
    if not file_exists:
        writer.writerow(['Provincia', 'Comune', 'Livello', 'Zona', 'Key', 'Contratto', 'Mese', 'Prezzo_m2'] if is_zone else ['Provincia', 'Comune', 'Key', 'Contratto', 'Mese', 'Prezzo_m2'])
    def fetch_task(item):
        key = item[4] if is_zone else item[2]
        contract = item[5] if is_zone else item[3]
        data = api_get(f'/market/price_history?location={key}&contract={contract}')
        rows = []
        if isinstance(data, dict):
            for s in data.get('series', []):
                month = s.get('month')
                if month and (key, contract, month) not in existing:
                    rows.append([item[0], item[1], item[2], item[3], key, contract, month, s.get('average_per_m2')] if is_zone else [item[0], item[1], key, contract, month, s.get('average_per_m2')])
        return rows
    with ThreadPoolExecutor(max_workers=8) as ex:
        for idx, fut in enumerate(as_completed([ex.submit(fetch_task, t) for t in tasks]), 1):
            rows = fut.result()
            if rows:
                with lock: writer.writerows(rows)
            if idx % 500 == 0: f_out.flush()
    f_out.close()
    if os.path.exists(csv_path):
        with open(csv_path, 'rb') as f_in, gzip.open(gz_path, 'wb') as f_out:
            shutil.copyfileobj(f_in, f_out)
        os.remove(csv_path)

if __name__ == '__main__':
    proc = None
    try:
        proc = start_scraper_server()
        check_new_cities()
        update_csv_history(COMUNI_FILE, CSV_COMUNI, is_zone=False)
        update_csv_history(ZONE_FILE, CSV_ZONE, is_zone=True)
    finally:
        if proc: proc.terminate()
