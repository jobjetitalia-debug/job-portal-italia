
import csv
import hashlib
import json
import logging
import os
import re
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urljoin, urlparse, urldefrag

import requests
from bs4 import BeautifulSoup
from google import genai
from google.genai import types
from pydantic import BaseModel, Field


# ============================================================
# CONFIGURAZIONE
# ============================================================

MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
MAX_OFFERTE = int(os.getenv("MAX_OFFERTE_PER_AZIENDA", "15"))
TIMEOUT = int(os.getenv("HTTP_TIMEOUT", "25"))
PAUSA = float(os.getenv("PAUSA_RICHIESTE", "0.5"))

INPUT_FILE = Path("aziende_target.csv")
OUTPUT_FILE = Path("data/offerte_classificate.csv")

LOG_FILE = Path("data/scraper.log")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "it-IT,it;q=0.9,en;q=0.8",
}

MODALITA = Literal[
    "Remoto",
    "Ibrido",
    "In sede",
    "Non specificata",
]

DIPARTIMENTI = Literal[
    "Engineering / IT",
    "Data & AI",
    "Product",
    "Design / UX",
    "Sales & Business Dev",
    "Marketing",
    "Finance & Accounting",
    "Legal & Compliance",
    "Operations & HR",
    "Customer Support",
    "Supply Chain & Procurement",
    "Altro / Non specificato",
]

INDUSTRY = Literal[
    "Tech / Software",
    "Fintech",
    "Finance & Banking",
    "E-commerce / Retail",
    "Consulting",
    "Healthcare / Pharma",
    "Media / Telco",
    "Manufacturing / Energy",
    "Automotive",
    "Logistics & Transport",
    "Other",
    "Altro / Non specificato",
]

RAL_FASCE = [
    "< 25.000 €",
    "25.000 - 35.000 €",
    "35.000 - 45.000 €",
    "45.000 - 60.000 €",
    "> 60.000 €",
    "Non specificata",
]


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
# MODELLO DATI GEMINI
# ============================================================

class OffertaClassificata(BaseModel):

    is_job_offer: bool = Field(
        description="True solo se il testo descrive una posizione lavorativa concreta."
    )

    titolo_offerta: str = ""

    data_pubblicazione: str | None = None

    stato_paese: str | None = None

    citta: str | None = None

    modalita_lavoro: MODALITA = "Non specificata"

    industry: INDUSTRY = "Altro / Non specificato"

    dipartimento: DIPARTIMENTI = "Altro / Non specificato"

    livello_seniority: str | None = None

    tipo_contratto: str | None = None

    ral_min_eur: int | None = None

    ral_max_eur: int | None = None


# ============================================================
# NORMALIZZAZIONE TESTO
# ============================================================

def normalizza_testo(testo: str) -> str:

    testo = unicodedata.normalize("NFKC", testo or "")

    testo = re.sub(r"\s+", " ", testo)

    return testo.strip()


def pulisci_url(url: str) -> str:

    url = urldefrag(url)[0].strip()

    return url.rstrip("/")


def id_stabile(url: str) -> str:

    digest = hashlib.sha256(
        pulisci_url(url).encode("utf-8")
    ).hexdigest()[:14]

    return "JJ-" + digest.upper()


# ============================================================
# HTTP E DOWNLOAD
# ============================================================

SESSION = requests.Session()
SESSION.headers.update(HEADERS)


def scarica_pagina(url: str) -> tuple[str, str]:

    ultimo_errore = None

    for tentativo in range(3):

        try:

            response = SESSION.get(
                url,
                timeout=TIMEOUT,
                allow_redirects=True,
            )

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
                x.strip()
                for x in soup.get_text("\n").splitlines()
                if x.strip()
            )

            return html, testo

        except requests.RequestException as exc:

            ultimo_errore = exc

            log.warning(
                "Download fallito %s (tentativo %s): %s",
                url,
                tentativo + 1,
                exc,
            )

            time.sleep(2 ** tentativo)

    raise RuntimeError(
        f"Impossibile scaricare {url}: {ultimo_errore}"
    )


# ============================================================
# DATA PUBBLICAZIONE
# ============================================================

def estrai_data_pubblicazione(html: str) -> str:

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

    for script in soup.find_all(
        "script",
        type="application/ld+json",
    ):

        try:

            dati = json.loads(script.string or script.get_text())

            elementi = dati if isinstance(dati, list) else [dati]

            for elemento in elementi:

                if isinstance(elemento, dict):

                    if elemento.get("@type") == "JobPosting":

                        valore = elemento.get("datePosted")

                        if valore:

                            return str(valore)[:10]

                    graph = elemento.get("@graph", [])

                    for item in graph:

                        if (
                            isinstance(item, dict)
                            and item.get("@type") == "JobPosting"
                            and item.get("datePosted")
                        ):

                            return str(item["datePosted"])[:10]

        except (ValueError, TypeError):
            continue

    return ""


# ============================================================
# ESTRAZIONE RAL
# ============================================================

def converti_importo(numero: str) -> int | None:

    numero = numero.strip().replace(" ", "")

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


def estrai_ral_regex(testo: str) -> tuple[int | None, int | None]:

    testo = normalizza_testo(testo).lower()

    # Gli importi in valuta diversa dall'euro non vengono
    # convertiti senza un tasso di cambio verificato.

    if re.search(r"\b(?:usd|gbp|chf|dollar|pound)\b", testo):

        # Non blocchiamo tutta la ricerca:
        # le espressioni in euro vengono cercate separatamente.
        pass

    # Intervalli annuali espressi in k.
    match = re.search(
        r"(?:€|eur)?\s*(\d{2,3}(?:[.,]\d+)?)\s*k"
        r"\s*[-–]\s*(?:€|eur)?\s*(\d{2,3}(?:[.,]\d+)?)\s*k",
        testo,
    )

    if match:

        return (
            int(float(match.group(1).replace(",", ".")) * 1000),
            int(float(match.group(2).replace(",", ".")) * 1000),
        )

    # Intervalli annuali in euro.
    match = re.search(
        r"(?:ral|salary|gross|stipendio|compenso|retribuzione)"
        r".{0,80}?"
        r"(\d{2,3}(?:[.,]\d{3})+)"
        r"\s*[-–]\s*"
        r"(\d{2,3}(?:[.,]\d{3})+)",
        testo,
    )

    if match:

        minimo = converti_importo(match.group(1))
        massimo = converti_importo(match.group(2))

        if minimo and massimo:

            return minimo, massimo

    # Importo mensile x 13/14 mensilità.
    match = re.search(
        r"(\d{1,2}(?:[.,]\d{3})*)\s*€?\s*"
        r"(?:euro)?\s*(?:al mese|/mese|mensili|monthly)"
        r".{0,30}?"
        r"(?:x|per|×)?\s*(13|14|12)\s*mensilit",
        testo,
    )

    if match:

        importo = converti_importo(match.group(1))

        if importo:

            totale = importo * int(match.group(2))

            if totale >= 5000:

                return totale, None

    # Importo annuale esplicito.
    pattern_annuo = re.compile(
        r"(?:ral|salary|gross salary|annual salary|"
        r"stipendio annuo lordo|retribuzione annua lorda|"
        r"compenso annuo|annual gross)"
        r".{0,100}?"
        r"(?:€|eur|euro)\s*"
        r"(\d{1,3}(?:[.,]\d{3})+|\d{2,3}\s*k)",
        re.I,
    )

    match = pattern_annuo.search(testo)

    if match:

        valore = match.group(1)

        if "k" in valore:

            return int(float(valore.replace("k", "")) * 1000), None

        importo = converti_importo(valore)

        if importo:

            return importo, None

    # Importo in euro con indicazione annuale vicina.
    match = re.search(
        r"(?:€|eur|euro)\s*"
        r"(\d{1,3}(?:[.,]\d{3})+)"
        r".{0,50}?(?:annui|annuo|annuale|year|per year)",
        testo,
    )

    if match:

        importo = converti_importo(match.group(1))

        if importo:
            return importo, None

    return None, None


def calcola_fascia_ral(
    minimo: int | None,
    massimo: int | None,
) -> str:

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
# SCOPERTA LINK ANNUNCI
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
    "luce-gas",
    "offerte-casa",
    "energia-",
)


def scopri_link_offerte(
    base_url: str,
    html: str,
) -> list[str]:

    soup = BeautifulSoup(html, "html.parser")

    candidati = []

    visti = set()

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

        if any(parola in lower for parola in PAROLE_ESCLUSE):
            continue

        if any(
            lower.endswith(ext)
            for ext in (".pdf", ".jpg", ".png", ".css", ".js", ".zip")
        ):
            continue

        testo_link = link.get_text(" ", strip=True).lower()

        riconoscibile = (
            any(parola in lower for parola in PAROLE_JOB)
            or any(
                parola in testo_link
                for parola in (
                    "apply",
                    "view job",
                    "view position",
                    "candidati",
                    "scopri la posizione",
                    "visualizza offerta",
                    "job description",
                )
            )
        )

        if riconoscibile and url not in visti:

            visti.add(url)

            candidati.append(url)

        if len(candidati) >= MAX_OFFERTE:
            break

    return candidati


# ============================================================
# VALIDAZIONE E CLASSIFICAZIONE AI
# ============================================================

def estrai_testo_utile(testo: str, limite: int = 18000) -> str:

    testo = testo.strip()

    if len(testo) <= limite:
        return testo

    meta = limite // 2

    return testo[:meta] + "\n...\n" + testo[-meta:]


def chiama_gemini(
    client: genai.Client,
    prompt: str,
    tentativi: int = 4,
) -> OffertaClassificata:

    for numero in range(tentativi):

        try:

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
                raise ValueError("Risposta Gemini vuota")

            return OffertaClassificata.model_validate_json(
                response.text
            )

        except Exception as exc:

            messaggio = str(exc).lower()

            retry = any(
                x in messaggio
                for x in (
                    "429",
                    "503",
                    "500",
                    "unavailable",
                    "resource_exhausted",
                    "timeout",
                )
            )

            if not retry or numero == tentativi - 1:
                raise

            attesa = 2 ** (numero + 1)

            log.warning(
                "Errore Gemini. Nuovo tentativo tra %s secondi.",
                attesa,
            )

            time.sleep(attesa)

    raise RuntimeError("Classificazione Gemini fallita")


def classifica_offerta(
    client: genai.Client,
    azienda: str,
    industry_default: str,
    paese_default: str,
    url: str,
    testo: str,
) -> dict | None:

    testo = estrai_testo_utile(testo)

    ral_min, ral_max = estrai_ral_regex(testo)

    prompt = f"""
Sei un sistema professionale di classificazione di offerte di lavoro
per il portale italiano JobJet Italia.

Devi analizzare il testo e restituire esclusivamente i dati richiesti.

REGOLA FONDAMENTALE:
is_job_offer deve essere true SOLO se la pagina descrive una posizione
lavorativa concreta, con titolo o mansione identificabile.

Restituisci false per:
- pagine generiche Careers;
- pagine aziendali;
- candidature spontanee;
- pagine commerciali;
- login;
- pagine di registrazione;
- pagine di ricerca senza una posizione concreta;
- pagine informative sui programmi aziendali.

CLASSIFICAZIONE:

Modalità:
- Remoto: remote, fully remote, lavoro da casa.
- Ibrido: hybrid, smart working parziale.
- In sede: onsite, on-site, office-based.
- Non specificata: nessuna informazione attendibile.

Dipartimenti:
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

Industry:
Utilizza le categorie previste dal modello.
Considera il settore dell'azienda, non la mansione.

SENIORITY:
Junior, Mid, Senior, Lead, Manager, Director, Executive,
Internship oppure Non specificato.

CONTRATTO:
Tempo indeterminato, Tempo determinato, Stage, Apprendistato,
Part-time, Full-time, Freelance, P.IVA, Consulenza oppure
Non specificato.

RAL:
- Restituisci esclusivamente valori in euro annui lordi.
- 40k significa 40000.
- 42.000 significa 42000.
- 3000 euro mensili x 13 mensilità significa 39000.
- Non confondere gli stipendi mensili con quelli annuali.
- Non inventare valori.
- Non convertire valute straniere senza un tasso verificato.
- Se non disponibile, restituisci null.

DATA:
Inserisci la data di pubblicazione solo se presente nel testo.
Non utilizzare la data odierna come data di pubblicazione.

AZIENDA: {azienda}
SETTORE AZIENDALE INDICATIVO: {industry_default}
PAESE INDICATIVO: {paese_default}
URL: {url}

TESTO DELLA PAGINA:

--- INIZIO ---
{testo}
--- FINE ---
"""

    risultato = chiama_gemini(client, prompt)

    if not risultato.is_job_offer:
        log.info("Pagina scartata: non è un annuncio | %s", url)
        return None

    titolo = normalizza_testo(risultato.titolo_offerta)

    if len(titolo) < 3:
        return None

    if ral_min is None and ral_max is None:

        ral_min = risultato.ral_min_eur
        ral_max = risultato.ral_max_eur

    elif risultato.ral_min_eur or risultato.ral_max_eur:

        # I valori AI vengono utilizzati solo se il parser
        # deterministico non ha trovato una RAL completa.
        if ral_min is None:
            ral_min = risultato.ral_min_eur

        if ral_max is None:
            ral_max = risultato.ral_max_eur

    if ral_min and ral_max and ral_min > ral_max:
        ral_min, ral_max = ral_max, ral_min

    return {
        "azienda": azienda,
        "titolo_offerta": titolo,
        "stato_paese": risultato.stato_paese or paese_default,
        "citta": risultato.citta or "",
        "modalita_lavoro": risultato.modalita_lavoro,
        "industry": risultato.industry,
        "dipartimento": risultato.dipartimento,
        "livello_seniority": risultato.livello_seniority or "",
        "tipo_contratto": risultato.tipo_contratto or "",
        "ral_min_eur": ral_min or "",
        "ral_max_eur": ral_max or "",
        "ral_fascia": calcola_fascia_ral(ral_min, ral_max),
        "data_pubblicazione": risultato.data_pubblicazione or "",
        "url_annuncio": url,
    }


# ============================================================
# LETTURA AZIENDE
# ============================================================

def leggi_aziende(path: Path) -> list[dict]:

    with path.open(
        "r",
        encoding="utf-8-sig",
        newline="",
    ) as file:

        reader = csv.DictReader(file)

        if not reader.fieldnames:
            raise ValueError("CSV aziende_target.csv senza intestazioni")

        return [
            {
                (k or "").strip().lower(): (v or "").strip()
                for k, v in row.items()
            }
            for row in reader
        ]


# ============================================================
# SALVATAGGIO CSV
# ============================================================

CAMPI_CSV = [
    "id_offerta",
    "data_pubblicazione",
    "ultimo_controllo",
    "attiva",
    "azienda",
    "titolo_offerta",
    "stato_paese",
    "citta",
    "modalita_lavoro",
    "industry",
    "dipartimento",
    "livello_seniority",
    "tipo_contratto",
    "ral_fascia",
    "ral_min_eur",
    "ral_max_eur",
    "url_annuncio",
    "fonte_careers",
]


def salva_csv(risultati: list[dict]) -> None:

    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)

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


# ============================================================
# MAIN
# ============================================================

def main():

    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key:
        raise RuntimeError("GEMINI_API_KEY non configurata")

    if not INPUT_FILE.exists():
        raise FileNotFoundError(INPUT_FILE)

    client = genai.Client(api_key=api_key)

    aziende = leggi_aziende(INPUT_FILE)

    risultati = []

    ultimo_controllo = datetime.now(
        timezone.utc
    ).isoformat(timespec="seconds")

    log.info("Aziende da analizzare: %s", len(aziende))
    log.info("Modello Gemini: %s", MODEL)

    for indice, azienda_row in enumerate(aziende, start=1):

        azienda = azienda_row.get("azienda", "")

        id_azienda = azienda_row.get(
            "id_azienda",
            f"AZ-{indice:03d}",
        )

        stato = azienda_row.get("attiva", "SI").upper()

        if stato in ("NO", "FALSE", "0"):
            continue

        url_careers = (
            azienda_row.get("url_careers")
            or azienda_row.get("url")
            or ""
        )

        if not url_careers.startswith(("http://", "https://")):

            log.warning("URL non valido per %s", azienda)
            continue

        paese = azienda_row.get("stato_sede", "")

        industry = azienda_row.get("industry", "")

        log.info(
            "[%s/%s] Analisi %s",
            indice,
            len(aziende),
            azienda,
        )

        try:

            html_base, testo_base = scarica_pagina(url_careers)

            link_offerte = scopri_link_offerte(
                url_careers,
                html_base,
            )

            # Non classifichiamo automaticamente la pagina careers
            # come un annuncio quando non troviamo link individuali.
            if not link_offerte:

                log.warning(
                    "Nessun link individuale trovato per %s",
                    azienda,
                )

                continue

            log.info(
                "%s: trovati %s link",
                azienda,
                len(link_offerte),
            )

            for numero, url in enumerate(
                link_offerte,
                start=1,
            ):

                try:

                    html, testo = scarica_pagina(url)

                    if len(testo) < 150:
                        continue

                    classificazione = classifica_offerta(
                        client,
                        azienda,
                        industry,
                        paese,
                        url,
                        testo,
                    )

                    if classificazione is None:
                        continue

                    data_pubblicazione = (
                        classificazione.pop("data_pubblicazione")
                        or estrai_data_pubblicazione(html)
                    )

                    risultato = {
                        "id_offerta": id_stabile(url),
                        "data_pubblicazione": data_pubblicazione,
                        "ultimo_controllo": ultimo_controllo,
                        "attiva": "SI",
                        **classificazione,
                        "fonte_careers": url_careers,
                    }

                    risultati.append(risultato)

                    log.info(
                        "OFFERTA OK | %s | %s | RAL %s",
                        azienda,
                        risultato["titolo_offerta"],
                        risultato["ral_fascia"],
                    )

                    time.sleep(PAUSA)

                except Exception as exc:

                    log.exception(
                        "Errore annuncio %s: %s",
                        url,
                        exc,
                    )

        except Exception as exc:

            log.exception(
                "Errore azienda %s: %s",
                azienda,
                exc,
            )

    # Elimina duplicati per URL.
    uniche = {}

    for risultato in risultati:

        chiave = pulisci_url(risultato["url_annuncio"])

        uniche[chiave] = risultato

    risultati_finali = list(uniche.values())

    salva_csv(risultati_finali)

    log.info("=" * 50)
    log.info("ELABORAZIONE TERMINATA")
    log.info("Aziende analizzate: %s", len(aziende))
    log.info("Offerte valide: %s", len(risultati_finali))
    log.info("File prodotto: %s", OUTPUT_FILE)
    log.info("=" * 50)


if __name__ == "__main__":
    main()
