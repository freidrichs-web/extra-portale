"""Traduzioni in italiano dei testi che il motore immobiliare-it-scraper restituisce in inglese
(l'italiano non è tra le sue lingue). Un valore che non è in tabella resta com'è."""
import re

CONTRATTO = {"sale": "Vendita", "rent": "Affitto", "auction": "Asta"}

CATEGORIA = {
    "Residential": "Residenziale",
    "Lands": "Terreni",
    "Shop - Commercial property": "Negozi e locali commerciali",
    "Offices - Coworking spaces": "Uffici e coworking",
    "Garage - Parking": "Box e posti auto",
    "Buildings": "Palazzi e stabili",
    "Warehouses": "Capannoni",
    "Commercial": "Commerciale",
    "New builds": "Nuove costruzioni",
    "Storage spaces": "Magazzini e depositi",
    "Rooms": "Stanze",
}

TIPOLOGIA = {
    "Apartment": "Appartamento",
    "1-bedroom flat": "Monolocale",
    "2-room flat": "Bilocale",
    "3-room flat": "Trilocale",
    "4-room flat": "Quadrilocale",
    "Penthouse": "Attico",
    "Attic": "Mansarda",
    "Loft": "Loft",
    "Open space": "Open space",
    "Apartment in villa": "Appartamento in villa",
    "Single family villa": "Villa unifamiliare",
    "Two-family villa": "Villa bifamiliare",
    "Multi-family villa": "Villa plurifamiliare",
    "Single-family detached house": "Casa indipendente",
    "Multi-family detached house": "Casa plurifamiliare",
    "Detached house": "Casa indipendente",
    "Terraced house": "Villetta a schiera",
    "Farmhouse": "Rustico",
    "Country house": "Casale",
    "Dairy farm": "Cascina",
    "Farm": "Azienda agricola",
    "Masseria": "Masseria",
    "Maso": "Maso",
    "Chalet": "Chalet",
    "Cabin": "Baita",
    "Refuge": "Rifugio",
    "Inn": "Locanda",
    "Building": "Palazzo - Edificio",
    "Project": "Progetto",
    "New build": "Nuova costruzione",
    "New development": "Nuova costruzione",
    "Building land": "Terreno edificabile",
    "Agricultural land": "Terreno agricolo",
    "Non-buildable land": "Terreno non edificabile",
    "Residential land": "Terreno residenziale",
    "Shops - Commercial properties": "Negozio - Locale commerciale",
    "Shop": "Negozio",
    "Commercial property": "Locale commerciale",
    "Commercial activity": "Attività commerciale",
    "Workshop": "Laboratorio",
    "Office": "Ufficio",
    "Coworking": "Coworking",
    "Warehouse": "Capannone",
    "Garage": "Box",
    "Garage - Car box": "Box auto",
    "Box - garage": "Box - garage",
    "Car - bike parking": "Posto auto - moto",
    "Parking space": "Posto auto",
    "Storage Space": "Magazzino",
    "Storage space": "Magazzino",
    "Storage room": "Deposito",
    "Cellar": "Cantina",
    "Basement": "Cantina",
    "Room": "Stanza",
}

# inizio del titolo ("3-room flat via Roma 5, Centro, Chieti"): frasi più lunghe per prime
_TITOLI = sorted({**TIPOLOGIA, "Shop - Commercial property": "Negozio - Locale commerciale"}.items(),
                 key=lambda kv: -len(kv[0]))

# frasi del resto del titolo; solo minuscole e a parola intera, per non toccare i nomi delle vie
_ORDINALI = {"first": "primo", "second": "secondo", "third": "terzo", "fourth": "quarto", "fifth": "quinto",
             "sixth": "sesto", "seventh": "settimo", "eighth": "ottavo", "ninth": "nono", "tenth": "decimo"}
_FRASI_TITOLO = [
    (r"\bgood condition\b", "in buono stato"),
    (r"\bexcellent condition\b", "in ottimo stato"),
    (r"\bto be refurbished\b", "da ristrutturare"),
    (r"\bfor rent\b", "in affitto"),
    (r"\bfor sale\b", "in vendita"),
    (r"\bat auction\b", "all'asta"),
    (r"\bwith workshop\b", "con laboratorio"),
    (r"\bwith lift\b", "con ascensore"),
    (r"\bwith terrace\b", "con terrazzo"),
    (r"\bwith balcony\b", "con balcone"),
    (r"\bwith garden\b", "con giardino"),
    (r"\b(\d+) rooms\b", r"\1 locali"),
    (r"\braised ground floor\b", "piano rialzato"),
    (r"\bground floor\b", "piano terra"),
    (r"\btop floor\b", "ultimo piano"),
    (r"\bmezzanine floor\b", "ammezzato"),
    (r"\bsemi-basement\b", "seminterrato"),
    (r"\b(" + "|".join(_ORDINALI) + r") floor\b", lambda m: _ORDINALI[m.group(1)] + " piano"),
    (r"\bnew\b", "nuovo"),
]

# piano: sostituzioni nell'ordine (le frasi più lunghe prima di quelle che contengono)
_PIANO = [
    (r"\bRaised ground floor\b", "Piano rialzato"),
    (r"\bGround floor\b", "Piano terra"),
    (r"\bSemi-basement\b", "Seminterrato"),
    (r"\bBasement\b", "Interrato"),
    (r"\bMezzanine floor\b", "Ammezzato"),
    (r"\bMulti-level\b", "Su più livelli"),
    (r"\bTop floor\b", "Ultimo piano"),
    (r"\b(\d+) floors:", r"\1 piani:"),
    (r"\bfrom (.+?) to ", r"da \1 a "),
    (r"° floor\b", "° piano"),
    (r", with lift\b", ", con ascensore"),
    (r"\bwith lift\b", "con ascensore"),
]


def contratto(v):
    return CONTRATTO.get(v, v) if v else v


def categoria(v):
    return CATEGORIA.get(v, v) if v else v


def tipologia(v):
    return TIPOLOGIA.get(v, v) if v else v


def piano(v):
    if not v:
        return v
    for a, b in _PIANO:
        v = re.sub(a, b, v)
    return v


def titolo(v):
    if not v:
        return v
    for en, it in _TITOLI:
        if v.lower().startswith(en.lower()) and (len(v) == len(en) or not v[len(en)].isalnum()):
            v = it + v[len(en):]
            break
    for a, b in _FRASI_TITOLO:
        v = re.sub(a, b, v)
    return v


def traduci_riga(r, col):
    """r: riga del CSV (lista), col: {nome colonna: indice}. Traduce sul posto e la restituisce."""
    for nome, f in (("Contratto", contratto), ("Categoria", categoria), ("Tipologia", tipologia),
                    ("Piano", piano), ("Titolo", titolo)):
        i = col.get(nome)
        if i is not None and i < len(r) and r[i]:
            r[i] = f(r[i])
    return r
