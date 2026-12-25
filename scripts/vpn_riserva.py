"""Connessione di riserva: i server VPN pubblici di VPN Gate (https://www.vpngate.net), al posto dei vecchi proxy.
Si usa solo quando la connessione diretta non arriva al sito (errore di rete). Un rifiuto del sito (anti-bot, 403, 429)
non si aggira cambiando server: chi usa questo modulo in quel caso si ferma.

Nella VPN passa solo il traffico del motore: un piccolo proxy locale (127.0.0.1) esce dal tunnel, tutto il resto
(git, GitHub, pip) continua sulla connessione normale. Se il tunnel cade le richieste falliscono, non escono in diretta.
Un server che non si collega o non arriva al sito resta sospeso per 24 ore, anche nei giri successivi (vedi memoria).
I server sono di volontari: del loro file si prendono solo indirizzo, cifratura e certificati, mai altri comandi.
Funziona su Linux con sudo (GitHub Actions, dove openvpn si installa da solo la prima volta che serve). Sul PC Windows
la riserva non c'è: resta la connessione diretta."""
from __future__ import annotations

import atexit
import base64
import binascii
import csv
import ipaddress
import os
import re
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone

import requests

ELENCO = "https://www.vpngate.net/api/iphone/"
SCHEDA = "tunriserva"
TABELLA = "187"               # tabella di instradamento usata solo dal tunnel
SECONDI_COLLEGAMENTO = 25     # oltre, il server si considera spento
ORE_SOSPENSIONE = 24          # per i server che non funzionano

_stato: dict = {"elenco": None, "guasti": set(), "server": None, "proc": None, "ip": None, "porta": None,
                "cartella": None, "pronta": None, "id": None, "sospesi": {}, "file": None}


def _sudo(*comando, timeout=30):
    prima = [] if os.geteuid() == 0 else ["sudo", "-n"]
    return subprocess.run([*prima, *comando], capture_output=True, text=True, timeout=timeout)


def disponibile() -> bool:
    if _stato["pronta"] is None:
        try:
            _stato["pronta"] = _prepara()
        except (OSError, subprocess.SubprocessError) as e:
            print(f"  VPN di riserva non disponibile: {str(e)[:120]}", flush=True)
            _stato["pronta"] = False
    return _stato["pronta"]


def _prepara() -> bool:
    if not sys.platform.startswith("linux"):
        print("  VPN di riserva: solo su GitHub (Linux), qui non c'è.", flush=True)
        return False
    if _sudo("true").returncode != 0:
        print("  VPN di riserva: servono i permessi di amministratore (sudo).", flush=True)
        return False
    if not shutil.which("openvpn") and os.environ.get("GITHUB_ACTIONS") == "true":
        print("  Installo openvpn...", flush=True)
        _sudo("apt-get", "update", "-qq", timeout=180)
        _sudo("apt-get", "install", "-y", "-qq", "--no-install-recommends", "openvpn", timeout=180)
    if not shutil.which("openvpn"):
        print("  VPN di riserva: openvpn non è installato.", flush=True)
        return False
    return True


def _configurazione(testo: str) -> str | None:
    """Dal file del server alla nostra configurazione. Si leggono solo i valori previsti: un file di uno sconosciuto
    può contenere comandi da eseguire come amministratore. None se manca qualcosa o un valore non è valido."""
    def valore(nome, modello):
        m = re.search(rf"^{nome}[ \t]+({modello})[ \t]*$", testo, re.M)
        return m.group(1) if m else None
    remoto = valore("remote", r"[0-9.]+[ \t]+[0-9]{1,5}")
    proto = valore("proto", r"tcp|udp")
    if not remoto or not proto:
        return None
    ip, porta = remoto.split()
    try:
        if not ipaddress.IPv4Address(ip).is_global or not 0 < int(porta) < 65536:
            return None
    except ValueError:
        return None
    cifra = valore("cipher", r"[A-Za-z0-9-]+") or "AES-128-CBC"
    auth = valore("auth", r"[A-Za-z0-9-]+") or "SHA1"
    pem = []
    for nome in ("ca", "cert", "key"):
        m = re.search(rf"^<{nome}>\s*(-----BEGIN [A-Z ]+-----[A-Za-z0-9+/=\s]+-----END [A-Z ]+-----"
                      rf"(?:\s*-----BEGIN [A-Z ]+-----[A-Za-z0-9+/=\s]+-----END [A-Z ]+-----)*)\s*</{nome}>", testo, re.M)
        if not m:
            return None
        pem.append(f"<{nome}>\n{m.group(1).strip()}\n</{nome}>")
    return "\n".join([
        "client", "dev-type tun", f"dev {SCHEDA}", f"proto {proto}", f"remote {ip} {porta}", "nobind",
        "script-security 0", "route-nopull",       # niente comandi e niente rotte decise dal server
        "persist-key", "resolv-retry 0", "connect-retry-max 1", "connect-timeout 10", "ping 10", "ping-exit 60",
        f"data-ciphers AES-256-GCM:AES-128-GCM:{cifra}", f"data-ciphers-fallback {cifra}", f"auth {auth}",
        'tls-cipher "DEFAULT:@SECLEVEL=0"',        # i certificati di VPN Gate sono vecchi
        "auth-user-pass accesso.txt", "verb 3", *pem, ""])


def _leggi_elenco(testo: str) -> list[dict]:
    righe = [r for r in testo.splitlines() if r and not r.startswith("*")]
    if not righe:
        return []
    righe[0] = righe[0].lstrip("#")
    out = []
    for r in csv.DictReader(righe):
        try:
            conf = _configurazione(base64.b64decode(r["OpenVPN_ConfigData_Base64"]).decode("utf-8", "replace")
                                   .replace("\r", ""))
            punti = int(r["Score"])
        except (KeyError, TypeError, ValueError, binascii.Error):
            continue
        if conf:
            out.append({"nome": f"{r.get('HostName')} ({r.get('CountryLong')})", "id": r.get("IP"), "punti": punti,
                        "conf": conf})
    return sorted(out, key=lambda s: -s["punti"])


def elenco() -> list[dict]:
    """I server, dal punteggio più alto; caricati una volta per giro (di nuovo se l'elenco non era arrivato)."""
    if not _stato["elenco"]:
        try:
            r = requests.get(ELENCO, timeout=60)
            r.raise_for_status()
            _stato["elenco"] = _leggi_elenco(r.text)
        except requests.RequestException as e:
            print(f"  elenco VPN non disponibile: {str(e)[:120]}", flush=True)
            _stato["elenco"] = []
        print(f"  {len(_stato['elenco'])} server VPN nell'elenco", flush=True)
    return _stato["elenco"]


def memoria(cartella: str, nome: str) -> None:
    """Dove si ricordano i server sospesi: si leggono i file .vpn*.txt di tutte le regioni, si scrive solo il proprio.
    Righe: indirizzo|ora della sospensione."""
    _stato["file"] = os.path.join(cartella, nome)
    limite = datetime.now(timezone.utc) - timedelta(hours=ORE_SOSPENSIONE)
    for fn in os.listdir(cartella):
        if not (fn.startswith(".vpn") and fn.endswith(".txt")):
            continue
        with open(os.path.join(cartella, fn), encoding="utf-8") as f:
            for riga in f:
                try:
                    ip, ora = riga.strip().split("|")
                    quando = datetime.fromisoformat(ora)
                    if quando > limite:
                        _stato["sospesi"][ip] = max(quando, _stato["sospesi"].get(ip, quando))
                except (ValueError, TypeError):
                    continue


def sospendi(ip: str | None = None) -> None:
    """Il server (quello in uso, se non indicato) non funziona: non si riprova per 24 ore."""
    ip = ip or _stato["id"]
    if not ip:
        return
    _stato["sospesi"][ip] = datetime.now(timezone.utc)
    if _stato["file"]:
        with open(_stato["file"], "w", encoding="utf-8") as f:
            f.writelines(f"{i}|{t.isoformat(timespec='seconds')}\n" for i, t in sorted(_stato["sospesi"].items()))


def _sospeso(ip: str) -> bool:
    t = _stato["sospesi"].get(ip)
    return t is not None and datetime.now(timezone.utc) - t < timedelta(hours=ORE_SOSPENSIONE)


def _collega(server: dict) -> bool:
    chiudi()
    cartella = _stato["cartella"] = tempfile.mkdtemp(prefix="vpn_")      # leggibile solo da noi
    with open(os.path.join(cartella, "vpn.conf"), "w") as f:
        f.write(server["conf"])
    with open(os.path.join(cartella, "accesso.txt"), "w") as f:
        f.write("vpn\nvpn\n")                                          # uguali per tutti, pubblicati da VPN Gate
    registro = os.path.join(cartella, "log.txt")
    prima = [] if os.geteuid() == 0 else ["sudo", "-n"]
    with open(registro, "w") as f:
        proc = _stato["proc"] = subprocess.Popen(
            [*prima, "openvpn", "--cd", cartella, "--config", "vpn.conf", "--writepid", "pid.txt"],
            stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT)
    fine = time.time() + SECONDI_COLLEGAMENTO
    while time.time() < fine and proc.poll() is None:
        with open(registro, errors="replace") as f:
            if "Initialization Sequence Completed" in f.read():
                break
        time.sleep(0.5)
    else:
        return False
    m = re.search(r"inet ([0-9.]+)", _sudo("ip", "-4", "-o", "addr", "show", "dev", SCHEDA).stdout)
    if not m:
        return False
    _stato["ip"] = m.group(1)
    # solo i pacchetti che partono dall'indirizzo del tunnel passano dalla VPN
    for c in (["sysctl", "-qw", f"net.ipv4.conf.{SCHEDA}.rp_filter=2"],
              ["ip", "route", "replace", "default", "dev", SCHEDA, "table", TABELLA],
              ["ip", "rule", "add", "from", _stato["ip"], "table", TABELLA]):
        if _sudo(*c).returncode != 0:
            return False
    return True


def collegamenti(massimo: int):
    """Prova i server uno alla volta: per ognuno che si collega restituisce l'indirizzo del proxy locale da dare al
    motore. Se il server non arriva al sito si chiede il successivo, e quello di prima resta sospeso."""
    if not disponibile():
        return
    provati = 0
    for s in elenco():
        if s["id"] in _stato["guasti"] or _sospeso(s["id"]):
            continue
        if provati >= massimo:
            break
        provati += 1
        _stato["guasti"].add(s["id"])        # se poi si spegne, si passa ad altri
        try:
            ok = _collega(s)
        except (OSError, subprocess.SubprocessError):
            ok = False
        if not ok:
            print(f"  VPN {s['nome']}: non si collega, sospesa per {ORE_SOSPENSIONE} ore", flush=True)
            sospendi(s["id"])
            continue
        _stato.update(server=s["nome"], id=s["id"])
        yield f"http://127.0.0.1:{_avvia_proxy_locale()}"
        sospendi(s["id"])                    # si chiede il successivo: questo non arriva al sito
    chiudi()


def in_uso() -> str | None:
    return _stato["server"]


def chiudi() -> None:
    if _stato["ip"]:
        _sudo("ip", "rule", "del", "from", _stato["ip"], "table", TABELLA)
    proc, cartella = _stato["proc"], _stato["cartella"]
    if proc and proc.poll() is None:
        try:
            with open(os.path.join(cartella, "pid.txt")) as f:
                _sudo("kill", str(int(f.read())))
            proc.wait(timeout=10)
        except (OSError, ValueError, subprocess.SubprocessError):
            _sudo("pkill", "-KILL", "-f", os.path.basename(cartella))
    if cartella:
        shutil.rmtree(cartella, ignore_errors=True)
    _stato.update(server=None, id=None, proc=None, ip=None, cartella=None)


atexit.register(chiudi)


# ---- proxy locale: riceve le richieste https del motore e le fa uscire dal tunnel ------------------------------------
def _avvia_proxy_locale() -> int:
    if _stato["porta"] is None:
        s = socket.create_server(("127.0.0.1", 0))
        _stato["porta"] = s.getsockname()[1]
        threading.Thread(target=_ascolta, args=(s,), daemon=True).start()
    return _stato["porta"]


def _ascolta(s: socket.socket) -> None:
    while True:
        c, _ = s.accept()
        threading.Thread(target=_servi, args=(c,), daemon=True).start()


def _servi(c: socket.socket) -> None:
    with c:
        try:
            c.settimeout(20)
            testa = b""
            while b"\r\n\r\n" not in testa and len(testa) < 65536:
                pezzo = c.recv(4096)
                if not pezzo:
                    return
                testa += pezzo
            m = re.match(rb"CONNECT ([A-Za-z0-9.-]+):443 HTTP/1\.[01]\r\n", testa)
            if not m:                    # solo https: il server VPN non può leggere né cambiare le pagine
                c.sendall(b"HTTP/1.1 501 Solo https\r\nContent-Length: 0\r\n\r\n")
                return
            try:
                ip = socket.getaddrinfo(m.group(1).decode(), 443, socket.AF_INET, socket.SOCK_STREAM)[0][4]
                if not _stato["ip"]:
                    raise OSError("tunnel chiuso")
                sito = socket.create_connection(ip, timeout=20, source_address=(_stato["ip"], 0))
            except OSError:
                c.sendall(b"HTTP/1.1 502 VPN non raggiungibile\r\nContent-Length: 0\r\n\r\n")
                return
            with sito:
                c.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
                resto = testa.split(b"\r\n\r\n", 1)[1]
                if resto:
                    sito.sendall(resto)
                while True:
                    pronti, _, _ = select.select([c, sito], [], [], 120)
                    if not pronti:
                        return
                    for da in pronti:
                        dati = da.recv(65536)
                        if not dati:
                            return
                        (sito if da is c else c).sendall(dati)
        except OSError:
            return
