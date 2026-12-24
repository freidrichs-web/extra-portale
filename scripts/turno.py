"""Sceglie le regioni del turno e le scrive come output del workflow (regioni=[...]).

Turno automatico (ogni 6 ore): 5 regioni, tutte e 20 in un giorno. L'ordine scorre di un posto al giorno,
così non sono sempre le stesse a capitare dopo un blocco. A mano senza area: tutte; test: solo il job Abruzzo.
"""
import json
import os
from datetime import datetime, timedelta, timezone

REGIONI = ["Abruzzo", "Basilicata", "Calabria", "Campania", "Emilia-Romagna", "Friuli-Venezia Giulia", "Lazio",
           "Liguria", "Lombardia", "Marche", "Molise", "Piemonte", "Puglia", "Sardegna", "Sicilia", "Toscana",
           "Trentino-Alto Adige", "Umbria", "Valle d'Aosta", "Veneto"]
TURNI = 4


def regioni_del_turno(cron, adesso):
    ora = int(cron.split()[1])
    # GitHub può avviare in ritardo: il turno delle 18 partito dopo mezzanotte vale per il giorno prima
    giorno = (adesso - timedelta(days=1) if adesso.hour < ora else adesso).date().toordinal()
    return [r for i, r in enumerate(REGIONI) if (i + giorno) % len(REGIONI) % TURNI == ora // (24 // TURNI)]


if __name__ == "__main__":
    cron = os.environ.get("CRON", "").strip()
    if os.environ.get("AREA_TEST", "").strip():
        scelte = ["Abruzzo"]
    elif cron:
        scelte = regioni_del_turno(cron, datetime.now(timezone.utc))
    else:
        scelte = REGIONI
    print("regioni=" + json.dumps(scelte))
