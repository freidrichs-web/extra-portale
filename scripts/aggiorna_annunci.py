import csv
import http.client
import json
import os
import random
import re
import subprocess
import sys
import time
import unicodedata
import urllib.parse
from datetime import date

from traduzioni import traduci_riga
from aggiorna_mensile import REGIONE_DI   # provincia -> regione

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "immobiliare")
COMUNI_FILE = os.path.join(DATA_DIR, "tutti_i_comuni_immobiliare.txt")
ZONE_FILE = os.path.join(DATA_DIR, "tutte_le_zone_immobiliare.txt")
# annunci: immobiliare/Annunci/<regione>/<provincia>/<comune>.csv (i file di stato restano in immobiliare/)
ANNUNCI_DIR = os.path.join(DATA_DIR, "Annunci")

CONTRATTI = ("sale", "rent", "auction")
CATEGORIE = ("residential", "new_builds", "land", "garages", "shops", "offices", "warehouses", "buildings", "storage")
OGGI = date.today().isoformat()
START_TIME = time.time()
MAX_RUNTIME_SEC = 5 * 3600 + 15 * 60

REGIONI = [
    ("Abruzzo", "Abruzzo"), ("Basilicata", "Basilicata"), ("Calabria", "Calabria"),
    ("Campania", "Campania"), ("Emilia-Romagna", "Emilia-Romagna"), ("Friuli-Venezia Giulia", "Friuli-Venezia Giulia"),
    ("Lazio", "Lazio"), ("Liguria", "Liguria"), ("Lombardia", "Lombardia"),
    ("Marche", "Marche"), ("Molise", "Molise"), ("Piemonte", "Piemonte"),
    ("Puglia", "Puglia"), ("Sardegna", "Sardegna"), ("Sicilia", "Sicilia"),
    ("Toscana", "Toscana"), ("Trentino-Alto Adige", "Trentino-Alto Adige"), ("Umbria", "Umbria"),
    ("Valle d'Aosta", "Valle d'Aosta"), ("Veneto", "Veneto")
]

def safe_name(s):
    return re.sub(r'[\\/*?:"<>|]', "_", (s or "Altro").strip()) or "Altro"

TARGET_AREA = os.environ.get("TARGET_AREA", "").strip()
SUFFIX = f"_{safe_name(TARGET_AREA)}" if TARGET_AREA else ""
STATE_FILE = os.path.join(DATA_DIR, f".stato{SUFFIX}.txt")
RUN_IDS_FILE = os.path.join(DATA_DIR, f".id_giro{SUFFIX}.txt")

match_reg = []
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
    "Longitudine", "Telefoni", "Link", "Foto", "Stato", "Primo_Avvistamento", "Ultimo_Avvistamento",
    "Proprieta", "A_reddito", "Lusso", "Inserzionista", "Nome_inserzionista"
]
COL = {h: i for i, h in enumerate(HEADER)}

# Ricerche in più sulle vendite: chi compare in una di queste riceve il valore nella sua colonna.
# Proprieta vuota = intera proprietà (l'annuncio non è uscito in nessuna ricerca per tipo di proprietà).
RICERCHE_SPECIALI = [
    ("ownership=bare", "Proprieta", "Nuda proprietà"),
    ("ownership=usufruct", "Proprieta", "Usufrutto"),
    ("ownership=partial", "Proprieta", "Parziale proprietà"),
    ("ownership=fractional", "Proprieta", "Multiproprietà"),
    ("ownership=land_lease", "Proprieta", "Diritto di superficie"),
    ("investment=true", "A_reddito", "Sì"),
    ("luxury=true", "Lusso", "Sì"),
]

conn = None
req_count = 0

# ---- motore e proxy -------------------------------------------------------------------
# Come in notizie-portale (proxy_it.py): proxy pubblici italiani, prima quello che ha già funzionato.
# Si passa a un altro proxy solo se quello in uso non arriva al sito (errore di rete); un rifiuto del
# sito (anti-bot, 403, 429) non si aggira cambiando proxy: il giro si ferma e riprende la notte dopo.
# Con il secret IMMOBILIARE_IT_PROXY impostato si usa solo quello.
import proxy_it

SERVER_SCRIPT = os.path.join(BASE_DIR, "scraper_engine", "run.py")
PROXY_FISSO = (os.environ.get("IMMOBILIARE_IT_PROXY") or "").strip() or None
MAX_PROXY_ALL_AVVIO = 20      # proxy da provare prima di passare alla lettura diretta
MAX_CAMBI_PROXY = 10          # cambi di proxy durante il giro, se quello in uso si spegne
server_proc = None
proxy_in_uso = None
cambi_proxy = 0


def _chiedi(path, timeout=60):
    c = http.client.HTTPConnection("127.0.0.1", 8000, timeout=timeout)
    c.request("GET", path)
    r = c.getresponse()
    raw = r.read()
    try:
        return r.status, json.loads(raw.decode("utf-8"))
    except ValueError:
        return r.status, {"error": raw[:200].decode("utf-8", "replace")}


def _ferma_motore():
    global server_proc, conn
    conn = None
    if server_proc:
        server_proc.terminate()
        try:
            server_proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            server_proc.kill()
        server_proc = None


def _avvia_motore(proxy):
    """Avvia il motore con il proxy dato (None = connessione diretta) e aspetta che risponda."""
    global server_proc, proxy_in_uso
    _ferma_motore()
    env = dict(os.environ)
    if proxy:
        env["IMMOBILIARE_IT_PROXY"] = proxy
    else:
        env.pop("IMMOBILIARE_IT_PROXY", None)
    server_proc = subprocess.Popen([sys.executable, SERVER_SCRIPT], env=env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    proxy_in_uso = proxy
    for _ in range(40):
        try:
            if _chiedi("/health", timeout=3)[0] == 200:
                return True
        except Exception:
            time.sleep(1)
    _ferma_motore()
    print("ERRORE: il server API dello scraper non è partito, nessun aggiornamento.", flush=True)
    sys.exit(1)


def _rifiuto(status, data):
    """True se è il sito a rifiutare (anti-bot, 403, 429, motore in pausa), non il proxy a non arrivarci."""
    msg = str(data).lower()
    if "request failed" in msg:       # errore di rete (proxy spento, timeout): non è il sito che rifiuta
        return False
    # solo i codici HTTP veri: "after 4291 ms" in un errore di curl non è un 429
    return status == 503 or "blocked" in msg or "anti-bot" in msg or re.search(r"\bhttp (403|429)\b", msg) is not None


def _scegli_proxy(max_proxy):
    """Avvia il motore con il primo proxy che porta a immobiliare.it. Restituisce False se il sito rifiuta."""
    for p in proxy_it.candidati(max_proxy):
        _avvia_motore(p)
        try:
            st, d = _chiedi("/locations/autocomplete?query=Roma&limit=1", timeout=60)
        except Exception as e:
            st, d = 0, {"error": f"request failed: {e}"}
        if st == 200:
            proxy_it._stato["buono"] = p
            print(f"Uso il proxy {p}", flush=True)
            return True
        if _rifiuto(st, d):
            print(f"immobiliare.it rifiuta anche tramite proxy ({str(d)[:120]}): non provo altri proxy.", flush=True)
            proxy_it.scarta(p)
            return False
        proxy_it.scarta(p)      # proxy spento o lento
    return None                 # nessun proxy arriva al sito


def start_api_server():
    """Si parte con la connessione diretta. I proxy pubblici sono solo una riserva per quando la diretta
    non arriva al sito (errore di rete); se il sito rifiuta (anti-bot) ci si ferma: niente proxy per aggirarlo."""
    if not os.path.exists(SERVER_SCRIPT):
        print("ERRORE: scraper_engine/run.py non trovato, nessun aggiornamento.", flush=True)
        sys.exit(1)
    if PROXY_FISSO:
        _avvia_motore(PROXY_FISSO)
        print("Server API pronto (proxy dal secret IMMOBILIARE_IT_PROXY)!", flush=True)
        return
    _avvia_motore(None)
    try:
        st, d = _chiedi("/locations/autocomplete?query=Roma&limit=1", timeout=60)
    except Exception as e:
        st, d = 0, {"error": f"request failed: {e}"}
    if st == 200:
        print("Server API pronto (connessione diretta)!", flush=True)
        return
    if _rifiuto(st, d):
        print(f"immobiliare.it rifiuta le richieste ({str(d)[:120]}): nessun aggiornamento, si riprova al prossimo giro.", flush=True)
        _ferma_motore()
        sys.exit(0)
    print(f"La connessione diretta non arriva al sito ({str(d)[:120]}): provo i proxy pubblici come riserva.", flush=True)
    esito = _scegli_proxy(MAX_PROXY_ALL_AVVIO)
    if esito:
        print("Server API pronto!", flush=True)
        return
    _ferma_motore()
    print("Nessun proxy arriva al sito" + (" (il sito rifiuta)" if esito is False else "") +
          ": nessun aggiornamento, si riprova al prossimo giro.", flush=True)
    sys.exit(0)


def _cambia_proxy():
    """Errore di rete durante il giro: dalla diretta si passa a un proxy pubblico, da un proxy spento al successivo,
    finiti i proxy si torna alla diretta. Mai dopo un rifiuto del sito (quello ferma il giro in api_get)."""
    global cambi_proxy
    if PROXY_FISSO or cambi_proxy >= MAX_CAMBI_PROXY:
        return False
    cambi_proxy += 1
    if proxy_in_uso:
        proxy_it.scarta(proxy_in_uso)
        print(f"Il proxy {proxy_in_uso} non risponde più ({cambi_proxy}/{MAX_CAMBI_PROXY}).", flush=True)
    else:
        print(f"Connessione diretta: errore di rete, provo un proxy pubblico ({cambi_proxy}/{MAX_CAMBI_PROXY}).", flush=True)
    esito = _scegli_proxy(MAX_PROXY_ALL_AVVIO)
    if esito:
        return True
    if esito is False:
        return False                     # il sito rifiuta: ci si ferma
    print("Nessun proxy utilizzabile: torno alla connessione diretta.", flush=True)
    _avvia_motore(None)
    return True


def api_get(path):
    global conn, req_count
    req_count += 1
    if req_count % 40 == 0:
        print("Pausa naturale di 35 secondi ogni 40 pagine...", flush=True)
        time.sleep(35)
    else:
        time.sleep(random.uniform(5.0, 9.0))
    for tentativo in range(3):
        try:
            if conn is None:
                conn = http.client.HTTPConnection("127.0.0.1", 8000, timeout=90)
            conn.request("GET", path)
            resp = conn.getresponse()
            raw = resp.read()
            data = json.loads(raw.decode("utf-8"))
            if resp.status == 200 and isinstance(data, dict):
                return data, False
            print(f"DEBUG HTTP {resp.status} su {path}: {str(data)[:200]}", flush=True)
            if resp.status in (400, 404):
                # luogo che il sito non conosce o combinazione che non accetta (es. affitto + new_builds):
                # si salta come una ricerca vuota (non è un errore di rete né un blocco)
                return {"results": [], "richiesta_non_valida": True}, False
            if _rifiuto(resp.status, data):
                return None, True
            # errore di rete del motore (proxy spento, timeout): si cambia proxy e si riprova
            if resp.status == 502 and _cambia_proxy():
                continue
        except Exception as e:
            print(f"DEBUG ERRORE su {path}: {e}", flush=True)
            conn = None
            if tentativo and _cambia_proxy():
                continue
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

# Con una regione della lista i file vanno sempre nella sua cartella: il workflow salva solo
# immobiliare/<regione>/ e il controllo dei rimossi guarda solo lì.
REGION_FOLDER = safe_name(REGIONI[0][0]) if match_reg else None

def _fold(t):
    t = unicodedata.normalize("NFKD", str(t or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).casefold()
    return " ".join(re.sub(r"[^0-9a-z]+", " ", t).split())

def chiave_regione(nome):
    """Il nome di una regione -> la sua chiave region:<id>, chiesta all'autocomplete del motore.
    Cercando per nome il motore preferisce un comune omonimo alla regione ("Molise" e' anche un
    comune in provincia di Campobasso): con il nome il giro guardava solo quel comune e segnava
    come rimossi gli annunci del resto della regione."""
    d, _ = api_get(f"/locations/autocomplete?query={urllib.parse.quote(nome)}&limit=20")
    for r in (d or {}).get("results") or []:
        if r.get("type") == "region" and r.get("id") and _fold(nome) in {_fold(r.get("name")), _fold((r.get("slug") or "").replace("_", " "))}:
            return f"region:{r['id']}"
    return None

_chiavi_provincia = {}

def chiave_provincia(nome, chiave_reg):
    """Nome di una provincia (come in tutti_i_comuni_immobiliare.txt) -> region:<id>/province:<id>.
    Per nome il motore preferisce il comune omonimo ("Salerno" città, non la provincia)."""
    if nome in _chiavi_provincia:
        return _chiavi_provincia[nome]
    k = None
    d, _ = api_get(f"/locations/autocomplete?query={urllib.parse.quote(nome)}&limit=20")
    for r in (d or {}).get("results") or []:
        if r.get("type") == "province" and r.get("id") and _fold(nome) in {_fold(r.get("name")), _fold((r.get("slug") or "").replace("_", " "))}:
            reg = next((x.get("id") for x in r.get("parents") or [] if x.get("type") == "region"), None) \
                or chiave_reg.split(":", 1)[-1]
            k = f"region:{reg}/province:{r['id']}"
            break
    _chiavi_provincia[nome] = k
    return k

def stessa_regione(nome_api, nome_job):
    """'Friuli Venezia Giulia' = 'Friuli-Venezia Giulia', "Valle d'Aosta/Vallée d'Aoste" = "Valle d'Aosta" """
    a, b = _fold(str(nome_api or "").split("/")[0]), _fold(nome_job)
    return bool(a) and (a == b or a.startswith(b) or b.startswith(a))

scartati_altre_regioni = 0

def inserzionista(it):
    """Privato / Costruttore / Agenzia dal campo agency dei risultati (vuoto = privato).
    Il filtro private_only del sito (noAgenzie) esclude le agenzie ma non le imprese edili."""
    ag = it.get("agency") or {}
    if not ag or not (ag.get("name") or ag.get("id") or ag.get("link")):
        return "Costruttore" if it.get("is_project") else "Privato", ""
    testo = " ".join(str(ag.get(k) or "") for k in ("type", "label", "link")).lower()
    if any(w in testo for w in ("imprese-edili", "impresa", "costrutt", "builder", "construction", "edil")) or it.get("is_project"):
        return "Costruttore", ag.get("name") or ""
    return "Agenzia", ag.get("name") or ""

def save_results_grouped(results, run_ids, f_run, tag=None):
    global scartati_altre_regioni
    grouped = {}
    for it in results:
        aid = str(it.get("id", ""))
        if not aid:
            continue
        # le ricerche per zona possono sconfinare (es. "Parco Nazionale d'Abruzzo" dal Molise):
        # un annuncio di un'altra regione lo salva il job di quella regione, non questo
        if REGION_FOLDER and not stessa_regione((it.get("location") or {}).get("region"), REGIONI[0][0]):
            scartati_altre_regioni += 1
            continue
        if aid not in run_ids:
            run_ids.add(aid)
            f_run.write(aid + "\n")
            f_run.flush()
        loc = it.get("location") or {}
        path = os.path.join(
            ANNUNCI_DIR,
            REGION_FOLDER or safe_name(loc.get("region")),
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
                        # anche le righe vecchie passano dalla traduzione (file salvati in inglese)
                        local_db[str(r[0])] = traduci_riga(r[:len(HEADER)], COL)

        for it in items:
            aid = str(it.get("id"))
            loc = it.get("location") or {}
            pr = it.get("price") or {}
            fl = it.get("floor") or {}
            ag = it.get("agent") or {}
            ph = ", ".join(x.get("number", "") for x in (ag.get("phones") or []) if isinstance(x, dict))
            new_p = str(pr.get("amount") or "")

            vecchio = local_db.get(aid)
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
                it.get("photo"), "Attivo", primo, OGGI,
                # le colonne delle ricerche speciali restano quelle già trovate
                *(vecchio[COL[c]] if vecchio else "" for c in ("Proprieta", "A_reddito", "Lusso")),
                *inserzionista(it),
            ]
            traduci_riga(local_db[aid], COL)   # tipologia, categoria, piano, titolo in italiano
            if tag:
                local_db[aid][COL[tag[0]]] = tag[1]

        with open(path, "w", newline="", encoding="utf-8-sig") as fo:
            w = csv.writer(fo, delimiter=";")
            w.writerow(HEADER)
            w.writerows(local_db.values())

    return nuovi
# Modalità del giro:
#   completo: tutte le pagine (con le suddivisioni), le ricerche speciali e, a fine giro, i rimossi.
#   rapido:   solo i risultati più recenti (sort=newest) finché non ci sono più novità: annunci nuovi e
#             cambi di prezzo in pochi minuti; non segna rimossi e non tocca i file di stato del giro completo.
#   auto:     completo se c'è un giro completo in corso, se la regione non ha ancora dati o se è domenica
#             (inizio del giro settimanale); altrimenti rapido.
MODALITA = (os.environ.get("MODALITA") or "auto").strip().lower()
PAGINE_SENZA_NOVITA = 2      # nel rapido ci si ferma dopo 2 pagine di fila senza novità

def scegli_modalita():
    if MODALITA in ("completo", "rapido"):
        return MODALITA
    in_corso = any(os.path.exists(f) and os.path.getsize(f) > 0 for f in (STATE_FILE, RUN_IDS_FILE))
    cartella = os.path.join(ANNUNCI_DIR, safe_name(REGIONI[0][0])) if match_reg else ANNUNCI_DIR
    ha_dati = os.path.isdir(cartella) and any(f.endswith(".csv") for _, _, fs in os.walk(cartella) for f in fs)
    if in_corso or not ha_dati or date.today().weekday() == 6:
        return "completo"
    return "rapido"

def annunci_noti(rname):
    """ID -> prezzo degli annunci già salvati per la regione (per riconoscere le novità nel giro rapido)."""
    noti = {}
    for root, _, files in os.walk(os.path.join(ANNUNCI_DIR, safe_name(rname))):
        for fn in files:
            if fn.endswith(".csv"):
                with open(os.path.join(root, fn), encoding="utf-8-sig") as f:
                    for r in csv.DictReader(f, delimiter=";"):
                        noti[r.get("ID", "")] = r.get("Prezzo_EUR") or ""
    return noti

def giro_rapido(rname, rkey):
    noti = annunci_noti(rname)
    nessuno = open(os.devnull, "w")
    pagine = nuovi = cambi = 0
    print(f"AGGIORNAMENTO RAPIDO {rname} ({rkey}): {len(noti)} annunci già salvati", flush=True)
    for co in CONTRATTI:
        for ca in CATEGORIE:
            extra = "" if co == "auction" else "&private_only=true&exclude_auctions=true"
            senza = 0
            for pg in range(1, 81):
                if time.time() - START_TIME > MAX_RUNTIME_SEC:
                    print("Tempo finito.", flush=True)
                    return
                d, blk = api_get(f"/properties/search?location={urllib.parse.quote(rkey)}&contract={co}"
                                 f"&category={ca}{extra}&sort=newest&page={pg}")
                if blk:
                    print("PAUSA ANTI-BOT: salvato quello che c'era, si riprova al prossimo giro.", flush=True)
                    return
                if d is None:
                    print(f"ERRORE su {co}/{ca} pagina {pg}: passo alla categoria successiva.", flush=True)
                    break
                res = d.get("results") or []
                if not res:
                    break
                pagine += 1
                novita = 0
                for it in res:
                    aid = str(it.get("id", ""))
                    prezzo = str((it.get("price") or {}).get("amount") or "")
                    if aid not in noti:
                        novita += 1; nuovi += 1
                    elif prezzo and prezzo != noti[aid]:
                        novita += 1; cambi += 1
                    noti[aid] = prezzo or noti.get(aid, "")
                save_results_grouped(res, set(), nessuno)
                senza = 0 if novita else senza + 1
                if senza >= PAGINE_SENZA_NOVITA or pg >= (d.get("total_pages") or 1):
                    break
            print(f"{rname} [{co}/{ca}] rapido: fino a pagina {pg}", flush=True)
    print(f"AGGIORNAMENTO RAPIDO TERMINATO: {pagine} pagine, {nuovi} annunci nuovi, {cambi} cambi di prezzo"
          f" | annunci di altre regioni scartati: {scartati_altre_regioni}", flush=True)

def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    modalita = scegli_modalita()
    print(f"Modalità: {modalita}", flush=True)
    start_api_server()
    cities_by_prov, zones_by_city = load_lookups()

    def province_della_regione(regione):
        return sorted(p for p in cities_by_prov if stessa_regione(REGIONE_DI.get(p), regione))

    completo = modalita == "completo"
    done_nodes = set(l.strip() for l in open(STATE_FILE, encoding="utf-8")) if completo and os.path.exists(STATE_FILE) else set()
    # nel rapido i file di stato del giro completo non si aprono (né si creano)
    f_state = open(STATE_FILE, "a", encoding="utf-8") if completo else open(os.devnull, "w")

    run_ids = set(l.strip() for l in open(RUN_IDS_FILE, encoding="utf-8")) if completo and os.path.exists(RUN_IDS_FILE) else set()
    f_run = open(RUN_IDS_FILE, "a", encoding="utf-8") if completo else open(os.devnull, "w")

    interrupted = False

    def scrape_node(label, loc_key, contr, cat, level="region", speciale=None):
        """speciale: (filtro, colonna, valore) di RICERCHE_SPECIALI, o None per il giro normale"""
        nonlocal interrupted
        if time.time() - START_TIME > MAX_RUNTIME_SEC:
            interrupted = True
            return 0

        node_id = f"{loc_key}|{contr}|{cat}" + (f"|{speciale[0]}" if speciale else "")
        tag = (speciale[1], speciale[2]) if speciale else None
        if node_id in done_nodes:
            return 0

        extra = "" if contr == "auction" else "&private_only=true&exclude_auctions=true"
        if speciale:
            extra += "&" + speciale[0]
        q1 = f"/properties/search?location={urllib.parse.quote(loc_key)}&contract={contr}&category={cat}{extra}&page=1"
        d1, blk = api_get(q1)
        if blk:
            print("PAUSA ANTI-BOT: salvataggio progressi parziali e chiusura pulita.", flush=True)
            interrupted = True
            return 0

        if d1 is None:
            # errore (timeout, 429, risposta non valida): il nodo NON è fatto, si riprova al prossimo giro
            print(f"ERRORE su {node_id}: interrompo per non segnare annunci come rimossi.", flush=True)
            interrupted = True
            return 0
        if not d1.get("results"):
            f_state.write(node_id + "\n")
            f_state.flush()
            done_nodes.add(node_id)
            return 0

        tp = d1.get("total_pages") or 1
        if tp >= 80:
            sub = 0
            if level == "region" and province_della_regione(label):
                # le province dal nostro elenco, ognuna con la sua chiave (le "zone" del sito per una regione
                # sono senza chiave e mescolano province e aree come "Penisola Sorrentina" o "Parco Nazionale")
                for pn in province_della_regione(label):
                    if interrupted:
                        break
                    pk = chiave_provincia(pn, loc_key)
                    if pk:
                        sub += scrape_node(pn, pk, contr, cat, "province", speciale)
                    else:   # provincia non trovata: si va direttamente sui suoi comuni
                        sub += sum(scrape_node(cn, ck, contr, cat, "city", speciale) for cn, ck in cities_by_prov[pn])
            elif level == "province" and label in cities_by_prov:
                sub = sum(scrape_node(cn, ck, contr, cat, "city", speciale) for cn, ck in cities_by_prov[label])
            elif level == "city" and loc_key in zones_by_city:
                sub = sum(scrape_node(zn, zk, contr, cat, "zone", speciale) for zn, zk in zones_by_city[loc_key])

            if interrupted:
                return sub
            if sub > 0:
                f_state.write(node_id + "\n")
                f_state.flush()
                done_nodes.add(node_id)
                return sub

        n_new = save_results_grouped(d1["results"], run_ids, f_run, tag)
        for pg in range(2, min(tp, 80) + 1):
            if time.time() - START_TIME > MAX_RUNTIME_SEC:
                interrupted = True
                return n_new
            qp = f"/properties/search?location={urllib.parse.quote(loc_key)}&contract={contr}&category={cat}{extra}&page={pg}"
            dp, blk = api_get(qp)
            if blk:
                print("PAUSA ANTI-BOT: salvataggio progressi parziali e chiusura pulita.", flush=True)
                interrupted = True
                return n_new
            if dp is None:
                print(f"ERRORE pagina {pg} di {node_id}: interrompo, il nodo si rifà al prossimo giro.", flush=True)
                interrupted = True
                return n_new
            if dp.get("results"):
                n_new += save_results_grouped(dp["results"], run_ids, f_run, tag)

        f_state.write(node_id + "\n")
        f_state.flush()
        done_nodes.add(node_id)
        return n_new

    try:
        if match_reg:
            regioni_chiave = []
            for rname, rkey in REGIONI:
                k = rkey if rkey.startswith("region:") else chiave_regione(rname)
                if not k:
                    # senza chiave non si sa cosa si sta cercando: meglio non toccare niente
                    print(f"ERRORE: chiave della regione {rname} non trovata, nessun aggiornamento.", flush=True)
                    sys.exit(1)
                regioni_chiave.append((rname, k))
            REGIONI[:] = regioni_chiave
        if not completo:
            for rname, rkey in REGIONI:
                giro_rapido(rname, rkey)
            return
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
            # vendite: tipo di proprietà e a reddito in tutte le categorie (terreni compresi: usufrutto,
            # quote e diritto di superficie sono frequenti proprio lì), lusso solo per le case
            for filtro, colonna, valore in RICERCHE_SPECIALI:
                for ca in CATEGORIE:
                    if interrupted or (filtro == "luxury=true" and ca != "residential"):
                        continue
                    n = scrape_node(rname, rkey, "sale", ca, "region", (filtro, colonna, valore))
                    print(f"{rname} ({rkey}) [sale/{ca} {filtro}]: +{n} nuovi annunci", flush=True)
            if interrupted:
                break

        f_state.close()
        f_run.close()

        if not interrupted and (not TARGET_AREA or match_reg):
            rimossi = 0
            scan_dir = os.path.join(ANNUNCI_DIR, safe_name(REGIONI[0][0])) if match_reg else ANNUNCI_DIR
            attivi_prima = 0
            for root, _, files in os.walk(scan_dir):
                for fn in files:
                    if fn.endswith(".csv"):
                        with open(os.path.join(root, fn), encoding="utf-8-sig") as f:
                            attivi_prima += sum(1 for r in csv.reader(f, delimiter=";") if len(r) > 25 and r[25] == "Attivo")
            visti = len(run_ids)
            # se in questo giro si è visto meno della metà degli annunci attivi, è quasi sempre un blocco
            # o un errore del sito, non una vendita in massa: non si segna niente come rimosso
            if attivi_prima >= 20 and visti < attivi_prima * 0.5:
                print(f"ATTENZIONE: visti {visti} annunci su {attivi_prima} attivi: salto la marcatura dei rimossi.", flush=True)
                scan_dir = None
            for root, _, files in (os.walk(scan_dir) if scan_dir else []):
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
            print(f"Annunci di altre regioni scartati: {scartati_altre_regioni}", flush=True)
            print(f"GIRO COMPLETO TERMINATO! Attivi: {len(run_ids)} | Nuovi rimossi: {rimossi}", flush=True)
        else:
            print("Sessione completata per l'area richiesta.", flush=True)
    finally:
        _ferma_motore()

if __name__ == "__main__":
    main()
