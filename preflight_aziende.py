import csv
import json
import os
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urlparse

import scraper


INPUT = Path("aziende_target.csv")
OUTPUT_JSON = Path("preflight_link_aziende.json")
OUTPUT_CSV = Path("preflight_link_aziende.csv")
WORKERS = int(os.getenv("PREFLIGHT_WORKERS", "12"))

# Preflight più rapido e prudente: nessuna classificazione Gemini.
scraper.TIMEOUT = int(os.getenv("HTTP_TIMEOUT", "12"))
scraper.PAUSA = float(os.getenv("PAUSA_RICHIESTE", "0.2"))


def analizza_azienda(row):
    azienda = row.get("azienda", "")
    url = (row.get("url_careers") or row.get("url") or "").strip()
    risultato = {
        "id_azienda": row.get("id_azienda", ""),
        "azienda": azienda,
        "ats_tipo": row.get("ats_tipo", ""),
        "url_careers": url,
        "stato": "ERRORE",
        "numero_link": 0,
        "link_esempio_1": "",
        "link_esempio_2": "",
        "link_esempio_3": "",
        "errore": "",
    }

    if row.get("attiva", "SI").strip().upper() in ("NO", "FALSE", "0"):
        risultato["stato"] = "DISATTIVA"
        return risultato

    if not url.startswith(("https://", "http://")):
        risultato.update(stato="URL_NON_VALIDO", errore="URL assente o non HTTP")
        return risultato

    try:
        host = urlparse(url).netloc.lower()
        ats_diretto = (
            "jobs.deel.com" in host
            or scraper.is_workday_url(url)
            or scraper.is_oracle_url(url)
        )

        if ats_diretto:
            links = scraper.scopri_link_offerte(url, None)
            if not links:
                risultato["stato"] = "NESSUN_LINK"
                return risultato
        else:
            html, _ = scraper.scarica_pagina(url)
            if not html:
                risultato["stato"] = "PAGINA_NON_ACCESSIBILE"
                return risultato
            links = scraper.scopri_link_offerte(url, html)

        unici = list(dict.fromkeys(
            link for link in (links or [])
            if isinstance(link, str) and scraper.is_job_detail_url(link)
        ))
        risultato["numero_link"] = len(unici)
        for indice, link in enumerate(unici[:3], start=1):
            risultato[f"link_esempio_{indice}"] = link
        risultato["stato"] = "LINK_TROVATI" if unici else "NESSUN_LINK"
        return risultato

    except Exception as exc:
        risultato["stato"] = "ERRORE"
        risultato["errore"] = f"{type(exc).__name__}: {exc}"[:300]
        return risultato


def main():
    if not INPUT.exists():
        raise FileNotFoundError(INPUT)

    aziende = scraper.leggi_aziende(INPUT)
    if not aziende:
        raise RuntimeError("Il CSV aziende è vuoto")

    print(f"Preflight link: {len(aziende)} aziende | worker={WORKERS} | Gemini disattivato")
    inizio = time.monotonic()
    risultati = []

    with ThreadPoolExecutor(max_workers=WORKERS) as executor:
        futures = {executor.submit(analizza_azienda, row): row for row in aziende}
        for future in as_completed(futures):
            risultato = future.result()
            risultati.append(risultato)
            print(
                f'{risultato["id_azienda"]} | {risultato["azienda"]} | '
                f'{risultato["stato"]} | link={risultato["numero_link"]}'
            )

    risultati.sort(key=lambda item: item["id_azienda"])
    OUTPUT_JSON.write_text(
        json.dumps(risultati, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    campi = list(risultati[0].keys()) if risultati else []
    with OUTPUT_CSV.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=campi)
        writer.writeheader()
        writer.writerows(risultati)

    conteggi = Counter(item["stato"] for item in risultati)
    con_link = sum(item["numero_link"] > 0 for item in risultati)
    durata = time.monotonic() - inizio

    print("\\nRIEPILOGO PREFLIGHT:")
    for stato, numero in sorted(conteggi.items()):
        print(f"{stato}: {numero}")
    print(f"Aziende con almeno un link individuale: {con_link}/{len(risultati)}")
    print(f"Durata: {durata:.1f} secondi")
    print("Nessuna chiamata Gemini è stata eseguita.")


if __name__ == "__main__":
    main()
