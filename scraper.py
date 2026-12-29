import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from typing import Literal
from bs4 import BeautifulSoup
from google import genai
from google.genai import types
from pydantic import BaseModel, Field
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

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
  titolo_offerta: str = Field(
      description="Titolo della posizione lavorativa o sezione carriere"
  )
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
      description=(
          "Es. Junior, Mid, Senior, Lead, Manager, Internship, Non specificato"
      ),
  )
  tipo_contratto: str | None = Field(
      default=None,
      description=(
          "Es. Tempo indeterminato, Tempo determinato, Stage, P.IVA,"
          " Consulenza, Non specificato"
      ),
  )
  ral_min_eur: int | None = Field(
      default=None,
      description=(
          "RAL minima annua lorda in euro come intero (es. per 'EUR 56.000'"
          " scrivi 56000). Converti 'k', mensilità o importi minimi da CCNL."
      ),
  )
  ral_max_eur: int | None = Field(
      default=None,
      description=(
          "RAL massima annua lorda in euro come intero (es. 50000). Se è"
          " indicato solo il minimo, lascia None."
      ),
  )


def _converti_importo_euro(grezzo: str) -> int | None:
  s = grezzo.strip().replace(" ", "")
  if not s:
    return None
  if "." in s and "," in s:
    if s.rfind(".") > s.rfind(","):
      s_num = s.replace(",", "")
    else:
      s_num = s.replace(".", "").replace(",", ".")
  elif "." in s:
    parti = s.split(".")
    s_num = "".join(parti) if len(parti[-1]) == 3 else s
  elif "," in s:
    parti = s.split(",")
    s_num = "".join(parti) if len(parti[-1]) == 3 else s.replace(",", ".")
  else:
    s_num = s
  try:
    val = int(round(float(s_num)))
    return val if val >= 5000 else None
  except ValueError:
    return None


def estrai_ral_fallback_regex(testo: str) -> tuple[int | None, int | None]:
  pattern_annuo = re.compile(
      r"(?:minimum\s+annual\s+gross\s+salary|annual\s+gross\s+salary|gross\s+salary|ral|stipendio\s+annuo\s+lordo)[^\n\.]{0,120}?(?:EUR|€|euro)\s*([0-9]{1,3}(?:[.,][0-9]{3})*(?:[.,][0-9]{1,2})?)",
      flags=re.IGNORECASE,
  )
  m = pattern_annuo.search(testo)
  if m:
    min_val = _converti_importo_euro(m.group(1))
    if min_val is not None:
      return min_val, None
  return None, None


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


def _estratto_testo_utile(testo: str, max_chars: int = 16000) -> str:
  if len(testo) <= max_chars:
    return testo
  meta = max_chars // 2
  return testo[:meta] + "\n...\n" + testo[-meta:]


def scarica_testo_pagina(url: str, timeout: int = 15) -> str:
  headers = {
      "User-Agent": (
          "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
          " (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
      )
  }
  try:
    resp = requests.get(url, timeout=timeout, headers=headers)
    resp.raise_for_status()
  except requests.exceptions.SSLError:
    resp = requests.get(url, timeout=timeout, headers=headers, verify=False)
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
    paese_default: str,
    url_annuncio: str,
    testo_annuncio: str,
    model: str = "gemini-3.5-flash-lite",
) -> dict:
  testo_ridotto = _estratto_testo_utile(testo_annuncio, 16000)
  prompt = f"""
Leggi attentamente il testo qui sotto (include inizio e fine della pagina).
Estrai le informazioni richieste e classificala esclusivamente nelle categorie ammesse.
Attenzione ai numeri con punto o virgola prima di tre cifre (es. "EUR 56.000", "56,000"): indicano cinquantaseimila (56000), NON decimali.
Se è indicato un minimo salariale annuo lordo (es. "minimum annual gross salary is EUR 56.000"), imposta ral_min_eur a 56000 e ral_max_eur a null se non c'è un massimo.
Se la RAL è scritta come "40k-45k", "42.000 € lordi", "3.000 € al mese x 13 mensilità", convertila in RAL annua lorda in euro.
Se non ci sono riferimenti affidabili alla RAL, imposta ral_min_eur e ral_max_eur a null.

Azienda: {azienda}
Paese di riferimento: {paese_default}
URL: {url_annuncio}

Testo pagina:
\"\"\"
{testo_ridotto}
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
  ral_min = parsed.ral_min_eur
  ral_max = parsed.ral_max_eur

  if ral_min is None and ral_max is None:
    ral_min, ral_max = estrai_ral_fallback_regex(testo_annuncio)

  ral_fascia = calcola_ral_fascia(ral_min, ral_max)

  return {
      "azienda": azienda,
      "titolo_offerta": parsed.titolo_offerta,
      "stato_paese": parsed.stato_paese or paese_default or "",
      "citta": parsed.citta or "",
      "modalita_lavoro": parsed.modalita_lavoro,
      "industry": parsed.industry,
      "dipartimento": parsed.dipartimento,
      "livello_seniority": parsed.livello_seniority or "",
      "tipo_contratto": parsed.tipo_contratto or "",
      "ral_fascia": ral_fascia,
      "ral_min_eur": ral_min if ral_min is not None else "",
      "ral_max_eur": ral_max if ral_max is not None else "",
      "url_annuncio": url_annuncio,
  }


def leggi_aziende_target(csv_path: Path) -> list[dict]:
  with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
    sample = f.read(2048)
    f.seek(0)
    try:
      dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
      reader = csv.DictReader(f, dialect=dialect)
    except csv.Error:
      reader = csv.DictReader(f)
    return list(reader)


def estrai_url_da_riga(row: dict) -> str:
  lower_map = {
      (k or "").strip().lower(): (v or "").strip() for k, v in row.items()
  }
  for chiave in (
      "url_careers",
      "url_annuncio",
      "url",
      "fonte_careers",
      "career_url",
      "careers_url",
      "link",
  ):
    val = lower_map.get(chiave, "")
    if val:
      if val.startswith(("http://", "https://")):
        return val
      if "." in val and " " not in val:
        return "https://" + val
  return ""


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
  print(f"Righe lette da aziende_target.csv: {len(targets)}")
  risultati: list[dict] = []
  adesso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

  for idx, row in enumerate(targets, start=1):
    stato_riga = (row.get("attiva") or "SI").strip().upper()
    if stato_riga in ("NO", "FALSE", "0"):
      continue

    azienda = (row.get("azienda") or "").strip()
    paese = (row.get("stato_sede") or "").strip()
    url = estrai_url_da_riga(row)
    if not url:
      print(f"[Riga {idx}] Nessun URL valido per '{azienda}', salto.")
      continue

    try:
      testo = scarica_testo_pagina(url)
      if not testo.strip():
        raise ValueError("Testo pagina vuoto")
      classificazione = classifica_offerta_con_ai(
          client, azienda, paese, url, testo
      )
      risultati.append({
          "id_offerta": (row.get("id_azienda") or str(idx)).strip(),
          "data_pubblicazione": adesso[:10],
          "ultimo_controllo": adesso,
          "attiva": "SI",
          **classificazione,
          "fonte_careers": url,
      })
      print(
          f"[Riga {idx}] OK: {classificazione['titolo_offerta']} | RAL:"
          f" {classificazione['ral_fascia']}"
          f" ({classificazione['ral_min_eur']}-{classificazione['ral_max_eur']})"
      )
    except Exception as exc:
      print(f"[Riga {idx}] ERRORE su {url}: {exc}")
      risultati.append({
          "id_offerta": (row.get("id_azienda") or str(idx)).strip(),
          "data_pubblicazione": adesso[:10],
          "ultimo_controllo": adesso,
          "attiva": "NO",
          "azienda": azienda,
          "titolo_offerta": f"ERRORE: {exc}",
          "stato_paese": paese,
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
          "fonte_careers": url,
      })

  salva_risultati_csv(risultati, output_path)
  print(f"Salvati {len(risultati)} record in {output_path}")


if __name__ == "__main__":
  main()