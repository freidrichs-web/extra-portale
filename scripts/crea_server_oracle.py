"""Ritenta la creazione del server gratuito Oracle finché non si libera un posto.

Rilancia "Apply" sulla configurazione runner-1 salvata in Oracle (Resource Manager). Oracle ricorda che cosa ha già
creato, quindi rilanciarla a server fatto non ne crea un secondo.
Esiti scritti in GITHUB_OUTPUT: creato, continua, scaduto. Se l'errore non è la mancanza di posti, si ferma con codice 1.
"""
import os
import sys
import time
from datetime import date

import oci

STACK = os.environ.get("ORACLE_STACK", "")
PAUSA = int(os.environ.get("PAUSA_SECONDI", "30"))        # attesa tra un tentativo e l'altro
PAUSA_MAX = 600                                           # quando Oracle chiede di rallentare
DURATA = int(os.environ.get("DURATA_MINUTI", "335")) * 60
FINE = date.fromisoformat(os.environ.get("ULTIMO_GIORNO", "2027-01-08"))
SENZA_POSTO = ("out of host capacity", "out of capacity")
FINITI = ("SUCCEEDED", "FAILED", "CANCELED")


def esito(valore):
    print("Esito:", valore, flush=True)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"esito={valore}\n")


def client():
    config = {
        "user": os.environ["ORACLE_USER"].strip(),
        "tenancy": os.environ["ORACLE_TENANCY"].strip(),
        "fingerprint": os.environ["ORACLE_FINGERPRINT"].strip(),
        "key_content": os.environ["ORACLE_KEY"].strip() + "\n",
        "region": "eu-milan-1",
    }
    oci.config.validate_config(config)
    return oci.resource_manager.ResourceManagerClient(config, timeout=(10, 60))


def tenta(c):
    """Un tentativo: 'creato', 'pieno' oppure 'errore' (tutto il resto)."""
    m = oci.resource_manager.models
    lavoro = c.create_job(m.CreateJobDetails(
        stack_id=STACK, operation="APPLY",
        job_operation_details=m.CreateApplyJobOperationDetails(
            operation="APPLY", execution_plan_strategy="AUTO_APPROVED"))).data
    while lavoro.lifecycle_state not in FINITI:
        time.sleep(5)
        lavoro = c.get_job(lavoro.id).data
    if lavoro.lifecycle_state == "SUCCEEDED":
        return "creato"
    registro = str(c.get_job_logs_content(lavoro.id).data).lower()
    if any(s in registro for s in SENZA_POSTO):
        return "pieno"
    # il registro è pubblico: niente dettagli dell'account qui, si leggono in Oracle
    return "errore"


def main():
    c = client()
    inizio, pausa, n, strani = time.time(), PAUSA, 0, 0
    while time.time() - inizio < DURATA:
        if date.today() > FINE:
            return esito("scaduto")
        n += 1
        try:
            r = tenta(c)
        except oci.exceptions.ServiceError as e:
            if e.status in (400, 401, 403, 404):
                print(f"Oracle rifiuta la richiesta ({e.status} {e.code}): controlla i 4 segreti e lo stack.")
                return 1
            pausa = min(max(pausa, PAUSA) * 2, PAUSA_MAX)
            r = f"Oracle risponde {e.status}, rallento"
        except (oci.exceptions.RequestException, oci.exceptions.ConnectTimeout) as e:
            r = f"rete: {type(e).__name__}"
        else:
            pausa = PAUSA
            strani = strani + 1 if r == "errore" else 0
        print(f"{time.strftime('%H:%M:%S')} tentativo {n}: {r}", flush=True)
        if r == "creato":
            return esito("creato")
        if strani >= 3:
            print("Tre errori di fila diversi dalla mancanza di posti: leggi il registro in Oracle, "
                  "Resource Manager > Jobs.")
            return 1
        time.sleep(pausa)
    esito("continua")


if __name__ == "__main__":
    sys.exit(main())
