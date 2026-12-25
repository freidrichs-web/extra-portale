"""Prova della VPN di riserva: si collega e controlla che ci passi solo il traffico del proxy locale."""
import sys
import requests
import vpn_riserva as v
IP = "https://api.ipify.org"
diretto = requests.get(IP, timeout=30).text
for p in v.collegamenti(8):
    try:
        con_vpn = requests.get(IP, timeout=30, proxies={"https": p}).text
    except requests.RequestException as e:
        print(f"{v.in_uso()}: collegata ma non naviga ({type(e).__name__})", flush=True); continue
    normale = requests.get(IP, timeout=30).text
    assert con_vpn != diretto, "il proxy non esce dalla VPN"
    assert normale == diretto, "anche il resto del traffico passa dalla VPN"
    print(f"OK {v.in_uso()}: il motore uscirebbe dalla VPN, il resto resta in diretta", flush=True)
    v.chiudi()
    try:
        requests.get(IP, timeout=30, proxies={"https": p}); sys.exit("a tunnel chiuso esce in diretta")
    except requests.RequestException: print("OK a tunnel chiuso le richieste falliscono", flush=True)
    sys.exit(0)
sys.exit("nessun server VPN ha funzionato")
