"""Connessione di riserva: i server VPN pubblici di VPN Gate (https://www.vpngate.net), al posto dei vecchi proxy.
Viene usata come fallback quando la connessione diretta ha problemi di rete o viene bloccata (403, 429, 503, anti-bot).
La sospensione per 24 ore su blocco/rifiuto è esposta tramite sospendi(ore=24), così il chiamante può mettere
in pausa per 24h l'IP bloccato e ruotare al server successivo.

Nella VPN passa solo il traffico del motore: un piccolo proxy locale (127.0.0.1) esce dal tunnel, tutto il resto
(git, GitHub, pip) continua sulla connessione normale. Se il tunnel cade le richieste falliscono, non escono in diretta.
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
TABELLA = "187"
SECONDI_COLLEGAMENTO = 25
ORE_SOSPENSIONE = 0          # ore di sospensione per server non raggiungibili; 0 = solo nel giro corrente
ORE_SOSPENSIONE_BLOCCO = 24  # ore di sospensione quando il sito risponde con 403/429/503/anti-bot
SITO_NEUTRO = "https://api.ipify.org"   # per capire se il server naviga, senza contattare il sito degli annunci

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
        "script-security 0", "route-nopull",
        "persist-key", "resolv-retry 0", "connect-retry-max 1", "connect-timeout 10", "ping 10", "ping-exit 60",
        f"data-ciphers AES-256-GCM:AES-128-GCM:{cifra}", f"data-ciphers-fallback {cifra}", f"auth {auth}",
        'tls-cipher "DEFAULT:@SECLEVEL=0"',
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
    _stato["file"] = os.path.join(cartella, nome)
    now = datetime.now(timezone.utc)
    if not os.path.exists(cartella):
        return
    for fn in os.listdir(cartella):
        if not (fn.startswith(".vpn") and fn.endswith(".txt")):
            continue
        with open(os.path.join(cartella, fn), encoding="utf-8") as f:
            for riga in f:
                try:
                    parti = riga.strip().split("|")
                    if len(parti) == 2:
                        ip, ora = parti
                        fino = datetime.fromisoformat(ora)
                    elif len(parti) == 3:
                        ip, ora, ore = parti
                        fino = datetime.fromisoformat(ora) + timedelta(hours=float(ore))
                    else:
                        continue
                    if fino > now:
                        _stato["sospesi"][ip] = max(fino, _stato["sospesi"].get(ip, fino))
                except (ValueError, TypeError):
                    continue


def sospendi(ip: str | None = None, ore: float | None = None) -> None:
    """Sospende l'IP (quello in uso se non indicato) per `ore` (default: ORE_SOSPENSIONE_BLOCCO = 24h)."""
    ip = ip or _stato["id"]
    durata_ore = ORE_SOSPENSIONE_BLOCCO if ore is None else ore
    if not ip or durata_ore <= 0:
        return
    _stato["guasti"].add(ip)
    scadenza = datetime.now(timezone.utc) + timedelta(hours=durata_ore)
    _stato["sospesi"][ip] = max(scadenza, _stato["sospesi"].get(ip, scadenza))
    if _stato["file"]:
        os.makedirs(os.path.dirname(_stato["file"]), exist_ok=True)
        with open(_stato["file"], "w", encoding="utf-8") as f:
            f.writelines(f"{i}|{t.isoformat(timespec='seconds')}\n" for i, t in sorted(_stato["sospesi"].items()))


def _sospeso(ip: str) -> bool:
    scadenza = _stato["sospesi"].get(ip)
    return scadenza is not None and datetime.now(timezone.utc) < scadenza


def _collega(server: dict) -> bool:
    chiudi()
    cartella = _stato["cartella"] = tempfile.mkdtemp(prefix="vpn_")
    with open(os.path.join(cartella, "vpn.conf"), "w") as f:
        f.write(server["conf"])
    with open(os.path.join(cartella, "accesso.txt"), "w") as f:
        f.write("vpn\nvpn\n")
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
    for c in (["sysctl", "-qw", f"net.ipv4.conf.{SCHEDA}.rp_filter=2"],
              ["ip", "route", "replace", "default", "dev", SCHEDA, "table", TABELLA],
              ["ip", "rule", "add", "from", _stato["ip"], "table", TABELLA]):
        if _sudo(*c).returncode != 0:
            return False
    return True


def _naviga(proxy: str) -> bool:
    try:
        return requests.get(SITO_NEUTRO, proxies={"https": proxy}, timeout=20).status_code == 200
    except requests.RequestException:
        return False


def _scarta(server: dict, motivo: str) -> None:
    _stato["guasti"].add(server["id"])
    durata = f", sospesa per {ORE_SOSPENSIONE} ore" if ORE_SOSPENSIONE > 0 else ""
    print(f"  VPN {server['nome']}: {motivo}{durata}, provo la prossima.", flush=True)
    sospendi(server["id"], ore=ORE_SOSPENSIONE)


def ip_in_uso() -> str | None:
    return _stato["id"]


def escludi_nel_giro(ip: str | None) -> None:
    if ip:
        _stato["guasti"].add(ip)


def prepara_rotazione() -> None:
    """Chiude il tunnel corrente e dimentica solo i guasti in memoria di questo giro (non i sospesi su file)."""
    chiudi()
    _stato["guasti"].clear()


def collegamenti(massimo: int):
    if not disponibile():
        return
    provati = 0
    for s in elenco():
        if s["id"] in _stato["guasti"] or _sospeso(s["id"]):
            continue
        if provati >= massimo:
            break
        provati += 1
        try:
            ok = _collega(s)
        except (OSError, subprocess.SubprocessError):
            ok = False
        if not ok:
            _scarta(s, "non si collega")
            continue
        _stato.update(server=s["nome"], id=s["id"])
        proxy = f"http://127.0.0.1:{_avvia_proxy_locale()}"
        if not _naviga(proxy):
            _scarta(s, "si collega ma non naviga")
            continue
        yield proxy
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
            if not m:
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
