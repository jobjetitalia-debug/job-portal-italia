import csv
import json
import os
from pathlib import Path
from typing import Literal
from bs4 import BeautifulSoup
from google import genai
from google.genai import types
from pydantic import BaseModel, Field
import requests

ModalitaLavoro = Literal["Remoto", "Ibrido", "In sede", "Non specificata"]

Dipartimento = Literal[
    "Engineering / IT",
    "Data & AI",
    "Product",
    "Design / UX",
    "Sales & Business Dev",
    "Marketing",
    "Operations & HR",
    "Altro / Non specificato",
]

Industry = Literal[
    "Tech / Software",
    "Fintech",
    "E-commerce / Retail",
    "Consulting",
    "Healthcare / Pharma",
    "Media / Telco",
    "Manufacturing / Energy",
    "Altro / Non specificato",
]

FasciaRAL = Literal[
    "< 25.000 €",
    "25.000 - 35.000 €",
    "35.000 - 45.000 €",
    "45.000 - 60.000 €",
    "> 60.000 €",
    "Non specificata",
]


class OffertaClassificata(BaseModel):
  titolo_offerta: str = Field(description="Titolo della posizione lavorativa")
  stato_paese: str | None = Field(default=None, description="Paese / Nazione")
  citta: str | None = Field(default=None, description="Città o località")
  modalita_lavoro: ModalitaLavoro = Field(
      default="Non specificata", description="Modalità di lavoro"
  )
  industry: Industry = Field(
      default="Altro / Non specificato", description="Settore aziendale"
  )
  dipartimento: Dipartimento = Field(
      default="Altro / Non specificato", description="Funzione / Dipartimento"
  )
  livello_seniority: str | None = Field(
      default=None,
      description="Es. Junior, Mid, Senior, Lead, Manager, Internship, Non specificato",
  )
  tipo_contratto: str | None = Field(
      default=None,
      description="Es. Tempo indeterminato, Tempo determinato, Stage, P.IVA, Consulenza, Non specificato",
  )
  ral_min_eur: int | None = Field(
      default=None,
      description="RAL minima annua lorda stimata o indicata in euro (es. 42000). Converti 'k', mensilità o range se presenti nel testo.",
  )
  ral_max_eur: int | None = Field(
      default=None,
      description="RAL massima annua lorda stimata o indicata in euro (es. 50000). Se c'è un solo valore, può coincidere o restare None.",
  )


def calcola_ral_fascia(
    ral_min_eur: int | None, ral_max_eur: int | None
) -> FasciaRAL:
  valore = ral_max_eur if ral_max_eur is not None else ral_min_eur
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


def scarica_testo_pagina(url: str, timeout: int = 15) -> str:
  resp = requests.get(
      url,
      timeout=timeout,
      headers={"User-Agent": "Mozilla/5.0 (compatible; JobScraper/1.0)"},
  )
  resp.raise_for_status()
  soup = BeautifulSoup(resp.text, "html.parser")
  for tag in soup(["script", "style", "noscript"]):
    tag.decompose()
  return "\n".join(
      line.strip() for line in soup.get_text("\n").splitlines() if line.strip()
  )


def classifica_offerta_con_ai(
    client: genai.Client,
    azienda: str,
    url_annuncio: str,
    testo_annuncio: str,
    model: str = "gemini-2.5-flash",
) -> dict:
  prompt = f"""
Leggi attentamente il testo completo della job offer qui sotto (non limitarti ai metadati).
Estrai le informazioni richieste e classificala esclusivamente nelle categorie ammesse.
Se la RAL è scritta come "40k-45k", "42.000 € lordi", "3.000 € al mese x 13 mensilità", ecc., convertila in RAL annua lorda in euro in ral_min_eur e ral_max_eur.
Se non ci sono riferimenti affidabili alla RAL, imposta ral_min_eur e ral_max_eur a null.

Azienda: {azienda}
URL: {url_annuncio}

Testo annuncio:
\"\"\"
{testo_annuncio[:15000]}
\"\"\"
"""
  response = client.models.generate_content(
      model=model,
      contents=prompt,
      config=types.GenerateContentConfig(
          response_mime_type="application/json",
          response_schema=OffertaClassificata,
          temperature=0,
      ),
  )

  parsed = OffertaClassificata(**json.loads(response.text))
  ral_fascia = calcola_ral_fascia(parsed.ral_min_eur, parsed.ral_max_eur)

  return {
      "azienda": azienda,
      "titolo_offerta": parsed.titolo_offerta,
      "stato_paese": parsed.stato_paese or "",
      "citta": parsed.citta or "",
      "modalita_lavoro": parsed.modalita_lavoro,
      "industry": parsed.industry,
      "dipartimento": parsed.dipartimento,
      "livello_seniority": parsed.livello_seniority or "",
      "tipo_contratto": parsed.tipo_contratto or "",
      "ral_fascia": ral_fascia,
      "ral_min_eur": parsed.ral_min_eur if parsed.ral_min_eur is not None else "",
      "ral_max_eur": parsed.ral_max_eur if parsed.ral_max_eur is not None else "",
      "url_annuncio": url_annuncio,
  }


def leggi_aziende_target(csv_path: Path) -> list[dict]:
  with csv_path.open("r", encoding="utf-8", newline="") as f:
    return list(csv.DictReader(f))


def salva_risultati_csv(rows: list[dict], out_path: Path) -> None:
  out_path.parent.mkdir(parents=True, exist_ok=True)
  fieldnames = [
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
  with out_path.open("w", encoding="utf-8", newline="") as f:
    writer = csv.DictWriter(f, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(rows)


def main() -> None:
  api_key = os.environ.get("GEMINI_API_KEY")
  if not api_key:
    raise RuntimeError("Imposta la variabile d'ambiente GEMINI_API_KEY.")

  client = genai.Client(api_key=api_key)
  target_path = Path("aziende_target.csv")
  output_path = Path("data/offerte_classificate.csv")

  if not target_path.exists():
    raise FileNotFoundError(
        "File aziende_target.csv non trovato nella cartella corrente."
    )

  targets = leggi_aziende_target(target_path)
  risultati: list[dict] = []

  for idx, row in enumerate(targets, start=1):
    azienda = (row.get("azienda") or "").strip()
    url = (
        row.get("url_annuncio")
        or row.get("url")
        or row.get("fonte_careers")
        or ""
    ).strip()
    if not url:
      continue

    try:
      testo = scarica_testo_pagina(url)
      classificazione = classifica_offerta_con_ai(client, azienda, url, testo)
      risultati.append({
          "id_offerta": row.get("id_offerta") or str(idx),
          "data_pubblicazione": row.get("data_pubblicazione") or "",
          "ultimo_controllo": "",
          "attiva": row.get("attiva") or "TRUE",
          **classificazione,
          "fonte_careers": row.get("fonte_careers") or url,
      })
    except Exception as exc:
      risultati.append({
          "id_offerta": row.get("id_offerta") or str(idx),
          "data_pubblicazione": row.get("data_pubblicazione") or "",
          "ultimo_controllo": "",
          "attiva": "FALSE",
          "azienda": azienda,
          "titolo_offerta": f"ERRORE: {exc}",
          "stato_paese": "",
          "citta": "",
          "modalita_lavoro": "Non specificata",
          "industry": "Altro / Non specificato",
          "dipartimento": "Altro / Non specificato",
          "livello_seniority": "",
          "tipo_contratto": "",
          "ral_fascia": "Non specificata",
          "ral_min_eur": "",
          "ral_max_eur": "",
          "url_annuncio": url,
          "fonte_careers": row.get("fonte_careers") or url,
      })

  salva_risultati_csv(risultati, output_path)
  print(f"Salvati {len(risultati)} record in {output_path}")


if __name__ == "__main__":
  main()