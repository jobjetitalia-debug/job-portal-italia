
import csv
import hashlib
import json
import logging
import os
import re
import time
import unicodedata
import xml.etree.ElementTree as ET

from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse, urldefrag

import certifi
import requests
from bs4 import BeautifulSoup
from google import genai
from google.genai import types
from pydantic import BaseModel, Field


# ============================================================
# CONFIGURAZIONE

# Test controllato GitHub Actions: esecuzione limitata alle aziende campione.
# ============================================================

MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
CACHE_VERSION = "3"  # Incrementare quando cambiano prompt, normalizzazioni o regole di classificazione.

MAX_OFFERTE = int(os.getenv("MAX_OFFERTE_PER_AZIENDA", "10"))
# Analizza più candidati per trovare offerte europee oltre i primi risultati.
MAX_CANDIDATI_PER_AZIENDA = max(MAX_OFFERTE * 3, 15)
TIMEOUT = int(os.getenv("HTTP_TIMEOUT", "20"))
PAUSA = float(os.getenv("PAUSA_RICHIESTE", "0.5"))
# Gemini Free consente 15 richieste/minuto: manteniamo un margine di sicurezza.
GEMINI_MIN_INTERVAL = float(os.getenv("GEMINI_MIN_INTERVAL", "4.5"))
ULTIMA_CHIAMATA_GEMINI = 0.0
CLIENT_GEMINI_ATTIVO = None
CLIENT_GEMINI_RISERVA = None
ASHBY_JOB_CACHE = {}
WORKDAY_JOB_CACHE = {}
GREENHOUSE_JOB_CACHE = {}
ORACLE_JOB_CACHE = {}
SMARTRECRUITERS_JOB_CACHE = {}
PHENOM_JOB_CACHE = {}

INPUT_FILE = Path("aziende_target.csv")
OUTPUT_FILE = Path("data/offerte_classificate.csv")
DATABASE_FILE = Path("data/database_offerte.csv")
SCARTI_CACHE_FILE = Path("data/classificazioni_scartate.json")
CACHE_VALIDE_FILE = Path("data/classificazioni_valide.json")
LOG_FILE = Path("data/scraper.log")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-GB,en;q=0.9,it-IT,it;q=0.8",
    "Upgrade-Insecure-Requests": "1",
}

CAMPI_CSV = [
    "id_offerta",
    "data_pubblicazione",
    "ultimo_controllo",
    "attiva",
    "azienda",
    "titolo_offerta",
    "url_annuncio",
    "fonte_careers",
    "stato_paese",
    "citta",
    "modalita_lavoro",
    "industry",
    "dipartimento",
    "livello_seniority",
    "tipo_contratto",
    "orario_lavoro",
    "ral_min_eur",
    "ral_max_eur",
    "ral_fascia",
    "hash_contenuto",
]


# ============================================================
# PAESI EUROPEI
# ============================================================

PAESI_EUROPEI = {
    "albania",
    "andorra",
    "austria",
    "belarus",
    "bielorussia",
    "belgio",
    "belgium",
    "bosnia",
    "bosnia ed erzegovina",
    "bosnia and herzegovina",
    "bulgaria",
    "citta del vaticano",
    "england",
    "scotland",
    "wales",
    "northern ireland",
    "republic of ireland",
    "the netherlands",
    "turkiye",
    "russian federation",
    "republic of moldova",
    "republic of north macedonia",
    "croazia",
    "croatia",
    "cipro",
    "cyprus",
    "repubblica ceca",
    "czech republic",
    "czechia",
    "danimarca",
    "denmark",
    "estonia",
    "finlandia",
    "finland",
    "francia",
    "france",
    "germania",
    "germany",
    "grecia",
    "greece",
    "ungheria",
    "hungary",
    "islanda",
    "iceland",
    "irlanda",
    "ireland",
    "italia",
    "italy",
    "kosovo",
    "lettonia",
    "latvia",
    "liechtenstein",
    "lituania",
    "lithuania",
    "lussemburgo",
    "luxembourg",
    "malta",
    "moldavia",
    "moldova",
    "monaco",
    "montenegro",
    "paesi bassi",
    "olanda",
    "netherlands",
    "north macedonia",
    "macedonia del nord",
    "norvegia",
    "norway",
    "polonia",
    "poland",
    "portogallo",
    "portugal",
    "romania",
    "russia",
    "san marino",
    "serbia",
    "slovacchia",
    "slovakia",
    "slovenia",
    "spagna",
    "spain",
    "svezia",
    "sweden",
    "svizzera",
    "switzerland",
    "turchia",
    "turkey",
    "ucraina",
    "ukraine",
    "regno unito",
    "united kingdom",
    "uk",
    "gran bretagna",
    "great britain",
    "vaticano",
    "vatican city",
    "georgia",
}


def normalizza_paese(paese):
    paese = unicodedata.normalize("NFKD", paese or "")
    paese = "".join(
        carattere
        for carattere in paese
        if not unicodedata.combining(carattere)
    )

    paese = paese.lower().strip()
    paese = re.sub(r"\s+", " ", paese)

    return paese


def paese_europeo(paese):
    """
    Accetta esclusivamente un Paese riconosciuto
    nell'elenco europeo.

    Non considera 'Europa', 'Worldwide' o 'Remote'
    come Paesi verificati.
    """

    paese = normalizza_paese(paese)

    if not paese:
        return False


    return paese in PAESI_EUROPEI


PAESI_CANONICI = {
    "italy": "Italia", "italia": "Italia", "germany": "Germania", "germania": "Germania",
    "spain": "Spagna", "spagna": "Spagna", "france": "Francia", "francia": "Francia",
    "luxembourg": "Lussemburgo", "lussemburgo": "Lussemburgo",
    "netherlands": "Paesi Bassi", "paesi bassi": "Paesi Bassi", "holland": "Paesi Bassi",
    "united kingdom": "Regno Unito", "uk": "Regno Unito", "great britain": "Regno Unito",
    "switzerland": "Svizzera", "svizzera": "Svizzera", "sweden": "Svezia", "svezia": "Svezia",
    "denmark": "Danimarca", "danimarca": "Danimarca", "ireland": "Irlanda", "irlanda": "Irlanda",
    "portugal": "Portogallo", "portogallo": "Portogallo", "belgium": "Belgio", "belgio": "Belgio",
    "austria": "Austria", "poland": "Polonia", "polonia": "Polonia", "romania": "Romania",
    "norway": "Norvegia", "norvegia": "Norvegia", "finland": "Finlandia", "finlandia": "Finlandia",
    "czechia": "Repubblica Ceca", "czech republic": "Repubblica Ceca",
    "slovakia": "Slovacchia", "slovacchia": "Slovacchia", "croatia": "Croazia", "croazia": "Croazia",
    "greece": "Grecia", "grecia": "Grecia", "hungary": "Ungheria", "ungheria": "Ungheria",
    "iceland": "Islanda", "islanda": "Islanda", "estonia": "Estonia", "latvia": "Lettonia",
    "lithuania": "Lituania", "bulgaria": "Bulgaria", "slovenia": "Slovenia",
    "ukraine": "Ucraina", "ucraina": "Ucraina", "serbia": "Serbia",
    "bosnia and herzegovina": "Bosnia ed Erzegovina", "montenegro": "Montenegro",
    "north macedonia": "Macedonia del Nord", "malta": "Malta", "cyprus": "Cipro",
    "albania": "Albania", "andorra": "Andorra", "monaco": "Monaco",
    "san marino": "San Marino", "liechtenstein": "Liechtenstein", "kosovo": "Kosovo",
    "moldova": "Moldavia", "moldavia": "Moldavia", "belarus": "Bielorussia",
    "bielorussia": "Bielorussia", "russia": "Russia", "bosnia": "Bosnia ed Erzegovina",
    "bosnia ed erzegovina": "Bosnia ed Erzegovina",
    "bosnia and herzegovina": "Bosnia ed Erzegovina",
    "turkey": "Turchia", "turkiye": "Turchia", "georgia": "Georgia",
    "england": "Regno Unito", "scotland": "Regno Unito", "wales": "Regno Unito",
    "northern ireland": "Regno Unito", "united kingdom of great britain and northern ireland": "Regno Unito",
    "republic of ireland": "Irlanda", "the netherlands": "Paesi Bassi",
    "russian federation": "Russia", "republic of moldova": "Moldavia",
    "republic of north macedonia": "Macedonia del Nord",
    "vaticano": "Città del Vaticano", "vatican city": "Città del Vaticano",
    "citta del vaticano": "Città del Vaticano",
}
CITTA_CANONICHE = {
    "milan": "Milano", "milano": "Milano", "rome": "Roma", "roma": "Roma",
    "turin": "Torino", "naples": "Napoli", "florence": "Firenze", "venice": "Venezia",
    "genoa": "Genova", "berlin": "Berlino", "munich": "Monaco di Baviera",
    "münchen": "Monaco di Baviera", "paris": "Parigi", "london": "Londra",
    "barcelona": "Barcellona", "amsterdam": "Amsterdam", "brussels": "Bruxelles",
    "zurich": "Zurigo", "geneva": "Ginevra", "lisbon": "Lisbona", "dublin": "Dublino",
    "luxembourg": "Lussemburgo", "stockholm": "Stoccolma", "copenhagen": "Copenaghen",
    "vienna": "Vienna", "prague": "Praga", "warsaw": "Varsavia", "athens": "Atene",
}
INDUSTRY_CANONICHE = {
    "energy & utilities": "Energia e servizi pubblici", "energia & utilities": "Energia e servizi pubblici",
    "finance & banking": "Finanza e servizi bancari", "tech & consulenza": "Tecnologia e consulenza",
    "fashion & luxury": "Moda e lusso", "moda & luxury": "Moda e lusso",
    "pharma & healthcare": "Farmaceutico e salute", "farmaceutico & healthcare": "Farmaceutico e salute",
    "aerospace & defense": "Aerospazio e difesa", "aerospazio & difesa": "Aerospazio e difesa",
    "food & beverage": "Alimentare e bevande", "retail & gdo": "Retail e grande distribuzione",
    "manufacturing & industry": "Manifatturiero e industria",
}
DIPARTIMENTI_CANONICI = {
    "engineering / it": "Ingegneria e IT", "engineering": "Ingegneria e IT",
    "data & ai": "Dati e intelligenza artificiale", "product": "Prodotto",
    "design / ux": "Design e UX", "sales & business dev": "Vendite e sviluppo commerciale",
    "marketing": "Marketing", "finance & accounting": "Finanza e contabilità",
    "legal & compliance": "Legale e compliance", "operations & hr": "Operations e risorse umane",
    "customer support": "Assistenza clienti", "supply chain & procurement": "Acquisti e supply chain",
}
def normalizza_paese_output(paese):
    return PAESI_CANONICI.get(normalizza_paese(paese), (paese or "").strip())
def normalizza_citta(citta):
    valore = normalizza_testo(citta)
    chiave = unicodedata.normalize("NFKC", valore).casefold()
    chiave_principale = chiave.split(",", 1)[0].strip()
    return CITTA_CANONICHE.get(chiave_principale, valore)
def normalizza_industry(industry):
    valore = normalizza_testo(industry)
    return INDUSTRY_CANONICHE.get(valore.casefold(), valore or "Altro / Non specificato")
def normalizza_dipartimento(dipartimento):
    valore = normalizza_testo(dipartimento)
    return DIPARTIMENTI_CANONICI.get(valore.casefold(), valore or "Altro / Non specificato")
def normalizza_modalita(modalita):
    chiave = normalizza_testo(modalita).casefold().replace("-", " ")
    alias = {"remote": "Da remoto", "remoto": "Da remoto", "da remoto": "Da remoto", "fully remote": "Da remoto",
             "hybrid": "Ibrido", "ibrido": "Ibrido", "on site": "In sede",
             "onsite": "In sede", "in office": "In sede", "in sede": "In sede"}
    return alias.get(chiave, "Non specificata")
def normalizza_seniority(seniority):
    valore = normalizza_testo(seniority)
    chiave = valore.casefold().replace("-", " ").replace("_", " ")
    alias = {"entry level": "Entry level", "graduate": "Graduate", "intern": "Internship",
             "internship": "Internship", "stage": "Stage", "junior": "Junior", "mid": "Mid",
             "mid level": "Mid", "intermediate": "Mid", "senior": "Senior", "lead": "Lead",
             "manager": "Manager", "director": "Director", "executive": "Executive"}
    return alias.get(chiave, "Non specificato" if not valore else valore)
def normalizza_contratto(contratto):
    valore = normalizza_testo(contratto)
    chiave = valore.casefold().replace("-", " ")
    alias = {"permanent": "Tempo indeterminato", "permanent contract": "Tempo indeterminato",
             "full time": "Non specificato", "part time": "Non specificato",
             "tempo indeterminato": "Tempo indeterminato", "fixed term": "Tempo determinato",
             "temporary": "Tempo determinato", "tempo determinato": "Tempo determinato",
             "internship": "Stage", "intern": "Stage", "stage": "Stage",
             "apprenticeship": "Apprendistato", "apprendistato": "Apprendistato",
             "freelance": "Freelance", "contractor": "Consulenza", "consulting": "Consulenza",
             "p.iva": "P.IVA", "partita iva": "P.IVA"}
    return alias.get(chiave, "Non specificato" if not valore else valore)
def normalizza_orario(orario):
    valore = normalizza_testo(orario)
    chiave = valore.casefold().replace("-", " ")
    alias = {"full time": "Tempo pieno", "fulltime": "Tempo pieno",
             "part time": "Part-time", "parttime": "Part-time", "shift": "Su turni",
             "shifts": "Su turni", "flexible": "Flessibile"}
    return alias.get(chiave, "Non specificato" if not valore else valore)
def hash_contenuto_offerta(azienda, industry, paese, testo):
    elementi = (
        CACHE_VERSION,
        normalizza_testo(azienda),
        normalizza_testo(industry),
        normalizza_testo(paese),
        normalizza_testo(testo)[:18000],
    )
    base = "|".join(elementi)
    return hashlib.sha256(base.encode("utf-8")).hexdigest()


PAESI_EXTRA_EUROPEI = {
    "saudi arabia", "arabia saudita", "chile", "cile", "china", "cina",
    "brazil", "brasile", "united states", "usa", "u.s.a.", "canada",
    "india", "singapore", "japan", "giappone", "south korea", "corea del sud",
    "united arab emirates", "uae", "emirati arabi uniti", "qatar",
    "kuwait", "mexico", "messico", "argentina", "colombia", "peru",
    "australia", "new zealand", "nuova zelanda", "south africa", "sudafrica",
    "egypt", "egitto", "morocco", "marocco", "israel", "israele",
}
CITTA_EXTRA_EUROPA = {
    "riyadh": "Saudi Arabia",
    "dalian": "China",
    "sao leopoldo": "Brazil",
}


def data_pubblicazione_workday(url):
    cached = WORKDAY_JOB_CACHE.get(pulisci_url(url), {})
    valore = cached.get("postedOn") or cached.get("postedDate") or cached.get("datePosted") or ""
    return normalizza_data(valore)


def workday_localita_fuori_europa(url):
    """True solo quando i metadati Workday indicano con chiarezza una sede extraeuropea."""
    cached = WORKDAY_JOB_CACHE.get(pulisci_url(url), {})
    localita = " ".join(str(cached.get(k) or "") for k in (
        "locationsText", "location", "locations"
    )).casefold()
    path = urlparse(url).path.casefold()
    if not localita:
        localita = path.replace("-", " ").replace("/", " ")

    # Una località europea esplicita prevale: non scartare ruoli multi-sede.
    if any(paese in localita for paese in PAESI_EUROPEI):
        return False
    if any(paese in localita for paese in PAESI_EXTRA_EUROPEI):
        return True
    for citta, paese in CITTA_EXTRA_EUROPA.items():
        if re.search(r"\b" + re.escape(citta) + r"\b", localita):
            return True
    return False


def normalizza_data(valore, oggi=None):
    valore = normalizza_testo(valore)
    if not valore:
        return ""

    riferimento = oggi or datetime.now(timezone.utc).date()
    testo = valore.casefold().strip()

    if testo in {"today", "posted today", "oggi", "pubblicato oggi"}:
        return riferimento.isoformat()
    if testo in {"yesterday", "posted yesterday", "ieri", "pubblicato ieri"}:
        return (riferimento - timedelta(days=1)).isoformat()

    relativo = re.search(
        r"(?:posted\s+)?(\d+)\+?\s+(day|days|week|weeks|month|months)\s+ago",
        testo,
    )
    if relativo:
        numero = int(relativo.group(1))
        unita = relativo.group(2)
        giorni = numero * (7 if unita.startswith("week") else 30 if unita.startswith("month") else 1)
        return (riferimento - timedelta(days=giorni)).isoformat()

    try:
        return datetime.fromisoformat(valore.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        pass
    for formato in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(valore[:10], formato).date().isoformat()
        except ValueError:
            continue
    return ""


# ============================================================
# LOGGING
# ============================================================

LOG_FILE.parent.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(),
    ],
)

log = logging.getLogger("JobJet")


# ============================================================
# ERRORI
# ============================================================

class ErroreGemini(RuntimeError):
    pass


# ============================================================
# MODELLO DATI
# ============================================================

class OffertaClassificata(BaseModel):

    is_job_offer: bool = Field(
        description="True solo per una posizione lavorativa concreta."
    )

    motivo_scarto: str = Field(
        default="",
        description="Se is_job_offer è false, spiega in una frase quale evidenza manca o perché la pagina non è un annuncio."
    )

    titolo_offerta: str = ""

    data_pubblicazione: str | None = None

    stato_paese: str | None = None

    citta: str | None = None

    modalita_lavoro: str = "Non specificata"

    industry: str = "Altro / Non specificato"

    dipartimento: str = "Altro / Non specificato"

    livello_seniority: str | None = None

    tipo_contratto: str | None = None

    orario_lavoro: str = "Non specificato"

    ral_min_eur: int | None = None

    ral_max_eur: int | None = None


# ============================================================
# NORMALIZZAZIONE TESTO E URL
# ============================================================

def normalizza_testo(testo):
    testo = unicodedata.normalize("NFKC", testo or "")
    testo = re.sub(r"\s+", " ", testo)
    return testo.strip()


def pulisci_url(url):
    return urldefrag(url.strip())[0].rstrip("/")


def id_stabile(url):
    digest = hashlib.sha256(
        pulisci_url(url).encode("utf-8")
    ).hexdigest()[:14]

    return "JJ-" + digest.upper()


# ============================================================
# HTTP E CERTIFICATI SSL
# ============================================================

SESSION = requests.Session()
SESSION.headers.update(HEADERS)

# Mantiene attiva la verifica SSL utilizzando il bundle CA.
SESSION.verify = certifi.where()


def scarica_pagina(url):

    ultimo_errore = None

    for tentativo in range(3):

        try:
            response = SESSION.get(
                url,
                timeout=TIMEOUT,
                allow_redirects=True,
            )

            if response.status_code in (403, 404):
                log.warning(
                    "Pagina non accessibile (%s): %s",
                    response.status_code,
                    url,
                )
                return None, None

            if response.status_code == 429:

                attesa = 10 * (tentativo + 1)

                log.warning(
                    "Limite richieste 429. Attesa %s secondi: %s",
                    attesa,
                    url,
                )

                time.sleep(attesa)
                continue

            response.raise_for_status()

            html = response.text

            soup = BeautifulSoup(html, "html.parser")

            for tag in soup([
                "script",
                "style",
                "noscript",
                "svg",
                "footer",
                "nav",
            ]):
                tag.decompose()

            testo = "\n".join(
                riga.strip()
                for riga in soup.get_text("\n").splitlines()
                if riga.strip()
            )

            return html, testo

        except requests.RequestException as exc:

            ultimo_errore = exc

            log.warning(
                "Errore download %s: %s",
                url,
                exc,
            )

            time.sleep(2 ** tentativo)

    log.warning(
        "Download non riuscito: %s | %s",
        url,
        ultimo_errore,
    )

    return None, None


# ============================================================
# DATA PUBBLICAZIONE
# ============================================================

def estrai_data_pubblicazione(html):

    if not html:
        return ""

    soup = BeautifulSoup(html, "html.parser")

    selettori = [
        ("meta", {"property": "article:published_time"}),
        ("meta", {"name": "datePublished"}),
        ("meta", {"itemprop": "datePublished"}),
        ("meta", {"name": "publication_date"}),
    ]

    for tag, attrs in selettori:

        elemento = soup.find(tag, attrs=attrs)

        if elemento:

            valore = elemento.get("content", "")

            if valore:

                try:
                    data = datetime.fromisoformat(
                        valore.replace("Z", "+00:00")
                    )

                    return data.date().isoformat()

                except ValueError:
                    pass

    def cerca_jobposting(elemento):

        if isinstance(elemento, list):

            for item in elemento:

                risultato = cerca_jobposting(item)

                if risultato:
                    return risultato

        if isinstance(elemento, dict):

            tipo = elemento.get("@type", [])

            if isinstance(tipo, str):
                tipo = [tipo]

            if (
                "JobPosting" in tipo
                and elemento.get("datePosted")
            ):
                return str(elemento["datePosted"])[:10]

            for valore in elemento.values():

                if isinstance(valore, (dict, list)):

                    risultato = cerca_jobposting(valore)

                    if risultato:
                        return risultato

        return ""

    for script in soup.find_all(
        "script",
        type="application/ld+json",
    ):

        try:

            dati = json.loads(
                script.string or script.get_text()
            )

            risultato = cerca_jobposting(dati)

            if risultato:
                return risultato

        except (ValueError, TypeError):
            continue

    return ""


# ============================================================
# RAL
# ============================================================

def converti_importo(numero):

    numero = str(numero).strip().replace(" ", "")

    if not numero:
        return None

    numero = re.sub(r"[^\d.,]", "", numero)

    if not numero:
        return None

    if "." in numero and "," in numero:

        if numero.rfind(",") > numero.rfind("."):
            numero = numero.replace(".", "").replace(",", ".")

        else:
            numero = numero.replace(",", "")

    elif "." in numero:

        parti = numero.split(".")

        if len(parti[-1]) == 3:
            numero = "".join(parti)

    elif "," in numero:

        parti = numero.split(",")

        if len(parti[-1]) == 3:
            numero = "".join(parti)

        else:
            numero = numero.replace(",", ".")

    try:

        valore = float(numero)

        if valore < 1000:
            return None

        return int(round(valore))

    except ValueError:
        return None


def estrai_ral_regex(testo):

    testo = normalizza_testo(testo).lower()

    # Intervalli espressi in migliaia.

    match = re.search(
        r"(\d{2,3}(?:[.,]\d+)?)\s*k\s*[-–]\s*"
        r"(\d{2,3}(?:[.,]\d+)?)\s*k",
        testo,
    )

    if match:

        minimo = int(
            float(match.group(1).replace(",", ".")) * 1000
        )

        massimo = int(
            float(match.group(2).replace(",", ".")) * 1000
        )

        return minimo, massimo

    # Intervalli in euro: accetta il simbolo valuta su entrambi i valori.
    match = re.search(
        r"(?:ral|salary|gross|stipendio|compenso|retribuzione)"
        r".{0,100}?"
        r"(\d{1,3}(?:[.,]\d{3})+)"
        r"\s*(?:€|eur|euro)?\s*[-–]\s*"
        r"(\d{1,3}(?:[.,]\d{3})+)",
        testo,
    )
    if match:
        minimo = converti_importo(match.group(1))
        massimo = converti_importo(match.group(2))
        if minimo and massimo:
            return minimo, massimo

    # Mensile convertibile solo se sono indicate le mensilità.

    match = re.search(
        r"(\d{1,2}(?:[.,]\d{3})*)\s*€?\s*"
        r"(?:euro)?\s*(?:al mese|/mese|mensili|monthly)"
        r".{0,40}?"
        r"(?:x|per|×)?\s*(12|13|14)\s*mensilit",
        testo,
    )

    if match:

        importo = converti_importo(match.group(1))

        if importo:
            return importo * int(match.group(2)), None

    # Importo annuale esplicito, sia con valuta prima sia dopo il numero.
    match = re.search(
        r"(?:ral|salary|gross salary|annual salary|"
        r"stipendio annuo lordo|retribuzione annua lorda|"
        r"compenso annuo|annual gross)"
        r".{0,60}?"
        r"(?:€|eur|euro)?\s*"
        r"(\d{1,3}(?:[.,]\d{3})+|\d{4,6})\s*(?:€|eur|euro)?",
        testo,
    )
    if match:
        contesto_successivo = testo[match.end():match.end() + 24]
        if not re.search(r"(?:al mese|mensile|monthly|per month|/month)", contesto_successivo):
            importo = converti_importo(match.group(1))
            if importo:
                return importo, None

    return None, None


def valida_importo_ral(importo):
    if importo is None:
        return None
    try:
        valore = int(importo)
    except (TypeError, ValueError):
        return None
    # Evita valori mensili scambiati per annuali e importi palesemente errati.
    return valore if 1000 <= valore <= 1000000 else None


def calcola_fascia_ral(minimo, massimo):

    if minimo is not None and massimo is not None:
        valore = (float(minimo) + float(massimo)) / 2
    else:
        valore = massimo if massimo is not None else minimo

    if valore is None:
        return "Non specificata"

    if valore < 25000:
        return "< 25.000 €"

    if valore <= 35000:
        return "25.000 - 35.000 €"

    if valore <= 45000:
        return "35.000 - 45.000 €"

    if valore <= 60000:
        return "45.000 - 60.000 €"

    return "> 60.000 €"


# ============================================================
# SCOPERTA LINK
# ============================================================

PAROLE_JOB = (
    "job",
    "jobs",
    "jobdetail",
    "position",
    "positions",
    "vacancy",
    "vacancies",
    "opening",
    "openings",
    "requisition",
    "career-opportunity",
    "gh_jid",
    "lever.co",
    "greenhouse.io",
    "myworkdayjobs",
    "successfactors",
)

PAROLE_ESCLUSE = (
    "login",
    "privacy",
    "cookie",
    "terms",
    "legal",
    "spontaneous",
    "candidatura-spontanea",
    "students",
    "internship-program-info",
    "about-us",
    "press",
    "news",
    "blog",
)


def estrai_url_jobposting_jsonld(base_url, html):
    """
    Recupera URL di annunci dai dati strutturati JobPosting.
    Molti ATS pubblicano questi dati anche quando i link HTML
    sono generati via JavaScript o non contengono parole chiave.
    """
    if not html:
        return []

    soup = BeautifulSoup(html, "html.parser")
    risultati = []
    visti = set()

    def visita(dato):
        if isinstance(dato, list):
            for elemento in dato:
                visita(elemento)
            return

        if not isinstance(dato, dict):
            return

        tipo = dato.get("@type", [])
        if isinstance(tipo, str):
            tipi = [tipo]
        else:
            tipi = tipo or []

        if any(str(x).casefold() == "jobposting" for x in tipi):
            candidati = [
                dato.get("url"),
                dato.get("mainEntityOfPage"),
            ]
            for candidato in candidati:
                if isinstance(candidato, dict):
                    candidato = candidato.get("@id") or candidato.get("url")
                if isinstance(candidato, str) and candidato.strip():
                    url = pulisci_url(urljoin(base_url, candidato.strip()))
                    parsed = urlparse(url)
                    if parsed.scheme in ("http", "https") and url not in visti:
                        visti.add(url)
                        risultati.append(url)

        for valore in dato.values():
            if isinstance(valore, (dict, list)):
                visita(valore)

    for script in soup.find_all("script", type="application/ld+json"):
        try:
            visita(json.loads(script.string or script.get_text()))
        except (ValueError, TypeError):
            continue

    return risultati


def is_workday_url(url):
    host = urlparse(url).netloc.lower()
    return bool(re.match(r"^[a-z0-9-]+\.wd[0-9]+\.myworkdayjobs\.com$", host))


def is_job_detail_url(url):
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    path = parsed.path.rstrip("/").lower()
    segmenti = [parte for parte in path.split("/") if parte]
    if not segmenti:
        return False

    # Recruitee pubblica i singoli annunci nel percorso /o/{slug}.
    if host.endswith(".recruitee.com") and len(segmenti) >= 2 and segmenti[0] == "o":
        return True

    pagine_informative = {
        "about", "about-us", "benefits", "perks-and-benefits", "culture",
        "our-culture", "life-at", "life-at-company", "faq", "contact",
        "locations", "our-team", "diversity", "inclusion", "students",
        "graduates", "events", "interview-process", "hiring-process",
        "recruitment-process", "how-we-hire", "working-here",
        "home", "teams", "being-enel", "jobopenings", "searchjobs", "jobsearch",
    }
    if segmenti[-1] in pagine_informative:
        return False
    # Le pagine JobOpenings* di Enel sono elenchi/filtri per area,
    # non annunci individuali; gli annunci hanno invece /JobDetail/{id}.
    if any(segmento.startswith("jobopenings") for segmento in segmenti):
        return False

    contenitori = {
        "jobs", "job", "careers", "career", "positions", "position",
        "openings", "opening", "roles", "role", "vacancies", "vacancy",
        "opportunities", "job-offers", "our-job-offers",
    }
    if path in {"/jobs", "/job", "/careers", "/career", "/positions", "/openings", "/roles"}:
        return False

    # Board ATS con URL individuali senza la parola /job/ nel percorso.
    if "jobs.smartrecruiters.com" in host:
        return len(segmenti) >= 2 and segmenti[-1] not in contenitori
    if "jobs.ashbyhq.com" in host:
        return len(segmenti) >= 2 and segmenti[-1] not in contenitori
    if "jobs.lever.co" in host or "hire.trakstar.com" in host:
        return len(segmenti) >= 2 and segmenti[-1] not in contenitori
    if "boards.greenhouse.io" in host:
        return "jobs" in segmenti and segmenti[-1] not in contenitori
    if "myworkdayjobs.com" in host:
        return "job" in segmenti and segmenti[-1] != "job"
    if "jobs.deel.com" in host:
        return "job-details" in segmenti

    # Esclude le pagine contenitore, i filtri e le landing Careers.
    if segmenti[-1] in contenitori:
        return False
    if any(segmento in {"job", "jobs", "position", "positions", "opening", "openings",
                        "role", "roles", "vacancy", "vacancies", "opportunities", "job-offers", "our-job-offers"}
           for segmento in segmenti[:-1]):
        return True
    if any(segmento in {"career", "careers"} for segmento in segmenti[:-1]) and len(segmenti) >= 2:
        return True

    query = parsed.query.lower()
    return any(chiave in query for chiave in ("jobid=", "job_id=", "gh_jid=", "requisitionid="))


def parse_oracle_site(url):
    """Estrae tenant e siteNumber da un URL Oracle Recruiting Candidate Experience."""
    match = re.match(
        r"^(https?://[^/]+)/hcmUI/CandidateExperience/[^/]+/sites/([^/?#]+)",
        url,
        re.IGNORECASE,
    )
    if not match:
        return None, None
    return match.group(1), match.group(2)


def is_oracle_url(url):
    origin, site = parse_oracle_site(url)
    return bool(origin and site and "oraclecloud.com" in urlparse(origin).netloc.lower())


def scopri_link_offerte_oracle(base_url):
    """
    Usa l'API pubblica Candidate Experience di Oracle HCM.
    Recupera prima l'elenco delle posizioni e conserva i metadati
    per evitare richieste HTTP inutili durante la classificazione.
    """
    origin, site = parse_oracle_site(base_url)
    if not origin or not site or "oraclecloud.com" not in urlparse(origin).netloc.lower():
        return []

    api_url = origin + "/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
    finder = (
        f"findReqs;siteNumber={site},limit={MAX_CANDIDATI_PER_AZIENDA},"
        "offset=0,sortBy=POSTING_DATES_DESC"
    )
    try:
        response = SESSION.get(
            api_url,
            params={
                "onlyData": "true",
                "expand": "requisitionList.secondaryLocations",
                "finder": finder,
            },
            timeout=TIMEOUT,
            headers={"Accept": "application/json"},
        )
        response.raise_for_status()
        payload = response.json()
        items = payload.get("items") or []
        if not items:
            log.warning("Oracle Candidate Experience: nessun blocco risultati per %s", base_url)
            return []

        blocco = items[0]
        jobs = blocco.get("requisitionList") or []
        risultati = []
        for job in jobs:
            job_id = str(job.get("Id") or "").strip()
            if not job_id:
                continue
            url = pulisci_url(
                f"{origin}/hcmUI/CandidateExperience/en/sites/{site}/job/{job_id}"
            )
            ORACLE_JOB_CACHE[url] = {
                "origin": origin,
                "site": site,
                "job": job,
                "detail": None,
            }
            risultati.append(url)
        log.info(
            "Oracle Candidate Experience %s: %s annunci individuati (totale board: %s)",
            site,
            len(risultati),
            blocco.get("TotalJobsCount", "n/d"),
        )
        return risultati[:MAX_CANDIDATI_PER_AZIENDA]
    except (requests.RequestException, ValueError, AttributeError, KeyError) as exc:
        log.warning("Oracle Candidate Experience non disponibile per %s: %s", base_url, exc)
        return []


def recupera_dati_annuncio_oracle(url):
    """Recupera descrizione e metadati di un annuncio Oracle Recruiting Cloud."""
    chiave = pulisci_url(url)
    cached = ORACLE_JOB_CACHE.get(chiave)
    if not cached:
        origin, site = parse_oracle_site(url)
        match = re.search(r"/job/([^/?#]+)", urlparse(url).path, re.IGNORECASE)
        if not origin or not site or not match:
            return ""
        cached = {"origin": origin, "site": site, "job": {}, "detail": None}
        ORACLE_JOB_CACHE[chiave] = cached

    job = cached.get("job") or {}
    detail = cached.get("detail")
    if detail is None:
        match = re.search(r"/job/([^/?#]+)", urlparse(url).path, re.IGNORECASE)
        if not match:
            return ""
        job_id = match.group(1)
        api_url = cached["origin"] + "/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
        try:
            response = SESSION.get(
                api_url,
                params={
                    "onlyData": "true",
                    "expand": "all",
                    "finder": f'ById;Id="{job_id}",siteNumber={cached["site"]}',
                },
                timeout=TIMEOUT,
                headers={"Accept": "application/json"},
            )
            response.raise_for_status()
            items = response.json().get("items") or []
            detail = items[0] if items else {}
            cached["detail"] = detail
        except (requests.RequestException, ValueError, AttributeError, KeyError) as exc:
            log.warning("Oracle: dettaglio annuncio non recuperato %s: %s", url, exc)
            return ""

    if not detail:
        log.info("Oracle: annuncio non più disponibile o dettaglio vuoto | %s", url)
        return ""

    descrizioni = []
    for campo in (
        "ExternalDescriptionStr",
        "ExternalResponsibilitiesStr",
        "ExternalQualificationsStr",
    ):
        valore = detail.get(campo) or ""
        if valore:
            descrizioni.append(
                BeautifulSoup(str(valore), "html.parser").get_text(" ", strip=True)
            )

    campi = {
        "Titolo": detail.get("Title") or job.get("Title") or "",
        "Località": detail.get("PrimaryLocation") or job.get("PrimaryLocation") or "",
        "Paese": detail.get("PrimaryLocationCountry") or job.get("PrimaryLocationCountry") or "",
        "Dipartimento": detail.get("JobFunction") or detail.get("Category") or job.get("JobFunction") or "",
        "Famiglia professionale": detail.get("JobFamily") or job.get("JobFamily") or "",
        "Modalità di lavoro": detail.get("WorkplaceType") or job.get("WorkplaceType") or "",
        "Data pubblicazione": detail.get("ExternalPostedStartDate") or job.get("PostedDate") or "",
        "Descrizione": " ".join(descrizioni) or detail.get("ShortDescriptionStr") or job.get("ShortDescriptionStr") or "",
    }
    testo = "\n".join(f"{nome}: {valore}" for nome, valore in campi.items() if valore)
    if len(testo) < 80:
        log.warning("Oracle: contenuto insufficiente per %s", url)
        return ""
    log.info("Oracle metadata recuperati | titolo=%s | testo=%s caratteri", campi["Titolo"], len(testo))
    return testo


def data_pubblicazione_oracle(url):
    cached = ORACLE_JOB_CACHE.get(pulisci_url(url), {})
    detail = cached.get("detail") or {}
    job = cached.get("job") or {}
    return normalizza_data(
        detail.get("ExternalPostedStartDate")
        or job.get("PostedDate")
        or ""
    )


def scopri_link_offerte_smartrecruiters(base_url):
    """
    Recupera le offerte dal feed pubblico SmartRecruiters.
    Le pagine careers.* sono spesso renderizzate via JavaScript e non
    espongono i link degli annunci nel markup iniziale.
    """
    parsed = urlparse(base_url)
    host = parsed.netloc.lower()
    if host not in {"careers.smartrecruiters.com", "www.careers.smartrecruiters.com",
                    "jobs.smartrecruiters.com", "www.jobs.smartrecruiters.com"}:
        return []

    parti = [p for p in parsed.path.split("/") if p]
    if not parti:
        return []
    company = parti[0]
    if company.lower() in {"jobs", "search", "careers"}:
        return []

    api_url = f"https://api.smartrecruiters.com/v1/companies/{company}/postings"
    risultati = []
    offset = 0
    try:
        while len(risultati) < MAX_CANDIDATI_PER_AZIENDA:
            response = SESSION.get(
                api_url,
                params={"limit": 100, "offset": offset},
                timeout=TIMEOUT,
                headers={"Accept": "application/json"},
            )
            response.raise_for_status()
            payload = response.json()
            postings = payload.get("content") or payload.get("postings") or []
            if not postings:
                break
            for posting in postings:
                job_id = str(posting.get("id") or "").strip()
                if not job_id:
                    continue
                job_url = pulisci_url(f"https://jobs.smartrecruiters.com/{company}/{job_id}")
                SMARTRECRUITERS_JOB_CACHE[job_url] = {
                    "company": company,
                    "posting": posting,
                }
                risultati.append(job_url)
                if len(risultati) >= MAX_CANDIDATI_PER_AZIENDA:
                    break
            offset += len(postings)
            totale = payload.get("totalFound") or payload.get("total") or 0
            if len(postings) < 100 or (totale and offset >= totale):
                break
        log.info(
            "SmartRecruiters API %s: %s annunci individuati",
            company,
            len(risultati),
        )
        return risultati[:MAX_CANDIDATI_PER_AZIENDA]
    except (requests.RequestException, ValueError, AttributeError, KeyError) as exc:
        log.warning("SmartRecruiters API non disponibile per %s: %s", base_url, exc)
        return []


def scopri_link_offerte_greenhouse(base_url):
    """
    Recupera le offerte Datadog dal job board pubblico Greenhouse.
    Il sito Datadog usa URL di dettaglio proprietari (/detail/{id}/),
    ma il feed pubblico Greenhouse fornisce ID, sede e descrizione.
    """
    host = urlparse(base_url).netloc.lower()
    if host not in {"careers.datadoghq.com", "www.careers.datadoghq.com"}:
        return []

    api_url = "https://boards-api.greenhouse.io/v1/boards/datadog/jobs?content=true"
    try:
        response = SESSION.get(
            api_url,
            timeout=TIMEOUT,
            headers={"Accept": "application/json"},
        )
        response.raise_for_status()
        payload = response.json()
        jobs = payload.get("jobs") or []
        risultati = []
        for job in jobs:
            job_id = str(job.get("id") or "").strip()
            if not job_id:
                continue
            url = f"https://careers.datadoghq.com/detail/{job_id}/?gh_jid={job_id}"
            url = pulisci_url(url)
            GREENHOUSE_JOB_CACHE[url] = job
            risultati.append(url)
            if len(risultati) >= MAX_CANDIDATI_PER_AZIENDA:
                break
        log.info("Greenhouse API Datadog: %s annunci individuali individuati", len(risultati))
        return risultati
    except (requests.RequestException, ValueError, AttributeError) as exc:
        log.warning("Greenhouse API Datadog non disponibile: %s", exc)
        return []


def recupera_dati_annuncio_greenhouse(url):
    """Converte i dati pubblici Greenhouse in testo per la classificazione."""
    job = GREENHOUSE_JOB_CACHE.get(pulisci_url(url))
    if not job:
        return ""
    location = job.get("location") or {}
    if isinstance(location, dict):
        location = location.get("name") or ""
    departments = job.get("departments") or []
    offices = job.get("offices") or []
    descrizione = job.get("content") or ""
    descrizione = BeautifulSoup(str(descrizione), "html.parser").get_text(" ", strip=True)
    righe = [
        "Titolo: " + str(job.get("title") or ""),
        "Località: " + str(location),
        "Dipartimenti: " + ", ".join(
            str(x.get("name") or "") for x in departments if isinstance(x, dict)
        ),
        "Uffici: " + ", ".join(
            str(x.get("name") or "") for x in offices if isinstance(x, dict)
        ),
        "Data aggiornamento: " + str(job.get("updated_at") or ""),
        "Descrizione: " + descrizione,
    ]
    testo = "\n".join(riga for riga in righe if not riga.endswith(": "))
    if len(testo) < 80:
        log.warning("Greenhouse: contenuto insufficiente per %s", url)
        return ""
    log.info("Greenhouse metadata recuperati | titolo=%s | testo=%s caratteri", job.get("title", ""), len(testo))
    return testo


def estrai_config_phenom(html, base_url):
    """Legge la configurazione pubblica del widget Phenom dal career site."""
    if not html:
        return None
    ref_match = re.search(
        r'(?:"refNum"\s*:\s*"([^"]+)"|CareerConnectResources/(?:pp/)?([A-Z0-9]+)/[a-z]{2}_[a-z]{2}/desktop/assets/scripts)',
        html,
        re.I,
    )
    if not ref_match:
        return None
    ref_num = ref_match.group(1) or ref_match.group(2)
    locale_match = re.search(r'"locale"\s*:\s*"([a-z]{2}_[a-z]{2})"', html, re.I)
    country_match = re.search(r'"country"\s*:\s*"([a-z]{2})"', html, re.I)
    site_match = re.search(r'"siteType"\s*:\s*"([^"]+)"', html, re.I)
    widget_match = re.search(r'"widgetApiEndpoint"\s*:\s*"([^"]+)"', html, re.I)
    token_match = re.search(
        r"(?:csrfToken|csrf-token)\s*[:=]\s*['\"]([^'\"]+)",
        html,
        re.I,
    )
    parsed = urlparse(base_url)
    endpoint = widget_match.group(1) if widget_match else urljoin(
        f"{parsed.scheme}://{parsed.netloc}/", "widgets"
    )
    token = token_match.group(1) if token_match else ""
    if not token:
        for cookie in SESSION.cookies:
            if "csrf" in cookie.name.lower():
                token = cookie.value
                break
    return {
        "refNum": ref_num,
        "locale": locale_match.group(1).lower() if locale_match else "en_us",
        "country": country_match.group(1).lower() if country_match else "",
        "siteType": site_match.group(1) if site_match else "external",
        "endpoint": endpoint,
        "token": token,
        "base_url": base_url,
        "host": parsed.netloc.lower(),
    }


def _phenom_trova_jobs(payload):
    """Individua l'array jobs nelle diverse varianti della risposta widget."""
    if isinstance(payload, dict):
        for chiave in ("jobs", "jobResults", "results"):
            valore = payload.get(chiave)
            if isinstance(valore, list):
                return valore
        for valore in payload.values():
            trovati = _phenom_trova_jobs(valore)
            if trovati:
                return trovati
    elif isinstance(payload, list):
        for valore in payload:
            trovati = _phenom_trova_jobs(valore)
            if trovati:
                return trovati
    return []


def _phenom_slug(titolo):
    testo = unicodedata.normalize("NFKD", str(titolo or ""))
    testo = "".join(c for c in testo if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "-", testo.lower()).strip("-")


def phenom_localita_fuori_europa(job):
    """True solo quando il widget Phenom dichiara una sede extraeuropea certa."""
    if not isinstance(job, dict):
        return False
    paese = job.get("country") or job.get("countryName") or job.get("country_name") or ""
    citta = job.get("city") or job.get("cityName") or job.get("location") or ""
    if isinstance(paese, dict):
        paese = paese.get("name") or paese.get("label") or paese.get("value") or ""
    if isinstance(citta, dict):
        citta = citta.get("city") or citta.get("name") or citta.get("label") or ""
    paese_norm = normalizza_paese(str(paese))
    citta_norm = normalizza_paese(str(citta))
    if paese_norm and paese_norm in PAESI_EXTRA_EUROPEI:
        return True
    if citta_norm in CITTA_EXTRA_EUROPA:
        return True
    return False


def scopri_link_offerte_phenom(base_url, html):
    """
    Legge il widget pubblico Phenom (/widgets) usato dai career site.
    Il refNum viene ricavato dalla configurazione pubblica incorporata
    nella pagina; non servono credenziali API.
    """
    config = estrai_config_phenom(html, base_url)
    if not config:
        return []

    risultati = []
    offset = 0
    size = 100
    try:
        while len(risultati) < MAX_CANDIDATI_PER_AZIENDA and offset < 500:
            payload = {
                "lang": config["locale"],
                "deviceType": "desktop",
                "country": config["country"],
                "locale": config["locale"],
                "pageName": "search-results",
                "ddoKey": "refineSearch",
                "from": offset,
                "size": size,
                "jobs": True,
                "counts": True,
                "siteType": config["siteType"],
                "keywords": "",
                "global": True,
                "selected_fields": {},
                "sort": {"order": "desc", "field": "dateCreated"},
                "refNum": config["refNum"],
            }
            headers = {
                "Accept": "application/json, text/plain, */*",
                "Content-Type": "application/json",
                "Referer": base_url,
                "Origin": f"{urlparse(base_url).scheme}://{urlparse(base_url).netloc}",
                "X-Requested-With": "XMLHttpRequest",
            }
            if config["token"]:
                headers["x-csrf-token"] = config["token"]
            response = SESSION.post(
                config["endpoint"],
                json=payload,
                headers=headers,
                timeout=TIMEOUT,
            )
            response.raise_for_status()
            dati = response.json()
            jobs = _phenom_trova_jobs(dati)
            if not jobs:
                log.warning(
                    "Phenom widget senza annunci: refNum=%s, chiavi=%s",
                    config["refNum"],
                    list(dati.keys()) if isinstance(dati, dict) else type(dati).__name__,
                )
                break

            for job in jobs:
                # I board Phenom possono mostrare risultati globali anche
                # nella versione italiana: scarta sedi chiaramente extra-UE
                # prima di aggiungere candidati e consumare quota Gemini.
                if phenom_localita_fuori_europa(job):
                    continue
                job_id = str(
                    job.get("jobSeqNo")
                    or job.get("jobId")
                    or job.get("reqId")
                    or job.get("referenceId")
                    or job.get("id")
                    or ""
                ).strip()
                titolo = (
                    job.get("title")
                    or job.get("jobTitle")
                    or job.get("name")
                    or ""
                )
                raw_url = (
                    job.get("jobUrl")
                    or job.get("detailUrl")
                    or job.get("jobLink")
                    or job.get("url")
                    or ""
                )
                if raw_url:
                    job_url = pulisci_url(urljoin(base_url, str(raw_url)))
                elif job_id and "jobs-it.pwc.com" in config["host"]:
                    job_url = pulisci_url(
                        urljoin(
                            base_url,
                            f'job/{job_id}/{_phenom_slug(titolo)}',
                        )
                    )
                elif job_id and "nttdata.com" in config["host"]:
                    job_url = pulisci_url(
                        urljoin(
                            base_url,
                            f'/jobs/{job_id}-{_phenom_slug(titolo)}',
                        )
                    )
                elif job_id and "careers.cisco.com" in config["host"]:
                    job_url = pulisci_url(
                        urljoin(base_url, f"/global/en/job/{job_id}")
                    )
                else:
                    continue

                if not is_job_detail_url(job_url):
                    continue
                PHENOM_JOB_CACHE[job_url] = {
                    "config": config,
                    "job": job,
                }
                if job_url not in risultati:
                    risultati.append(job_url)
                if len(risultati) >= MAX_CANDIDATI_PER_AZIENDA:
                    break

            offset += len(jobs)
            totale = 0
            if isinstance(dati, dict):
                for nodo in (dati.get("refineSearch"), dati.get("data"), dati):
                    if isinstance(nodo, dict):
                        contenuto = nodo.get("data") if isinstance(nodo.get("data"), dict) else nodo
                        totale = contenuto.get("totalHits") or contenuto.get("total") or contenuto.get("totalResults") or totale
            if totale:
                try:
                    if offset >= int(totale):
                        break
                except (TypeError, ValueError):
                    pass
            elif len(jobs) < size:
                break

        if risultati:
            log.info(
                "Phenom API %s: %s annunci individuati",
                config["refNum"],
                len(risultati),
            )
        elif jobs:
            log.warning(
                "Phenom %s: %s record ricevuti ma nessun URL costruibile; campi=%s",
                config["refNum"],
                len(jobs),
                list(jobs[0].keys()) if isinstance(jobs[0], dict) else type(jobs[0]).__name__,
            )
        return risultati[:MAX_CANDIDATI_PER_AZIENDA]
    except (requests.RequestException, ValueError, TypeError, AttributeError) as exc:
        log.warning("Phenom widget non disponibile per %s: %s", config["refNum"], exc)
        return []


def recupera_dati_annuncio_phenom(url):
    """Recupera descrizione e metadati completi da Phenom jobDetail."""
    cached = PHENOM_JOB_CACHE.get(pulisci_url(url))
    if not cached:
        return ""
    config = cached["config"]
    job = cached["job"]

    def estrai_testo(record):
        if not isinstance(record, dict):
            return ""
        titolo = record.get("title") or record.get("jobTitle") or record.get("name") or ""
        localita = (
            record.get("location")
            or record.get("city")
            or record.get("multiLocation")
            or record.get("address")
            or ""
        )
        if isinstance(localita, list):
            localita = ", ".join(
                str(x.get("city") or x.get("name") or x) if isinstance(x, dict) else str(x)
                for x in localita
            )
        elif isinstance(localita, dict):
            localita = ", ".join(
                str(localita.get(k)) for k in ("city", "state", "country")
                if localita.get(k)
            )
        descrizione = (
            record.get("description")
            or record.get("jobDescription")
            or record.get("descriptionTeaser")
            or record.get("descriptionText")
            or ""
        )
        if descrizione:
            descrizione = BeautifulSoup(str(descrizione), "html.parser").get_text(" ", strip=True)
        campi = {
            "Titolo": titolo,
            "Località": localita,
            "Paese": record.get("country") or "",
            "Dipartimento": record.get("category") or record.get("department") or "",
            "Tipo impiego": record.get("employmentType") or record.get("type") or "",
            "Data pubblicazione": record.get("postedDate") or record.get("dateCreated") or "",
            "Descrizione": descrizione,
            "ID annuncio": record.get("jobId") or record.get("jobSeqNo") or record.get("reqId") or "",
        }
        return "\\n".join(f"{k}: {v}" for k, v in campi.items() if v not in (None, ""))

    testo = estrai_testo(job)
    job_seq = (
        job.get("jobSeqNo")
        or job.get("jobId")
        or job.get("reqId")
        or job.get("referenceId")
        or ""
    )
    if len(testo) < 180 and job_seq:
        payload = {
            "lang": config["locale"],
            "deviceType": "desktop",
            "country": config["country"],
            "locale": config["locale"],
            "pageName": "job",
            "ddoKey": "jobDetail",
            "jobSeqNo": str(job_seq),
            "siteType": config["siteType"],
            "refNum": config["refNum"],
        }
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Referer": url,
            "Origin": f"{urlparse(url).scheme}://{urlparse(url).netloc}",
            "X-Requested-With": "XMLHttpRequest",
        }
        if config["token"]:
            headers["x-csrf-token"] = config["token"]
        try:
            response = SESSION.post(
                config["endpoint"],
                json=payload,
                headers=headers,
                timeout=TIMEOUT,
            )
            response.raise_for_status()
            dettaglio = response.json()
            # Cerca il primo oggetto che contiene titolo o descrizione.
            candidati = []
            def visita(nodo):
                if isinstance(nodo, dict):
                    if any(k in nodo for k in ("title", "jobTitle", "description", "jobDescription")):
                        candidati.append(nodo)
                    for valore in nodo.values():
                        visita(valore)
                elif isinstance(nodo, list):
                    for valore in nodo:
                        visita(valore)
            visita(dettaglio)
            if candidati:
                migliore = max(candidati, key=lambda x: len(str(x.get("description") or x.get("jobDescription") or "")))
                testo_dettaglio = estrai_testo(migliore)
                if len(testo_dettaglio) > len(testo):
                    testo = testo_dettaglio
        except (requests.RequestException, ValueError, TypeError, AttributeError) as exc:
            log.warning("Phenom jobDetail non disponibile per %s: %s", url, exc)

    if len(testo) >= 60:
        log.info(
            "Phenom metadata recuperati | titolo=%s | testo=%s caratteri",
            job.get("title") or job.get("jobTitle") or "",
            len(testo),
        )
        return testo
    return ""


def scopri_link_offerte_sitemap(base_url):
    """
    Fallback per career site che espongono le offerte solo via sitemap.
    È utile soprattutto per alcuni SuccessFactors Career Site Builder
    che caricano i risultati via JavaScript e non inseriscono i job link
    nell'HTML iniziale.
    """
    parsed_base = urlparse(base_url)
    host_base = parsed_base.netloc.lower()
    sitemap_urls = [
        urljoin(base_url, "/sitemap.xml"),
        urljoin(base_url, "/sitemap_index.xml"),
    ]
    visitati = set()
    risultati = []

    for sitemap_url in sitemap_urls:
        if sitemap_url in visitati:
            continue
        visitati.add(sitemap_url)
        try:
            response = SESSION.get(
                sitemap_url,
                timeout=TIMEOUT,
                headers={"Accept": "application/xml,text/xml,*/*"},
            )
            if response.status_code != 200 or not response.text.strip():
                continue
            root = ET.fromstring(response.text)
            locs = [
                (element.text or "").strip()
                for element in root.iter()
                if element.tag.lower().endswith("loc") and element.text
            ]

            # Gestisce anche sitemap index con sitemap figli.
            if locs and not any(is_job_detail_url(loc) for loc in locs):
                for child_url in locs[:10]:
                    if urlparse(child_url).netloc.lower() != host_base:
                        continue
                    if child_url in visitati:
                        continue
                    visitati.add(child_url)
                    try:
                        child = SESSION.get(child_url, timeout=TIMEOUT)
                        if child.status_code != 200:
                            continue
                        child_root = ET.fromstring(child.text)
                        locs.extend(
                            (element.text or "").strip()
                            for element in child_root.iter()
                            if element.tag.lower().endswith("loc") and element.text
                        )
                    except (requests.RequestException, ET.ParseError):
                        continue

            for loc in locs:
                url = pulisci_url(loc)
                if (
                    urlparse(url).netloc.lower() == host_base
                    and is_job_detail_url(url)
                    and url not in risultati
                ):
                    risultati.append(url)
                    if len(risultati) >= MAX_CANDIDATI_PER_AZIENDA:
                        break
            if risultati:
                log.info(
                    "Sitemap fallback: %s annunci individuati per %s",
                    len(risultati),
                    base_url,
                )
                return risultati
        except (requests.RequestException, ET.ParseError, ValueError) as exc:
            log.debug("Sitemap non disponibile per %s: %s", sitemap_url, exc)

    return []


def scopri_link_offerte(base_url, html):

    link_oracle = scopri_link_offerte_oracle(base_url)
    if link_oracle:
        return link_oracle

    link_smartrecruiters = scopri_link_offerte_smartrecruiters(base_url)
    if link_smartrecruiters:
        return link_smartrecruiters

    link_greenhouse = scopri_link_offerte_greenhouse(base_url)
    if link_greenhouse:
        return link_greenhouse

    link_deel = scopri_link_offerte_deel(base_url)
    if not link_deel and html:
        # Alcune aziende collegano il board Deel dalla pagina Careers ufficiale.
        soup_board = BeautifulSoup(html, "html.parser")
        for anchor in soup_board.find_all("a", href=True):
            target = urljoin(base_url, anchor["href"].strip())
            if urlparse(target).netloc.lower() == "jobs.deel.com":
                link_deel = scopri_link_offerte_deel(target)
                if link_deel:
                    break
    if link_deel:
        return link_deel

    link_workday = scopri_link_offerte_workday(base_url)
    if not link_workday and html:
        # Se la pagina Careers rimanda a un board Workday esterno,
        # interroga direttamente l'API CXS del board individuato.
        soup_board = BeautifulSoup(html, "html.parser")
        for anchor in soup_board.find_all("a", href=True):
            target = urljoin(base_url, anchor["href"].strip())
            if is_workday_url(target):
                link_workday = scopri_link_offerte_workday(target)
                if link_workday:
                    break
    if link_workday:
        return link_workday

    if not html:
        return []

    # I career site Phenom espongono refNum nella configurazione o nel
    # percorso degli asset CDN: non tutti stampano la chiave letterale "refNum".
    config_phenom = estrai_config_phenom(html, base_url)
    if config_phenom:
        log.info(
            "Phenom rilevato | refNum=%s | locale=%s | siteType=%s",
            config_phenom.get("refNum"),
            config_phenom.get("locale"),
            config_phenom.get("siteType"),
        )
        link_phenom = scopri_link_offerte_phenom(base_url, html)
        if link_phenom:
            return link_phenom

    # Alcuni SuccessFactors caricano gli annunci via JavaScript:
    # in questi casi la sitemap contiene i link individuali reali.
    if (
        "performancemanager.successfactors." in html.lower()
        or "rmkcdn.successfactors.com" in html.lower()
        or "/platform/js/j2w/" in html.lower()
    ):
        link_sitemap = scopri_link_offerte_sitemap(base_url)
        if link_sitemap:
            return link_sitemap

    link_jsonld = estrai_url_jobposting_jsonld(base_url, html)
    if link_jsonld:
        log.info(
            "JSON-LD JobPosting: %s annunci individuati",
            len(link_jsonld),
        )

    # Ashby pubblica gli annunci tramite una API pubblica.
    # Le pagine /{board} e /{board}?departmentId=... sono
    # pagine di reparto, non annunci individuali.
    soup = BeautifulSoup(html, "html.parser")
    for link in soup.find_all("a", href=True):
        href = urljoin(base_url, link["href"].strip())
        match = re.search(
            r"https?://jobs\.ashbyhq\.com/([a-zA-Z0-9_-]+)",
            href,
            re.IGNORECASE,
        )
        if match:
            board = match.group(1)
            api_url = (
                "https://api.ashbyhq.com/posting-api/job-board/"
                + board
            )
            try:
                response = SESSION.get(
                    api_url,
                    timeout=TIMEOUT,
                    headers={"Accept": "application/json"},
                )
                response.raise_for_status()
                payload = response.json()
                jobs = payload.get("jobs", [])
                ASHBY_JOB_CACHE[board] = jobs
                risultati = []
                visti_api = set()
                for job in jobs:
                    job_url = (
                        job.get("jobUrl")
                        or job.get("applyUrl")
                        or ""
                    ).strip()
                    if (
                        job_url.startswith(("https://", "http://"))
                        and job_url not in visti_api
                    ):
                        visti_api.add(job_url)
                        risultati.append(pulisci_url(job_url))
                    if len(risultati) >= MAX_CANDIDATI_PER_AZIENDA:
                        break
                if risultati:
                    log.info(
                        "Ashby API: %s annunci individuali trovati per board %s",
                        len(risultati),
                        board,
                    )
                    return risultati
                log.warning(
                    "Ashby API raggiunta ma nessun annuncio trovato per board %s",
                    board,
                )
            except (requests.RequestException, ValueError) as exc:
                log.warning(
                    "Ashby API non disponibile per board %s: %s",
                    board,
                    exc,
                )
            break

    candidati = list(link_jsonld[:MAX_CANDIDATI_PER_AZIENDA])
    visti = set(candidati)

    for link in soup.find_all("a", href=True):

        href = link["href"].strip()

        if not href or href.startswith(
            ("#", "mailto:", "tel:", "javascript:")
        ):
            continue

        url = pulisci_url(urljoin(base_url, href))
        parsed = urlparse(url)

        if parsed.scheme not in ("http", "https"):
            continue

        lower = url.lower()
        path = parsed.path.rstrip("/").lower()

        if any(parola in lower for parola in PAROLE_ESCLUSE):
            continue

        # Scarta pagine contenitore, filtri e landing Careers:
        # l'URL deve identificare una posizione specifica.
        if not is_job_detail_url(url):
            continue

        if any(
            lower.endswith(ext)
            for ext in (
                ".pdf",
                ".jpg",
                ".png",
                ".css",
                ".js",
                ".zip",
            )
        ):
            continue

        riconoscibile = is_job_detail_url(url)

        if riconoscibile and url not in visti:
            visti.add(url)
            candidati.append(url)

        if len(candidati) >= MAX_CANDIDATI_PER_AZIENDA:
            break

    # Fallback sitemap per portali che caricano i risultati via JavaScript.
    parsed_base = urlparse(base_url)
    path_base = parsed_base.path.lower()
    host_base = parsed_base.netloc.lower()
    if not candidati and (
        "/job-offers" in path_base
        or "/our-job-offers" in path_base
        or host_base.endswith("rwe.com")
    ):
        link_sitemap = scopri_link_offerte_sitemap(base_url)
        if link_sitemap:
            return link_sitemap

    return candidati




def estrai_loc_sitemap(contenuto_xml):
    root = ET.fromstring(contenuto_xml)
    return [
        (element.text or "").strip()
        for element in root.iter()
        if element.tag.rsplit("}", 1)[-1].lower() == "loc"
    ]


def scopri_link_offerte_deel(base_url):
    """
    Legge il sitemap pubblico Deel con il parser XML standard di Python;
    non richiede lxml né endpoint API privati.
    """
    parsed = urlparse(base_url)
    parti = [p for p in parsed.path.split("/") if p]
    if parsed.netloc.lower() not in ("jobs.deel.com", "www.jobs.deel.com") or not parti:
        return []
    slug = parti[0]
    sitemap_url = f"https://jobs.deel.com/{slug}/sitemap.xml"
    risultati = []
    visti_job = set()
    visti_sitemap = set()

    def visita_sitemap(url, profondita=0):
        if url in visti_sitemap or profondita > 2 or len(risultati) >= MAX_CANDIDATI_PER_AZIENDA:
            return
        visti_sitemap.add(url)
        response = SESSION.get(url, timeout=TIMEOUT)
        response.raise_for_status()
        for loc in estrai_loc_sitemap(response.content):
            loc_url = urljoin(url, loc)
            parsed_loc = urlparse(loc_url)
            if parsed_loc.netloc.lower() not in ("jobs.deel.com", "www.jobs.deel.com"):
                continue
            if "/job-details/" in parsed_loc.path:
                loc_url = pulisci_url(loc_url)
                if loc_url not in visti_job:
                    visti_job.add(loc_url)
                    risultati.append(loc_url)
                    if len(risultati) >= MAX_CANDIDATI_PER_AZIENDA:
                        return
            elif parsed_loc.path.lower().endswith(".xml"):
                visita_sitemap(loc_url, profondita + 1)
                if len(risultati) >= MAX_CANDIDATI_PER_AZIENDA:
                    return

    try:
        visita_sitemap(sitemap_url)
        log.info("Deel sitemap: %s annunci individuati per board %s", len(risultati), slug)
        return risultati
    except (requests.RequestException, ET.ParseError, ValueError) as exc:
        log.warning("Deel sitemap non disponibile per %s: %s", slug, exc)
        return []

def recupera_dati_annuncio_deel(url):
    """
    Estrae JobPosting JSON-LD o dati strutturati dalla pagina pubblica
    Deel. Non interroga endpoint /api.
    """
    html, testo = scarica_pagina(url)
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    estratti = []
    def visita(dato):
        if isinstance(dato, list):
            for x in dato:
                visita(x)
        elif isinstance(dato, dict):
            tipo = dato.get("@type", [])
            if isinstance(tipo, str):
                tipo = [tipo]
            if any(str(x).casefold() == "jobposting" for x in tipo):
                for chiave in ("title", "description", "datePosted", "employmentType"):
                    valore = dato.get(chiave)
                    if valore:
                        if chiave == "description":
                            valore = BeautifulSoup(str(valore), "html.parser").get_text(" ", strip=True)
                        estratti.append(f"{chiave}: {valore}")
                luogo = dato.get("jobLocation")
                if luogo:
                    estratti.append("jobLocation: " + json.dumps(luogo, ensure_ascii=False))
            for valore in dato.values():
                if isinstance(valore, (dict, list)):
                    visita(valore)
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            visita(json.loads(script.string or script.get_text()))
        except (ValueError, TypeError):
            continue
    if estratti:
        risultato = "\\n".join(estratti)
        log.info("Deel JobPosting JSON-LD recuperato: %s caratteri | %s", len(risultato), url)
        return risultato
    return testo or ""


def richiesta_workday_json(api_url, payload):
    """Esegue richieste Workday con retry limitato su rate limit ed errori temporanei."""
    ultimo_errore = None
    for tentativo in range(3):
        try:
            response = SESSION.post(
                api_url,
                json=payload,
                headers={"Accept": "application/json", "Content-Type": "application/json"},
                timeout=TIMEOUT,
            )
            if response.status_code in {429, 500, 502, 503, 504}:
                retry_after = response.headers.get("Retry-After", "")
                try:
                    attesa = max(1.0, min(float(retry_after), 30.0))
                except (TypeError, ValueError):
                    attesa = 2 ** (tentativo + 1)
                if tentativo == 2:
                    response.raise_for_status()
                log.warning(
                    "Workday temporaneamente non disponibile (HTTP %s). Nuovo tentativo %s/3 tra %.1f secondi.",
                    response.status_code, tentativo + 2, attesa,
                )
                time.sleep(attesa)
                continue
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            ultimo_errore = exc
            if tentativo == 2:
                raise
            attesa = 2 ** (tentativo + 1)
            log.warning("Errore temporaneo Workday: %s. Nuovo tentativo tra %s secondi.", exc, attesa)
            time.sleep(attesa)
    if ultimo_errore:
        raise ultimo_errore
    raise requests.RequestException("Workday non ha restituito una risposta valida")


def scopri_link_offerte_workday(base_url):
    """
    Usa il JSON CXS pubblico del career site Workday, lo stesso endpoint
    usato dal sito per caricare le posizioni. Il limite documentato dal
    frontend è 20 risultati per pagina.
    """
    parsed = urlparse(base_url)
    host = parsed.netloc
    match = re.match(r"^([a-z0-9-]+)\.wd[0-9]+\.myworkdayjobs\.com$", host, re.I)
    if not match:
        return []
    parti = [p for p in parsed.path.split("/") if p]
    site = next((p for p in parti if not re.fullmatch(r"[a-z]{2}-[A-Z]{2}", p)), "")
    if not site:
        return []
    tenant = match.group(1)
    api_url = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    risultati = []
    offset = 0
    try:
        while len(risultati) < MAX_CANDIDATI_PER_AZIENDA:
            response = richiesta_workday_json(
                api_url,
                {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": ""},
            )
            payload = response.json()
            jobs = payload.get("jobPostings") or []
            if not jobs:
                break
            for job in jobs:
                external = job.get("externalPath")
                if external:
                    job_url = pulisci_url(urljoin(f"https://{host}", external))
                    risultati.append(job_url)
                    WORKDAY_JOB_CACHE[job_url] = job
                    if len(risultati) >= MAX_CANDIDATI_PER_AZIENDA:
                        break
            offset += len(jobs)
            total = payload.get("total") or 0
            if len(jobs) < 20 or (total and offset >= total):
                break
            time.sleep(1)
        log.info("Workday CXS API: %s annunci individuati per %s/%s", len(risultati), tenant, site)
        return risultati
    except (requests.RequestException, ValueError) as exc:
        log.warning("Workday CXS API non disponibile per %s: %s", base_url, exc)
        return []


def recupera_dati_annuncio_workday(url):
    """Recupera prima i metadati del board, poi la descrizione CXS del singolo annuncio."""
    cached = WORKDAY_JOB_CACHE.get(pulisci_url(url))
    if cached:
        locations = cached.get("locationsText") or cached.get("location") or cached.get("locations") or ""
        if isinstance(locations, (list, tuple)):
            locations = ", ".join(str(x) for x in locations)
        bullets = cached.get("bulletFields") or []
        if not isinstance(bullets, (list, tuple)):
            bullets = [bullets]
        dettagli = []
        for item in bullets:
            if isinstance(item, dict):
                valore = item.get("fieldValue") or item.get("value") or item.get("label") or ""
            else:
                valore = item
            if valore:
                dettagli.append(str(valore))
        campi_board = {
            "Fonte": "Annuncio individuale pubblicato sul board ufficiale Workday",
            "Titolo": cached.get("title"),
            "Località": locations,
            "Data pubblicazione": cached.get("postedOn") or cached.get("postedDate"),
            "Tipo impiego": cached.get("employmentType") or cached.get("timeType"),
            "Dettagli": "; ".join(dettagli),
            "ID annuncio": cached.get("jobPostingId"),
        }
        testo_board = "\n".join(f"{k}: {v}" for k, v in campi_board.items() if v not in (None, ""))
        if len(testo_board) >= 60:
            log.info("Workday metadati board riutilizzati | titolo=%s | testo=%s caratteri", cached.get("title", ""), len(testo_board))
            return testo_board

    parsed = urlparse(url)
    match = re.match(r"^([a-z0-9-]+)\.wd[0-9]+\.myworkdayjobs\.com$", parsed.netloc, re.I)
    if not match:
        return ""
    parti = [p for p in parsed.path.split("/") if p]
    try:
        locale_index = next(i for i, p in enumerate(parti) if re.fullmatch(r"[a-z]{2}-[A-Z]{2}", p))
        site = parti[locale_index + 1]
    except (StopIteration, IndexError):
        return ""
    tenant = match.group(1)
    # externalPath Workday inizia dal segmento /job/... dopo il nome del sito.
    try:
        job_index = parti.index("job", locale_index + 1)
    except ValueError:
        return ""
    external_path = "/" + "/".join(parti[job_index:])
    api_url = f"https://{parsed.netloc}/wday/cxs/{tenant}/{site}{external_path}"
    try:
        response = SESSION.get(api_url, headers={"Accept": "application/json"}, timeout=TIMEOUT)
        response.raise_for_status()
        payload = response.json()
        info = payload.get("jobPostingInfo") or payload
        descrizione = info.get("jobDescription") or info.get("jobDescriptionText") or ""
        if descrizione:
            descrizione = BeautifulSoup(str(descrizione), "html.parser").get_text(" ", strip=True)
        campi = {
            "Titolo": info.get("title"),
            "Località": info.get("location") or info.get("locationText"),
            "Descrizione": descrizione,
            "Data pubblicazione": info.get("startDate"),
            "Tipo contratto": info.get("timeType"),
        }
        testo = "\\n".join(f"{k}: {v}" for k, v in campi.items() if v not in (None, ""))
        if testo:
            log.info("Workday metadata recuperati | titolo=%s | testo=%s caratteri", info.get("title", ""), len(testo))
        return testo
    except (requests.RequestException, ValueError, AttributeError) as exc:
        log.warning("Workday CXS detail non disponibile per %s: %s", url, exc)
        return ""

def recupera_dati_annuncio_ashby(url):
    """
    Recupera i metadati completi dall'API pubblica Ashby.
    Restituisce testo strutturato utile alla classificazione quando
    la pagina individuale è renderizzata via JavaScript e quasi vuota.
    """
    parsed = urlparse(url)
    parti = [p for p in parsed.path.split("/") if p]
    if len(parti) < 2 or "ashbyhq.com" not in parsed.netloc.lower():
        return ""

    board = parti[0]
    api_url = (
        "https://api.ashbyhq.com/posting-api/job-board/"
        + board
    )

    jobs = ASHBY_JOB_CACHE.get(board)
    if jobs is None:
        try:
            response = SESSION.get(
                api_url,
                timeout=TIMEOUT,
                headers={"Accept": "application/json"},
            )
            response.raise_for_status()
            jobs = response.json().get("jobs", [])
            ASHBY_JOB_CACHE[board] = jobs
        except (requests.RequestException, ValueError, AttributeError) as exc:
            log.warning("Ashby metadata non disponibili per %s: %s", url, exc)
            return ""

    target = pulisci_url(url).casefold()
    for job in jobs:
        urls = [
            job.get("jobUrl") or "",
            job.get("applyUrl") or "",
        ]
        if not any(pulisci_url(x).casefold() == target for x in urls if x):
            continue

        descrizione = (
            job.get("descriptionPlain")
            or job.get("descriptionText")
            or job.get("descriptionHtml")
            or job.get("description")
            or ""
        )
        if isinstance(descrizione, dict):
            descrizione = descrizione.get("text") or descrizione.get("html") or ""
        if descrizione:
            descrizione = BeautifulSoup(str(descrizione), "html.parser").get_text(" ", strip=True)

        campi = {
            "Titolo": job.get("title"),
            "Località dichiarata dall'annuncio": job.get("location"),
            "Dipartimento": job.get("department"),
            "Team": job.get("team"),
            "Tipo di impiego": job.get("employmentType"),
            "Data pubblicazione": job.get("publishedAt"),
            "Descrizione": descrizione,
        }
        testo = "\\n".join(
            f"{nome}: {valore}"
            for nome, valore in campi.items()
            if valore not in (None, "")
        )
        log.info(
            "Ashby metadata recuperati | titolo=%s | location=%s | testo=%s caratteri",
            job.get("title", ""),
            job.get("location", ""),
            len(testo),
        )
        return testo

    log.warning("Annuncio non trovato nell'API Ashby: %s", url)
    return ""

# ============================================================
# GEMINI
# ============================================================

def chiama_gemini(client, prompt, tentativi=4):
    global ULTIMA_CHIAMATA_GEMINI, CLIENT_GEMINI_ATTIVO
    if CLIENT_GEMINI_ATTIVO is not None:
        client = CLIENT_GEMINI_ATTIVO

    numero = 0
    while numero < tentativi:

        try:
            # Limita il ritmo delle chiamate per restare sotto la quota
            # gratuita di 15 richieste al minuto.
            trascorso = time.monotonic() - ULTIMA_CHIAMATA_GEMINI
            attesa_rate = GEMINI_MIN_INTERVAL - trascorso
            if attesa_rate > 0:
                log.info(
                    "Limite Gemini Free: attendo %.1f secondi prima della richiesta.",
                    attesa_rate,
                )
                time.sleep(attesa_rate)

            ULTIMA_CHIAMATA_GEMINI = time.monotonic()
            response = client.models.generate_content(
                model=MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=OffertaClassificata,
                    temperature=0,
                ),
            )

            if not response.text:
                raise ErroreGemini("Risposta Gemini vuota")

            return OffertaClassificata.model_validate_json(
                response.text
            )

        except Exception as exc:
            messaggio = str(exc).lower()

            permanenti = (
                "404",
                "not_found",
                "not found",
                "invalid api key",
                "api_key_invalid",
                "permission_denied",
                "403",
            )

            if any(x in messaggio for x in permanenti):
                raise ErroreGemini(
                    f"Errore Gemini non recuperabile: {exc}"
                ) from exc

            # Un 429 sulla chiave principale può essere un limite per minuto
            # o giornaliero: prova subito il progetto/account di riserva.
            if (
                "429" in messaggio
                and CLIENT_GEMINI_RISERVA is not None
                and client is not CLIENT_GEMINI_RISERVA
            ):
                log.warning("Limite Gemini sulla chiave principale: passo alla chiave di riserva.")
                CLIENT_GEMINI_ATTIVO = CLIENT_GEMINI_RISERVA
                client = CLIENT_GEMINI_ATTIVO
                continue

            # Una quota giornaliera esaurita sulla chiave di riserva non si risolve con retry.
            quota_giornaliera_esaurita = (
                "429" in messaggio
                and any(
                    indicatore in messaggio
                    for indicatore in (
                        "per day",
                        "per_day",
                        "perday",
                        "daily quota",
                        "daily limit",
                        "requests per day",
                        "generatecontentrequestsperday",
                    )
                )
            )

            if quota_giornaliera_esaurita:
                if (
                    CLIENT_GEMINI_RISERVA is not None
                    and client is not CLIENT_GEMINI_RISERVA
                ):
                    log.warning(
                        "Quota giornaliera della chiave Gemini principale esaurita. "
                        "Passo alla chiave di riserva."
                    )
                    CLIENT_GEMINI_ATTIVO = CLIENT_GEMINI_RISERVA
                    client = CLIENT_GEMINI_ATTIVO
                    continue

                raise ErroreGemini(
                    "Quote giornaliere Gemini esaurite anche sulla chiave di riserva. "
                    "Interrompo lo scraper senza altri tentativi."
                ) from exc

            retry = any(
                x in messaggio
                for x in (
                    "429",
                    "503",
                    "500",
                    "unavailable",
                    "resource_exhausted",
                    "timeout",
                    "temporarily",
                )
            )

            if not retry or numero == tentativi - 1:
                raise ErroreGemini(
                    f"Errore Gemini: {exc}"
                ) from exc

            # Rispetta il Retry-After indicato da Google (es. "retry in 32s").
            retry_match = re.search(
                r"retry in\s+([0-9]+(?:\.[0-9]+)?)s",
                str(exc),
                re.IGNORECASE,
            )
            if retry_match:
                attesa = max(float(retry_match.group(1)) + 1.0, GEMINI_MIN_INTERVAL)
            else:
                attesa = max(3 * (numero + 1), GEMINI_MIN_INTERVAL)

            log.warning(
                "Gemini temporaneamente non disponibile. "
                "Nuovo tentativo %s/%s tra %.1f secondi.",
                numero + 2,
                tentativi,
                attesa,
            )
            time.sleep(attesa)
            numero += 1

    raise ErroreGemini("Classificazione Gemini fallita")


def verifica_gemini(client):

    log.info("Verifica connessione Gemini: %s", MODEL)

    prompt = """
Rispondi esclusivamente con JSON valido:
{"is_job_offer": false}
"""

    try:

        client.models.generate_content(
            model=MODEL,
            contents=prompt,
        )

    except Exception as exc:

        raise ErroreGemini(
            f"Test iniziale Gemini fallito per {MODEL}: {exc}"
        ) from exc

    log.info("Connessione Gemini verificata")


# ============================================================
# CLASSIFICAZIONE
# ============================================================

def classifica_offerta(
    client,
    azienda,
    industry_default,
    paese_default,
    url,
    testo,
):

    testo = testo[:18000]

    ral_min, ral_max = estrai_ral_regex(testo)

    prompt = f"""
Sei un classificatore professionale di annunci di lavoro
per il portale JobJet Italia.

Il portale pubblica esclusivamente offerte riferite
al mercato europeo.

IMPORTANTE: is_job_offer deve essere true SOLO se la pagina
descrive una posizione lavorativa concreta e identificabile.

CRITERI PER RICONOSCERE UN ANNUNCIO:
- Un URL individuale con struttura /jobs/ID/titolo oppure
  un URL di un ATS è un forte indizio, ma verifica anche il contenuto.
- Se il testo contiene un titolo di ruolo, responsabilità,
  requisiti o competenze richieste e informazioni di candidatura,
  classifica la pagina come annuncio (true), anche se contiene
  molto testo standard dell'azienda o dell'interfaccia.
- Non scambiare le sezioni standard "About us", benefit,
  privacy o descrizioni aziendali per l'intero contenuto della pagina.
- Non classificare false una pagina solo perché il testo estratto
  contiene elementi di navigazione o ripetizioni.
- Se classifichi false, compila motivo_scarto con una spiegazione
  concreta basata sul testo ricevuto; non usare motivazioni generiche.

Restituisci false per:
- pagine generiche Careers;
- pagine aziendali;
- candidature spontanee;
- pagine commerciali;
- login e registrazioni;
- pagine di ricerca senza un annuncio;
- pagine informative;
- posizioni destinate esclusivamente a mercati extraeuropei.

CONTROLLO GEOGRAFICO:
- Identifica il Paese effettivo in cui si svolge il lavoro.
- Non confondere la sede centrale dell'azienda con il Paese
  della posizione lavorativa.
- Per un lavoro remoto, indica il Paese europeo in cui
  il candidato deve poter risiedere o lavorare.
- Se il testo dice solo "Europe", "Worldwide" o "Remote"
  senza identificare un Paese europeo verificabile,
  non considerare verificata la località.
- Non inventare il Paese.
- Non considerare europea un'offerta solo perché la pagina
  è scritta in inglese.

MODALITA':
- Remoto
- Ibrido
- In sede
- Non specificata

DIPARTIMENTI:
- Engineering / IT
- Data & AI
- Product
- Design / UX
- Sales & Business Dev
- Marketing
- Finance & Accounting
- Legal & Compliance
- Operations & HR
- Customer Support
- Supply Chain & Procurement
- Altro / Non specificato

INDUSTRY:
Usa il settore indicativo dell'azienda, se attendibile.
Non inventare un settore.

SENIORITY:
Junior, Mid, Senior, Lead, Manager, Director,
Executive, Internship oppure Non specificato.

CONTRATTO:
Tempo indeterminato, Tempo determinato, Stage,
Apprendistato, Freelance, P.IVA, Consulenza oppure Non specificato.
Non inserire Full-time o Part-time in questo campo.

ORARIO DI LAVORO:
Tempo pieno, Part-time, Su turni, Flessibile oppure Non specificato.

RAL:
- Solo euro annui lordi.
- 40k significa 40000.
- 42.000 significa 42000.
- 3000 euro mensili x 13 mensilità significa 39000.
- Non confondere mensile e annuale.
- Non inventare importi.
- Non convertire valute straniere.
- Se non disponibile, usa null.

DATA:
Inserisci la data di pubblicazione solo se presente.
Non usare la data odierna.

AZIENDA: {azienda}
PAESE SEDE AZIENDALE (solo contesto, non usarlo per escludere offerte): {paese_default}
SETTORE AZIENDALE: {industry_default}
URL: {url}

TESTO ANNUNCIO:
--- INIZIO ---
{testo}
--- FINE ---
"""

    risultato = chiama_gemini(client, prompt)

    if not risultato.is_job_offer:

        log.info(
            "Pagina scartata: non è un annuncio | titolo rilevato=%s | motivo=%s | %s",
            risultato.titolo_offerta or "non rilevato",
            risultato.motivo_scarto or "Gemini non ha fornito una motivazione",
            url,
        )

        return None

    paese_offerta = normalizza_paese_output(risultato.stato_paese)

    # La sede del datore di lavoro non determina il mercato della posizione.
    if not paese_europeo(paese_offerta):

        log.warning(
            "OFFERTA ESCLUSA: Paese non europeo o non verificato "
            "| %s | Paese: %s | %s",
            azienda,
            paese_offerta,
            url,
        )

        return None

    titolo = normalizza_testo(
        risultato.titolo_offerta
    )

    if len(titolo) < 3:
        return None

    if ral_min is None and ral_max is None:

        ral_min = risultato.ral_min_eur
        ral_max = risultato.ral_max_eur

    ral_min = valida_importo_ral(ral_min)
    ral_max = valida_importo_ral(ral_max)

    if ral_min is not None and ral_max is not None and ral_min > ral_max:
        ral_min, ral_max = ral_max, ral_min

    modalita = risultato.modalita_lavoro

    return {
        "azienda": azienda,
        "titolo_offerta": titolo,
        "stato_paese": paese_offerta,
        "citta": normalizza_citta(risultato.citta or ""),
        "modalita_lavoro": normalizza_modalita(modalita),
        "industry": normalizza_industry(industry_default if risultato.industry in ("", "Altro / Non specificato", "Non specificato") and industry_default else risultato.industry),
        "dipartimento": normalizza_dipartimento(risultato.dipartimento),
        "livello_seniority": normalizza_seniority(risultato.livello_seniority),
        "tipo_contratto": normalizza_contratto(risultato.tipo_contratto),
        "orario_lavoro": normalizza_orario(risultato.orario_lavoro),
        "ral_min_eur": ral_min or "",
        "ral_max_eur": ral_max or "",
        "ral_fascia": calcola_fascia_ral(
            ral_min,
            ral_max,
        ),
        "data_pubblicazione": normalizza_data(risultato.data_pubblicazione),
        "url_annuncio": url,
    }


# ============================================================
# LETTURA AZIENDE
# ============================================================

def leggi_aziende(path):

    with path.open(
        "r",
        encoding="utf-8-sig",
        newline="",
    ) as file:

        reader = csv.DictReader(file)

        if not reader.fieldnames:

            raise ValueError(
                "aziende_target.csv non contiene intestazioni"
            )

        aziende = []

        for row in reader:

            aziende.append({
                (k or "").strip().lower(): (
                    v or ""
                ).strip()
                for k, v in row.items()
            })

        return aziende


# ============================================================
# SALVATAGGIO
# ============================================================

def leggi_cache_offerte():
    if not OUTPUT_FILE.exists():
        return {}
    cache = {}
    try:
        with OUTPUT_FILE.open("r", encoding="utf-8-sig", newline="") as file:
            for row in csv.DictReader(file):
                url = pulisci_url(row.get("url_annuncio") or "")
                if url and row.get("hash_contenuto"):
                    cache[url] = row
    except (OSError, csv.Error) as exc:
        log.warning("Cache offerte precedente non leggibile: %s", exc)
    return cache


def leggi_cache_classificazioni_valide():
    """Carica classificazioni valide persistenti, anche se un run non ha ritrovato l'annuncio."""
    if not CACHE_VALIDE_FILE.exists():
        return {}
    try:
        with CACHE_VALIDE_FILE.open("r", encoding="utf-8") as file:
            dati = json.load(file)
        if isinstance(dati, dict):
            return {
                pulisci_url(url): riga
                for url, riga in dati.items()
                if isinstance(url, str)
                and isinstance(riga, dict)
                and isinstance(riga.get("hash_contenuto"), str)
            }
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("Cache classificazioni valide non leggibile: %s", exc)
    return {}


def salva_cache_classificazioni_valide(cache):
    """Salva atomicamente le classificazioni valide per conservarle tra le scansioni."""
    CACHE_VALIDE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporaneo = CACHE_VALIDE_FILE.with_suffix(".json.tmp")
    with temporaneo.open("w", encoding="utf-8") as file:
        json.dump(cache, file, ensure_ascii=False, indent=2, sort_keys=True)
    temporaneo.replace(CACHE_VALIDE_FILE)


def leggi_cache_scartate():
    """Carica gli annunci già esclusi, evitando di riclassificarli se invariati."""
    if not SCARTI_CACHE_FILE.exists():
        return {}
    try:
        with SCARTI_CACHE_FILE.open("r", encoding="utf-8") as file:
            dati = json.load(file)
        if isinstance(dati, dict):
            return {
                pulisci_url(url): valore
                for url, valore in dati.items()
                if isinstance(url, str) and isinstance(valore, str)
            }
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("Cache classificazioni scartate non leggibile: %s", exc)
    return {}


def salva_cache_scartate(cache):
    """Scrive la cache in modo atomico per non lasciare JSON incompleti."""
    SCARTI_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporaneo = SCARTI_CACHE_FILE.with_suffix(".json.tmp")
    with temporaneo.open("w", encoding="utf-8") as file:
        json.dump(cache, file, ensure_ascii=False, indent=2, sort_keys=True)
    temporaneo.replace(SCARTI_CACHE_FILE)


def salva_csv(risultati):

    OUTPUT_FILE.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with OUTPUT_FILE.open(
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as file:

        writer = csv.DictWriter(
            file,
            fieldnames=CAMPI_CSV,
            extrasaction="ignore",
        )

        writer.writeheader()
        writer.writerows(risultati)


def leggi_database_storico():
    """Carica lo storico cumulativo, indicizzato per URL canonico."""
    if not DATABASE_FILE.exists():
        return {}
    archivio = {}
    try:
        with DATABASE_FILE.open("r", encoding="utf-8-sig", newline="") as file:
            for row in csv.DictReader(file):
                url = pulisci_url(row.get("url_annuncio") or "")
                if url:
                    archivio[url] = row
    except (OSError, csv.Error) as exc:
        log.warning("Database storico non leggibile: %s", exc)
    return archivio


def aggiorna_database_storico(risultati_correnti):
    """Aggiorna lo storico senza cancellare annunci non osservati in questo run."""
    archivio = leggi_database_storico()
    for riga in archivio.values():
        riga["presente_ultima_scansione"] = "NO"

    for riga in risultati_correnti:
        url = pulisci_url(riga.get("url_annuncio") or "")
        if not url:
            continue
        aggiornata = dict(archivio.get(url, {}))
        aggiornata.update(riga)
        aggiornata["presente_ultima_scansione"] = "SI"
        archivio[url] = aggiornata

    DATABASE_FILE.parent.mkdir(parents=True, exist_ok=True)
    campi = CAMPI_CSV + ["presente_ultima_scansione"]
    temporaneo = DATABASE_FILE.with_suffix(".csv.tmp")
    with temporaneo.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=campi, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(archivio.values())
    temporaneo.replace(DATABASE_FILE)
    return len(archivio)


# ============================================================
# MAIN
# ============================================================

def main():

    global CLIENT_GEMINI_ATTIVO, CLIENT_GEMINI_RISERVA

    api_key = os.getenv("GEMINI_API_KEY")
    api_key_riserva = os.getenv("GEMINI_API_KEY_2")

    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY non configurata nei Secrets GitHub"
        )

    if not INPUT_FILE.exists():
        raise FileNotFoundError(INPUT_FILE)

    client = genai.Client(api_key=api_key)
    CLIENT_GEMINI_ATTIVO = client

    if api_key_riserva and api_key_riserva != api_key:
        CLIENT_GEMINI_RISERVA = genai.Client(api_key=api_key_riserva)
        log.info("Chiave Gemini di riserva configurata.")
    else:
        CLIENT_GEMINI_RISERVA = None
        log.info("Nessuna chiave Gemini di riserva distinta configurata.")

    # Evita una chiamata Gemini preliminare: la prima classificazione
    # verifica già chiave, modello e disponibilità, risparmiando quota API.
    log.info("Connessione Gemini: verifica al primo annuncio | modello=%s", MODEL)

    aziende = leggi_aziende(INPUT_FILE)

    if not aziende:
        raise RuntimeError("Il CSV aziende è vuoto")

    risultati = []
    cache_precedente = leggi_cache_classificazioni_valide()
    # Il CSV appena generato è la fonte più recente quando una URL compare in entrambe le cache.
    cache_precedente.update(leggi_cache_offerte())
    cache_scartate = leggi_cache_scartate()
    classificazioni_riutilizzate = 0
    classificazioni_gemini = 0
    log.info("Offerte precedenti disponibili per riuso: %s", len(cache_precedente))

    ultimo_controllo = datetime.now(
        timezone.utc
    ).isoformat(timespec="seconds")

    aziende_attive = 0
    aziende_escluse = 0
    pagine_analizzate = 0
    pagine_scartate = 0

    log.info("Aziende presenti: %s", len(aziende))
    log.info("Modello Gemini: %s", MODEL)

    for indice, azienda_row in enumerate(
        aziende,
        start=1,
    ):

        azienda = azienda_row.get(
            "azienda",
            "",
        )

        stato = azienda_row.get(
            "attiva",
            "SI",
        ).upper()

        if stato in ("NO", "FALSE", "0"):
            continue

        paese = azienda_row.get(
            "stato_sede",
            "",
        )

        url_careers = (
            azienda_row.get("url_careers")
            or azienda_row.get("url")
            or ""
        )

        if not url_careers.startswith(
            ("http://", "https://")
        ):

            log.warning(
                "URL non valido per %s",
                azienda,
            )

            continue

        aziende_attive += 1

        industry = azienda_row.get(
            "industry",
            "",
        )

        log.info(
            "[%s/%s] Analisi azienda: %s | %s",
            indice,
            len(aziende),
            azienda,
            paese,
        )

        host_careers = urlparse(url_careers).netloc.lower()
        board_ats_diretto = (
            "jobs.deel.com" in host_careers
            or is_workday_url(url_careers)
            or is_oracle_url(url_careers)
        )
        if board_ats_diretto:
            html_base = None
            link_offerte = scopri_link_offerte(url_careers, None)
        else:
            html_base, _ = scarica_pagina(url_careers)
            if not html_base:
                continue
            link_offerte = scopri_link_offerte(url_careers, html_base)

        if not link_offerte:

            log.warning(
                "Nessun link individuale trovato per %s",
                azienda,
            )

            continue

        log.info(
            "%s: %s link individuati",
            azienda,
            len(link_offerte),
        )

        offerte_valide_azienda = 0

        for numero, url in enumerate(
            link_offerte,
            start=1,
        ):

            if offerte_valide_azienda >= MAX_OFFERTE:
                log.info(
                    "%s: raggiunto il limite di %s offerte europee valide",
                    azienda,
                    MAX_OFFERTE,
                )
                break

            log.info(
                "Annuncio %s/%s: %s",
                numero,
                len(link_offerte),
                url,
            )

            host_annuncio = urlparse(url).netloc.lower()
            is_workday = bool(re.match(r"^[a-z0-9-]+\.wd[0-9]+\.myworkdayjobs\.com$", host_annuncio))
            phenom_cached = PHENOM_JOB_CACHE.get(pulisci_url(url))
            if phenom_cached and phenom_localita_fuori_europa(phenom_cached.get("job", {})):
                pagine_scartate += 1
                log.info("Phenom escluso prima di Gemini: sede extraeuropea | %s", url)
                continue
            if is_workday:
                html = None
                testo = recupera_dati_annuncio_workday(url)
            elif "jobs.ashbyhq.com" in host_annuncio:
                html = None
                testo = recupera_dati_annuncio_ashby(url)
            elif "jobs.deel.com" in host_annuncio:
                html = None
                testo = recupera_dati_annuncio_deel(url)
            elif is_oracle_url(url) and "/job/" in urlparse(url).path.lower():
                html = None
                testo = recupera_dati_annuncio_oracle(url)
            elif pulisci_url(url) in PHENOM_JOB_CACHE:
                html = None
                testo = recupera_dati_annuncio_phenom(url)
            elif "careers.datadoghq.com" in host_annuncio and "/detail/" in urlparse(url).path.lower():
                html = None
                testo = recupera_dati_annuncio_greenhouse(url)
            else:
                html, testo = scarica_pagina(url)

            soglia_testo = 60 if (
                is_workday_url(url)
                and WORKDAY_JOB_CACHE.get(pulisci_url(url))
            ) else 150
            if not testo or len(testo) < soglia_testo:
                pagine_scartate += 1
                log.warning(
                    "Annuncio ignorato: contenuto insufficiente (%s caratteri) | %s",
                    len(testo or ""),
                    url,
                )
                continue

            # Workday espone già la sede nell'API del board: escludi in modo
            # deterministico le posizioni chiaramente extraeuropee prima di Gemini.
            if is_workday and workday_localita_fuori_europa(url):
                pagine_scartate += 1
                log.info("Workday escluso prima di Gemini: sede extraeuropea | %s", url)
                continue

            pagine_analizzate += 1
            hash_contenuto = hash_contenuto_offerta(azienda, industry, paese, testo)
            url_cache = pulisci_url(url)
            if cache_scartate.get(url_cache) == hash_contenuto:
                pagine_scartate += 1
                classificazioni_riutilizzate += 1
                log.info(
                    "Contenuto invariato: esclusione precedente riutilizzata, chiamata Gemini saltata | %s",
                    url,
                )
                continue

            precedente = cache_precedente.get(url_cache)
            campi_cache = (
                "azienda", "titolo_offerta", "stato_paese", "citta",
                "modalita_lavoro", "industry", "dipartimento",
                "livello_seniority", "tipo_contratto", "orario_lavoro",
                "ral_min_eur", "ral_max_eur", "ral_fascia",
                "data_pubblicazione", "url_annuncio",
            )

            if (
                precedente
                and precedente.get("hash_contenuto") == hash_contenuto
                and all(campo in precedente for campo in campi_cache)
            ):
                classificazione = {campo: precedente.get(campo, "") for campo in campi_cache}
                classificazione["azienda"] = azienda
                classificazione["url_annuncio"] = url
                classificazioni_riutilizzate += 1
                log.info("Contenuto invariato: riuso classificazione precedente, chiamata Gemini saltata | %s", url)
            else:
                log.info("Contenuto annuncio: %s caratteri | %s", len(testo), url)
                try:
                    classificazione = classifica_offerta(
                        client,
                        azienda,
                        industry,
                        paese,
                        url,
                        testo,
                    )
                    classificazioni_gemini += 1
                except ErroreGemini:
                    raise
                except Exception as exc:
                    log.exception("Errore classificazione %s: %s", url, exc)
                    continue

            if classificazione is None:

                pagine_scartate += 1
                cache_scartate[url_cache] = hash_contenuto
                salva_cache_scartate(cache_scartate)
                continue

            # Se un annuncio torna valido dopo una modifica, elimina l'esclusione precedente.
            if url_cache in cache_scartate:
                cache_scartate.pop(url_cache, None)
                salva_cache_scartate(cache_scartate)

            data_raw = (
                classificazione.pop("data_pubblicazione", "")
                or estrai_data_pubblicazione(html)
            )
            if not data_raw and is_workday:
                data_raw = data_pubblicazione_workday(url)
            if not data_raw and is_oracle_url(url):
                data_raw = data_pubblicazione_oracle(url)
            data_pubblicazione = normalizza_data(data_raw)

            risultato = {
                "id_offerta": id_stabile(url),
                "data_pubblicazione": data_pubblicazione,
                "ultimo_controllo": ultimo_controllo,
                "attiva": "SI",
                **classificazione,
                "fonte_careers": url_careers,
                "hash_contenuto": hash_contenuto,
            }

            risultati.append(risultato)
            offerte_valide_azienda += 1

            # Checkpoint immediato: se la quota Gemini termina a metà scansione,
            # la prossima esecuzione riutilizza le offerte già classificate.
            cache_precedente[url_cache] = {
                campo: risultato.get(campo, "")
                for campo in campi_cache
            }
            cache_precedente[url_cache]["hash_contenuto"] = hash_contenuto
            salva_cache_classificazioni_valide(cache_precedente)

            log.info(
                "OFFERTA VALIDA | %s | %s | %s | %s",
                azienda,
                risultato["titolo_offerta"],
                risultato["stato_paese"],
                risultato["ral_fascia"],
            )

            time.sleep(PAUSA)

    # Elimina duplicati all'interno della scansione.
    uniche = {}

    for risultato in risultati:

        chiave = pulisci_url(
            risultato["url_annuncio"]
        )

        uniche[chiave] = risultato

    risultati_finali = list(
        uniche.values()
    )

    log.info("=" * 55)
    log.info("RIEPILOGO SCRAPING")
    log.info("Aziende nel CSV: %s", len(aziende))
    log.info("Aziende europee attive elaborate: %s", aziende_attive)
    log.info("Aziende escluse geograficamente: %s", aziende_escluse)
    log.info("Pagine annuncio analizzate: %s", pagine_analizzate)
    log.info("Pagine scartate: %s", pagine_scartate)
    log.info("Classificazioni Gemini eseguite: %s", classificazioni_gemini)
    log.info("Classificazioni riutilizzate dalla cache: %s", classificazioni_riutilizzate)
    log.info("Offerte europee valide: %s", len(risultati_finali))
    log.info("=" * 55)

    if not risultati_finali:
        if os.getenv("ALLOW_EMPTY_RESULTS", "").strip().lower() in {
            "1", "true", "yes", "si", "sì"
        }:
            salva_csv([])
            log.warning(
                "NESSUNA OFFERTA EUROPEA VALIDA: CSV vuoto creato. "
                "Modalità test con risultati vuoti consentiti."
            )
            log.info("CSV salvato: %s", OUTPUT_FILE)
            return

        raise RuntimeError(
            "ZERO OFFERTE EUROPEE VALIDE. "
            "Il CSV precedente viene preservato per evitare di perdere "
            "l'ultimo dataset valido; il run non viene considerato riuscito."
        )

    salva_csv(risultati_finali)
    totale_storico = aggiorna_database_storico(risultati_finali)
    log.info("Database storico aggiornato: %s offerte uniche", totale_storico)
    # La cache positiva è separata dal CSV corrente: un problema temporaneo
    # nel recupero di un board non deve cancellare la classificazione storica.
    cache_valide_aggiornata = dict(cache_precedente)
    for riga in risultati_finali:
        cache_valide_aggiornata[pulisci_url(riga["url_annuncio"])] = riga
    salva_cache_classificazioni_valide(cache_valide_aggiornata)

    log.info(
        "CSV salvato: %s",
        OUTPUT_FILE,
    )


if __name__ == "__main__":
    main()
