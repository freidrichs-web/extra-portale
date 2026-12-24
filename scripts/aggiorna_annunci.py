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
from datetime import date, datetime, timezone

from traduzioni import traduci_riga
from aggiorna_mensile import REGIONE_DI   # provincia -> regione
from campi import civico, data_asta
from pausa import leggi_ora, motivo_pausa, ore_da, testi_blocco

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "immobiliare")
COMUNI_FILE = os.path.join(DATA_DIR, "tutti_i_comuni_immobiliare.txt")
ZONE_FILE = os.path.join(DATA_DIR, "tutte_le_zone_immobiliare.txt")
# annunci: immobiliare/Annunci/<regione>/<provincia>/<comune>.csv (i file di stato restano in immobiliare/)
ANNUNCI_DIR = os.path.join(DATA_DIR, "Annunci")

# Le aste non si leggono più (24/12/2026): quelle già salvate restano come sono e non si segnano come rimosse.
# Per riprenderle basta rimettere "auction" qui.
CONTRATTI = ("sale", "rent")
ASTE = "auction" in CONTRATTI
# senza "new_builds": le nuove costruzioni sono di costruttori e agenzie, e si tengono solo i privati
CATEGORIE = ("residential", "land", "garages", "shops", "offices", "warehouses", "buildings", "storage")

OGGI = date.today().isoformat()
START_TIME = time.time()
MAX_RUNTIME_SEC = 5 * 3600 + 15 * 60     # un job di GitHub dura al massimo 6 ore

# il giro completo va a pezzi: dopo queste richieste si ferma, salva e la volta dopo riprende dalla stessa pagina
PAGINE_MAX = int(os.environ.get("PAGINE_MAX") or 0)     # 0 = senza limite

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
COMPLETO_FILE = os.path.join(DATA_DIR, f".completo{SUFFIX}.txt")   # data dell'ultimo giro completo finito
RAPIDO_FILE = os.path.join(DATA_DIR, f".rapido{SUFFIX}.txt")       # ultimo giro rapido e categorie rimaste a metà
MIRATO_FILE = os.path.join(DATA_DIR, f".mirato{SUFFIX}.txt")       # avanzamento del giro mirato; ultima riga "FATTO|data"
# prima riga del file di stato: un giro iniziato con regole diverse (es. agenzie comprese) si ricomincia
VERSIONE_GIRO = "#v2-solo-privati"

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
    "Proprieta", "A_reddito", "Lusso", "Inserzionista", "Nome_inserzionista",
    "Riscaldamento", "Dotazioni", "Anno_costruzione", "Anno_ristrutturazione",
    "Ascensore", "Box_posto_auto", "Data_asta"
]
COL = {h: i for i, h in enumerate(HEADER)}

# Ricerche in più del giro completo, per quello che nei risultati non è scritto: (filtro, colonna, valore, contratti, categorie).
# Le categorie sono solo quelle dove il sito applica il filtro: altrove lo ignora e ridà tutti gli annunci.
# Proprietà vuota = intera proprietà o non indicata da chi ha pubblicato.
RICERCHE_SPECIALI = [
    ("investment=true", "A_reddito", "Sì", ("sale",), ("residential", "offices")),
] + [
    (f"ownership={k}", "Proprieta", v, ("sale", "auction"), ("residential",))
    for k, v in (("bare", "Nuda proprietà"), ("partial", "Parziale proprietà"), ("usufruct", "Usufrutto"),
                 ("fractional", "Multiproprietà"), ("land_lease", "Diritto di superficie"))
]

conn = None
req_count = 0

# ---- motore e proxy -------------------------------------------------------------------
# Come in notizie-portale (proxy_it.py): proxy pubblici italiani, prima quello che ha già funzionato.
# Si passa a un altro proxy solo se quello in uso non arriva al sito (errore di rete); un rifiuto del
# sito (anti-bot, 403, 429) non si aggira cambiando proxy: il giro si ferma e riprende la notte dopo.
# Con il secret PROXY_ANNUNCI impostato si usa solo quello.
import proxy_it

SERVER_SCRIPT = os.path.join(BASE_DIR, "scraper_engine", "run.py")
PROXY_FISSO = (os.environ.get("PROXY_ANNUNCI") or "").strip() or None
VAR_PROXY = os.environ.get("MOTORE_VAR_PROXY") or "MOTORE_PROXY"     # variabile da cui il motore legge il proxy
MAX_PROXY_ALL_AVVIO = 20      # proxy da provare prima di passare alla lettura diretta
MAX_CAMBI_PROXY = 10          # cambi di proxy durante il giro, se quello in uso si spegne
server_proc = None
proxy_in_uso = None
cambi_proxy = 0


def segna_blocco():
    with open(os.path.join(DATA_DIR, f".blocco{SUFFIX}.txt"), "w", encoding="utf-8") as f:
        f.write(datetime.now(timezone.utc).isoformat(timespec="seconds") + "\n")


def blocco_altrove():
    """Durante il giro: True se nel frattempo il sito ha rifiutato un'altra regione (letto dalla repo dei dati)."""
    def git(*a):
        return subprocess.run(["git", "-C", os.path.join(BASE_DIR, "private_repo"), *a], capture_output=True, text=True,
                              timeout=180, check=True).stdout
    try:
        git("fetch", "-q", "origin", "main")
        nomi = [n for n in git("ls-tree", "--name-only", "-z", "origin/main", "immobiliare/").split("\0") if "/.blocco" in n]
        return motivo_pausa([git("show", f"origin/main:{n}") for n in nomi]) is not None
    except (OSError, subprocess.SubprocessError):
        return False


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
        env[VAR_PROXY] = proxy
    else:
        env.pop(VAR_PROXY, None)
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
    """Avvia il motore con il primo proxy che porta al sito. Restituisce False se il sito rifiuta."""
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
            segna_blocco()
            print(f"Il sito rifiuta anche tramite proxy ({str(d)[:120]}): non provo altri proxy.", flush=True)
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
        print("Server API pronto (proxy dal secret PROXY_ANNUNCI)!", flush=True)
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
        segna_blocco()
        print(f"Il sito rifiuta le richieste ({str(d)[:120]}): nessun aggiornamento, si riprova al prossimo giro.", flush=True)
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
        print("Pausa di 2 minuti ogni 40 pagine...", flush=True)
        time.sleep(120)
    else:
        time.sleep(random.uniform(30.0, 60.0))      # si va piano: un giro completo può durare più giorni
    if req_count % 10 == 0:
        if blocco_altrove():
            print("Il sito ha rifiutato un'altra regione: mi fermo anch'io.", flush=True)
            return None, True
    conn = None     # dopo una pausa così lunga il motore ha già chiuso la connessione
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
                segna_blocco()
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

_PROPRIETA = [
    ("Nuda proprietà", r"nuda\s+propriet|bare\s+(?:ownership|property)|naked\s+(?:ownership|property)"),
    ("Multiproprietà", r"multipropriet|time[\s-]?share"),
    ("Diritto di superficie", r"diritto\s+di\s+superficie|surface\s+rights?"),
    ("Usufrutto", r"(?:vend\w*|cede\w*|cession\w*)\s+(?:del\s+|dell.\s*|l.\s*|di\s+)?usufrutto"),
    ("Parziale proprietà", r"quota\s+(?:indivisa|di\s+propriet|del\s+50|pari\s+a)|undivided\s+(?:share|half)"),
]

def proprieta_da_testo(it):
    """Tipo di proprietà scritto nel titolo o nella descrizione; vuoto = non indicato nel testo."""
    t = " ".join(str(it.get(k) or "") for k in ("title", "caption", "description"))
    for nome, rx in _PROPRIETA:
        for m in re.finditer(rx, t, re.I):
            if not re.search(r"\b(?:no|non|not|senza)\s+(?:\w+\s+){0,2}$", t[max(0, m.start() - 30):m.start()], re.I):
                return nome
    return ""

# Anno o decennio scritto vicino alla parola giusta, nella stessa frase. Un anno preciso resta "1965",
# un decennio ("anni '60", "anni sessanta", "1960s") diventa "1960-1969".
_LETTERE = {"venti": 20, "trenta": 30, "quaranta": 40, "cinquanta": 50, "sessanta": 60, "settanta": 70,
            "ottanta": 80, "novanta": 90, "duemila": 2000}
_NO_UNITA = r"(?!\d|\s*(?:€|euro|m2|mq|m²|sqm|metri))"
_QUANDO = (r"(?:(?:anni|decennio)\s+(?P<lett>" + "|".join(_LETTERE) + r")\b"
           r"|\banni\s*['’‘`]?\s*(?P<dec>[12]\d\d0|\d0)(?:['’]?s)?" + _NO_UNITA +
           r"|(?P<ing>[12]\d\d0)['’]?s\b|(?:the|['’‘])\s*(?P<ing2>\d0)['’]?s\b"
           r"|(?P<anno>[12]\d{3})(?!['’]?s\b)" + _NO_UNITA + ")")
_RX_COSTR = re.compile(r"\b(?:costruit\w+|edificat\w+|anno\s+(?:di\s+)?costruzione|costruzione|risalent\w+|built|constructed|"
                       r"year\s+of\s+construction|construction\s+year|dating\s+(?:back|from))\b(?P<mezzo>[^.;\n\d]{0,30}?)" + _QUANDO, re.I)
_RX_RISTR = re.compile(r"\b(?:ristrutturat\w+|ristrutturazione|rinnovat\w+|renovat\w+|refurbish\w+|restructured)\b"
                       r"(?P<mezzo>[^.;\n\d]{0,35}?)" + _QUANDO, re.I)
# "palazzina anni '60", "stabile degli anni settanta", "1960s building": solo decenni, senza la parola "costruito"
_RX_EDIFICIO = re.compile(r"\b(?:palazz\w+|stabile|edificio|immobile|condominio|fabbricato|casa|villa|villetta|building|house|property)\b"
                          r"(?P<mezzo>[^.;,\n\d]{0,20}?)(?=anni\b|the\b|[12]\d\d0['’]?s\b)" + _QUANDO, re.I)
_RX_EDIFICIO_ING = re.compile(r"\b(?P<ing>1[5-9]\d0|20[012]0)['’]?s\s+(?:\w+\s+)?(?:building|house|villa|property|condominium|block)\b", re.I)
_ALTRO = re.compile(r"ristruttur|rinnov|renovat|refurbish|restructur|costru|built|construct", re.I)

def anni_da_testo(it):
    """(costruzione, ristrutturazione) se scritti nella descrizione, altrimenti vuoti. Il titolo non si legge:
    contiene la via ("via San Giovanni 80"). NB: nei risultati di ricerca i privati non hanno la descrizione,
    quindi qui restano vuoti; servono solo se un giorno si aprono le schede."""
    t = str(it.get("description") or "")
    oggi = date.today().year
    def valore(m, ristr):
        g = m.groupdict()
        if g.get("anno"):
            a = int(g["anno"])
            return a, str(a)
        n = _LETTERE[g["lett"].lower()] if g.get("lett") else int(g.get("dec") or g.get("ing") or g.get("ing2"))
        if n < 100:
            # '30-'90 = Novecento; '00 = Duemila; '10 e '20 sono recenti solo per una ristrutturazione
            n += 2000 if n == 0 or (ristr and n <= 20) else 1900
        return n, f"{n}-{n + 9}"
    def cerca(rxs, minimo, massimo, ristr):
        for rx in rxs:
            for m in rx.finditer(t):
                if _ALTRO.search(m.groupdict().get("mezzo") or ""):
                    continue
                n, testo = valore(m, ristr)
                if minimo <= n <= massimo:
                    return testo
        return ""
    return (cerca((_RX_COSTR, _RX_EDIFICIO, _RX_EDIFICIO_ING), 1000, oggi + 4, False),
            cerca((_RX_RISTR,), 1950, oggi + 1, True))

def ha_privati(res):
    return any(inserzionista(x)[0] == "Privato" for x in res or [])

def da_tenere(it):
    """Solo privati; le aste restano (vendite giudiziarie, il filtro sui privati non le riguarda)."""
    return it.get("contract") == "auction" or inserzionista(it)[0] == "Privato"

def save_results_grouped(results, run_ids, f_run, tag=None):
    global scartati_altre_regioni
    grouped = {}
    for it in results:
        aid = str(it.get("id", ""))
        if not aid:
            continue
        if not da_tenere(it):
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
                loc.get("microzone"), loc.get("address"),
                loc.get("street_number") or civico(it.get("title"), loc.get("address")),
                loc.get("latitude"), loc.get("longitude"), ph, it.get("link"),
                it.get("photo"), "Attivo", primo, OGGI,
                # A_reddito e Proprieta vengono da ricerche a parte: resta quello già trovato
                # senza descrizione nel risultato si tiene quello già letto
                proprieta_da_testo(it) or (vecchio[COL["Proprieta"]] if vecchio else ""),
                vecchio[COL["A_reddito"]] if vecchio else "",
                "Sì" if it.get("is_luxury") else "",
                *inserzionista(it),
                it.get("heating") or "", ", ".join(it.get("features") or []),
                *(nuovo or (vecchio[COL[c]] if vecchio and not it.get("description") else "")
                  for nuovo, c in zip(anni_da_testo(it), ("Anno_costruzione", "Anno_ristrutturazione"))),
                {True: "Sì", False: "No"}.get(it.get("has_lift"), ""), it.get("garage") or "",
                data_asta(it.get("main_features")) or (vecchio[COL["Data_asta"]] if vecchio else ""),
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
#   rapido:   le prime pagine, dove il sito mette i privati pubblicati per ultimi, finché ci sono novità.
#             Prende gli annunci nuovi; i cambi di prezzo degli annunci vecchi li vede il giro completo.
#   completo: prima il rapido (se manca da 20 ore), poi tutte le pagine dei privati, la ricerca "a reddito" e,
#             a fine giro, i rimossi. Se il tempo finisce riprende da dov'era.
MODALITA = (os.environ.get("MODALITA") or "completo").strip().lower()
PAGINE_SENZA_NOVITA = 2      # nel rapido ci si ferma dopo 2 pagine di fila senza novità
PAGINE_MAX_PRIMA = 5         # e a pagina 5 se la regione non ha mai finito un completo: lì sarebbe tutto "nuovo"
ORE_TRA_RAPIDI = 20

def manca_da(ultimo_avvistamento, giorni):
    try:
        return (date.today() - date.fromisoformat(ultimo_avvistamento)).days >= giorni
    except ValueError:
        return True

def giro_in_corso():
    """True se c'è un giro completo a metà iniziato con le regole attuali."""
    if not os.path.exists(STATE_FILE):
        return False
    with open(STATE_FILE, encoding="utf-8") as f:
        return f.readline().strip() == VERSIONE_GIRO

def ultimo_completo():
    try:
        with open(COMPLETO_FILE, encoding="utf-8") as f:
            return date.fromisoformat(f.read().strip())
    except (OSError, ValueError):
        return None

def leggi_rapido():
    try:
        with open(RAPIDO_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return leggi_ora(d.get("fatto")), {k: int(v) for k, v in (d.get("riprendi") or {}).items()}
    except (OSError, ValueError, AttributeError):
        return None, {}

def salva_rapido(fatto, riprendi):
    with open(RAPIDO_FILE, "w", encoding="utf-8") as f:
        json.dump({"fatto": fatto.isoformat(timespec="seconds") if fatto else None, "riprendi": riprendi}, f)

def rapido_recente():
    fatto = leggi_rapido()[0]
    return fatto is not None and ore_da(fatto) < ORE_TRA_RAPIDI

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
    """True se è arrivato in fondo, False se si è fermato (blocco o tempo finito)."""
    fatto, riprendi = leggi_rapido()     # riprendi: categoria -> pagina a cui si era interrotta
    pagine_max = 80 if ultimo_completo() else PAGINE_MAX_PRIMA
    noti = annunci_noti(rname)
    # con un giro completo a metà, gli annunci visti qui contano anche per quello (o a fine giro
    # quelli nuovi risulterebbero rimossi)
    f_visti = open(RUN_IDS_FILE, "a", encoding="utf-8") if giro_in_corso() else open(os.devnull, "w")
    visti = set()
    pagine = nuovi = cambi = 0
    print(f"AGGIORNAMENTO RAPIDO {rname} ({rkey}): {len(noti)} annunci già salvati", flush=True)
    for co in CONTRATTI:
        for ca in CATEGORIE:
            extra = "" if co == "auction" else "&private_only=true&exclude_auctions=true"
            senza = 0
            chiave = f"{co}|{ca}"
            for pg in range(1, 81):
                if time.time() - START_TIME > MAX_RUNTIME_SEC:
                    print("Tempo finito.", flush=True)
                    riprendi[chiave] = max(pg, riprendi.get(chiave, 0))
                    salva_rapido(fatto, riprendi)
                    return False
                d, blk = api_get(f"/properties/search?location={urllib.parse.quote(rkey)}&contract={co}"
                                 f"&category={ca}{extra}&page={pg}")
                if blk:
                    print("PAUSA ANTI-BOT: salvato quello che c'era, si riprova al prossimo giro.", flush=True)
                    riprendi[chiave] = max(pg, riprendi.get(chiave, 0))
                    salva_rapido(fatto, riprendi)
                    return False
                if d is None:
                    print(f"ERRORE su {co}/{ca} pagina {pg}: passo alla categoria successiva.", flush=True)
                    riprendi[chiave] = max(pg, riprendi.get(chiave, 0))
                    break
                res = d.get("results") or []
                if not res:
                    riprendi.pop(chiave, None)
                    break
                pagine += 1
                novita = 0
                for it in res:
                    if not da_tenere(it):
                        continue
                    aid = str(it.get("id", ""))
                    prezzo = str((it.get("price") or {}).get("amount") or "")
                    if aid not in noti:
                        novita += 1; nuovi += 1
                    elif prezzo and prezzo != noti[aid]:
                        novita += 1; cambi += 1
                    noti[aid] = prezzo or noti.get(aid, "")
                save_results_grouped(res, visti, f_visti)
                if co != "auction" and not ha_privati(res):
                    break       # finiti i privati: da qui in poi il sito mette solo agenzie
                senza = 0 if novita else senza + 1
                # una categoria interrotta si rilegge almeno fino a dov'era arrivata, anche se le prime pagine sono note
                if pg >= riprendi.get(chiave, 0) and (senza >= PAGINE_SENZA_NOVITA or pg >= pagine_max):
                    break
                if pg >= (d.get("total_pages") or 1):
                    break
            if d is not None:
                riprendi.pop(chiave, None)
            print(f"{rname} [{co}/{ca}] rapido: fino a pagina {pg}", flush=True)
    print(f"AGGIORNAMENTO RAPIDO TERMINATO: {pagine} pagine, {nuovi} annunci nuovi, {cambi} cambi di prezzo"
          f" | annunci di altre regioni scartati: {scartati_altre_regioni}", flush=True)
    f_visti.close()
    salva_rapido(datetime.now(timezone.utc), riprendi)
    return True

def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    motivo = motivo_pausa(testi_blocco(DATA_DIR))
    if motivo:
        print(f"{motivo}: nessuna richiesta.", flush=True)
        return
    completo = MODALITA != "rapido"
    # mirato: del completo fa solo le ricerche in più (a reddito, tipo di proprietà), senza rileggere gli annunci né
    # segnare i rimossi. Ha un avanzamento suo e non tocca quello del completo.
    mirato = MODALITA == "mirato"
    stato = MIRATO_FILE if mirato else STATE_FILE
    print(f"Modalità: {'mirato' if mirato else 'completo' if completo else 'rapido'}", flush=True)
    if not completo and rapido_recente():
        print("Giro rapido già fatto nelle ultime ore.", flush=True)
        return
    start_api_server()
    cities_by_prov, zones_by_city = load_lookups()

    def province_della_regione(regione):
        return sorted(p for p in cities_by_prov if stessa_regione(REGIONE_DI.get(p), regione))

    if mirato and not os.path.exists(stato):
        with open(stato, "w", encoding="utf-8") as f:
            f.write(VERSIONE_GIRO + "\n")
    elif completo and not mirato and not giro_in_corso():
        for f in (STATE_FILE, RUN_IDS_FILE):
            if os.path.exists(f):
                os.remove(f)
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            f.write(VERSIONE_GIRO + "\n")
    done_nodes = set(l.strip() for l in open(stato, encoding="utf-8")) if completo and os.path.exists(stato) else set()
    # nel rapido i file di stato del giro completo non si aprono (né si creano)
    f_state = open(stato, "a", encoding="utf-8") if completo else open(os.devnull, "w")

    con_ids = completo and not mirato
    run_ids = set(l.strip() for l in open(RUN_IDS_FILE, encoding="utf-8")) if con_ids and os.path.exists(RUN_IDS_FILE) else set()
    f_run = open(RUN_IDS_FILE, "a", encoding="utf-8") if con_ids else open(os.devnull, "w")

    interrupted = False
    # "@ricerca|pagina|totale": pagina da cui riprendere una ricerca lasciata a metà
    a_meta = {}
    for riga in open(stato, encoding="utf-8") if completo and os.path.exists(stato) else []:
        if riga.startswith("@"):
            nodo, pag, tot = riga[1:].strip().rsplit("|", 2)
            a_meta[nodo] = (int(pag), int(tot))

    def basta():
        return time.time() - START_TIME > MAX_RUNTIME_SEC or (PAGINE_MAX and req_count >= PAGINE_MAX)

    def fine():
        return " (interrotto, nessun'altra richiesta)" if interrupted else ""

    totali = {}      # (contratto, categoria) -> totale della regione senza filtri in più

    def scrape_node(label, loc_key, contr, cat, level="region", speciale=None):
        """speciale: (filtro, colonna, valore) di RICERCHE_SPECIALI, o None per il giro normale"""
        nonlocal interrupted
        if interrupted:         # dopo un blocco o un errore non si fanno altre richieste
            return 0
        if basta():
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
        privati = contr != "auction"

        def fatto():
            f_state.write(node_id + "\n")
            f_state.flush()
            done_nodes.add(node_id)

        def leggi_pagine(da_pagina, tp, n_new):
            nonlocal interrupted
            pg = da_pagina - 1
            while pg < min(tp, 80):
                pg += 1
                if basta():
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
                tp = dp.get("total_pages") or tp      # la lista può allungarsi tra un pezzo e l'altro
                if dp.get("results"):
                    n_new += save_results_grouped(dp["results"], run_ids, f_run, tag)
                if privati and not ha_privati(dp.get("results")):
                    break
                f_state.write(f"@{node_id}|{pg + 1}|{tp}\n")
                f_state.flush()
                if pg % 5 == 0:
                    print(f"  {time.strftime('%H:%M')} {contr}/{cat} {label}: pagina {pg} (al massimo {min(tp, 80)}), "
                          f"{len(run_ids)} annunci visti nel giro, {n_new} nuovi", flush=True)

            fatto()
            return n_new

        if node_id in a_meta:
            # si rilegge anche l'ultima pagina vista: con gli annunci nuovi le pagine scorrono in avanti
            pag, tp = a_meta[node_id]
            return leggi_pagine(max(2, pag - 1), tp, 0)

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

        if speciale and level == "region" and d1.get("results"):
            # se il totale non cala, il sito sta ignorando il filtro: non si segna niente
            if (contr, cat) not in totali:
                d0, blk = api_get(q1.replace("&" + speciale[0], ""))
                if blk or d0 is None:
                    interrupted = True
                    return 0
                totali[contr, cat] = d0.get("count") or 0
            if not d1.get("count") or d1["count"] > totali[contr, cat] * 0.8:
                print(f"Filtro {speciale[0]} ignorato dal sito su {contr}/{cat}: non segno niente.", flush=True)
                fatto()
                return 0

        # private_only non toglie le agenzie: le mette dopo i privati. Prima pagina senza privati = finiti.
        if not d1.get("results") or (privati and not ha_privati(d1["results"])):
            fatto()
            return 0

        tp = d1.get("total_pages") or 1
        dividi = tp >= 80
        if dividi and privati:
            # il totale comprende le agenzie: si divide solo se anche l'ultima pagina ha ancora privati
            d80, blk = api_get(q1[:-1] + "80")
            if blk or d80 is None:
                print(f"{'PAUSA ANTI-BOT' if blk else 'ERRORE'} su {node_id} pagina 80: interrompo.", flush=True)
                interrupted = True
                return 0
            dividi = ha_privati(d80.get("results"))
        if dividi:
            sub, diviso = 0, True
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
            else:
                diviso = False      # non si può dividere oltre: si leggono le 80 pagine disponibili

            if interrupted:
                return sub
            if diviso:
                fatto()
                return sub

        return leggi_pagine(2, tp, save_results_grouped(d1["results"], run_ids, f_run, tag))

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
        if match_reg and not mirato and not PAGINE_MAX and not rapido_recente():      # a pezzi: il rapido lo fa l'altro giro
            if not giro_rapido(*REGIONI[0]):
                return
            with open(RUN_IDS_FILE, encoding="utf-8") as f:     # quelli visti dal rapido contano anche per il completo
                run_ids.update(l.strip() for l in f)
        print(f"Avvio aggiornamento annunci privati su {REGIONI} (già visti nel ciclo: {len(run_ids)})...", flush=True)
        for rname, rkey in REGIONI:
            for co in CONTRATTI if not mirato else ():
                for ca in CATEGORIE:
                    if interrupted:
                        break
                    n = scrape_node(rname, rkey, co, ca, "region")
                    print(f"{rname} ({rkey}) [{co}/{ca}]: +{n} nuovi annunci{fine()}", flush=True)
                if interrupted:
                    break
            # a reddito e tipo di proprietà
            for filtro, colonna, valore, contratti, cats in RICERCHE_SPECIALI:
                if mirato and colonna == "A_reddito" and os.path.exists(COMPLETO_FILE):
                    continue        # regioni con il completo finito prima del 24/12/2026: "a reddito" c'è già
                for co in (c for c in contratti if c in CONTRATTI):
                    for ca in cats:
                        if interrupted:
                            continue
                        n = scrape_node(rname, rkey, co, ca, "region", (filtro, colonna, valore))
                        print(f"{rname} ({rkey}) [{co}/{ca} {filtro}]: +{n} nuovi annunci{fine()}", flush=True)
            if interrupted:
                break

        if mirato and not interrupted:
            f_state.write(f"FATTO|{OGGI}\n")
            print("GIRO MIRATO TERMINATO!", flush=True)
        f_state.close()
        f_run.close()
        if mirato:
            return

        if not interrupted and (not TARGET_AREA or match_reg):
            rimossi = tolti = 0
            scan_dir = os.path.join(ANNUNCI_DIR, safe_name(REGIONI[0][0])) if match_reg else ANNUNCI_DIR
            attivi_prima = 0
            for root, _, files in os.walk(scan_dir):
                for fn in files:
                    if fn.endswith(".csv"):
                        with open(os.path.join(root, fn), encoding="utf-8-sig") as f:
                            # solo privati e aste: le righe di agenzie (o senza inserzionista, salvate prima
                            # di saperlo) non si cercano più e falserebbero il confronto
                            attivi_prima += sum(1 for r in csv.reader(f, delimiter=";") if len(r) > 25 and r[25] == "Attivo"
                                                and ((ASTE and r[1] == "Asta") or (len(r) > COL["Inserzionista"] and r[COL["Inserzionista"]] == "Privato")))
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
                    # agenzie e costruttori salvati prima: si tolgono (restano nella storia della repo)
                    tenute = [r for r in rows[1:] if r and (r[0] in run_ids or r[1] in ("Asta", "auction")
                              or (len(r) > COL["Inserzionista"] and r[COL["Inserzionista"]] == "Privato"))]
                    if len(tenute) < len(rows) - 1:
                        tolti += len(rows) - 1 - len(tenute)
                        rows = [rows[0]] + tenute
                        changed = True
                        if not tenute:
                            os.remove(fp)
                            continue
                    for r in rows[1:]:
                        if not ASTE and r[1] in ("Asta", "auction"):
                            continue
                        if len(r) > 25 and r[0] not in run_ids and r[25] == "Attivo":
                            # aste: l'elenco del sito cambia ordine durante la lettura e qualcuna sfugge a un
                            # giro; si segna rimossa solo se manca da almeno 8 giorni (due giri settimanali)
                            if r[1] in ("Asta", "auction") and not manca_da(r[27] if len(r) > 27 else "", 8):
                                continue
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
            if scan_dir:
                with open(COMPLETO_FILE, "w", encoding="utf-8") as f:
                    f.write(OGGI + "\n")
            print(f"Annunci di agenzie e costruttori tolti: {tolti}", flush=True)
            print(f"Annunci di altre regioni scartati: {scartati_altre_regioni}", flush=True)
            print(f"GIRO COMPLETO TERMINATO! Attivi: {len(run_ids)} | Nuovi rimossi: {rimossi}", flush=True)
        else:
            print("Giro interrotto: riprende da qui al prossimo avvio." if interrupted else "Sessione completata per l'area richiesta.", flush=True)
    finally:
        _ferma_motore()

if __name__ == "__main__":
    main()
