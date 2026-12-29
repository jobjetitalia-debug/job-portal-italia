import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time
from typing import Literal
from urllib.parse import urljoin, urlparse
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


HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        " (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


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


def scarica_html_e_testo(url: str, timeout: int = 15) -> tuple[str, str]:
  try:
    resp = requests.get(url, timeout=timeout, headers=HTTP_HEADERS)
    resp.raise_for_status()
  except requests.exceptions.SSLError:
    resp = requests.get(
        url, timeout=timeout, headers=HTTP_HEADERS, verify=False
    )
    resp.raise_for_status()

  html = resp.text
  soup = BeautifulSoup(html, "html.parser")
  for tag in soup(["script", "style", "noscript"]):
    tag.decompose()
  testo = "\n".join(
      line.strip() for line in soup.get_text("\n").splitlines() if line.strip()
  )
  return html, testo


def _scopri_link_offerte(
    base_url: str, html: str, ats_tipo: str, max_offerte: int = 15
) -> list[str]:
  """Estrae eventuali URL di singole offerte/posizioni da una pagina careers/ATS."""
  soup = BeautifulSoup(html, "html.parser")
  base_domain = urlparse(base_url).netloc.lower()
  candidati: list[str] = []
  visti: set[str] = set()

  job_keywords = (
      "/job",
      "/jobs",
      "/career",
      "/careers",
      "/position",
      "/positions",
      "/opening",
      "/openings",
      "/offer",
      "/offerta",
      "/offerte",
      "/vacancy",
      "/vacancies",
      "/requisition",
      "gh_jid=",
      "lever.co/",
      "greenhouse.io/",
      "myworkdayjobs.com/",
      "successfactors",
  )
  skip_ext = (
      ".pdf",
      ".jpg",
      ".jpeg",
      ".png",
      ".gif",
      ".svg",
      ".webp",
      ".css",
      ".js",
      ".xml",
      ".zip",
      ".mailto",
  )

  for a in soup.find_all("a", href=True):
    href = (a["href"] or "").strip()
    if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
      continue
    full_url = urljoin(base_url, href)
    parsed = urlparse(full_url)
    if parsed.scheme not in ("http", "https"):
      continue
    lower_full = full_url.lower()
    if any(lower_full.endswith(ext) for ext in skip_ext):
      continue

    same_or_ats = (
        parsed.netloc.lower() == base_domain
        or any(
            k in parsed.netloc.lower()
            for k in ("greenhouse", "lever", "workday", "successfactors", "jobs")
        )
    )
    has_job_path = any(kw in lower_full for kw in job_keywords)
    has_id_param = bool(
        re.search(r"/(?:job|jobs|position|requisition|vacancy)/[^/?#]+", lower_full)
        or re.search(r"[?&](?:gh_jid|jobid|id)=", lower_full)
    )

    if same_or_ats and (has_job_path or has_id_param):
      clean_url = full_url.split("#")[0]
      if clean_url.rstrip("/") != base_url.rstrip("/") and clean_url not in visti:
        visti.add(clean_url)
        candidati.append(clean_url)
        if len(candidati) >= max_offerte:
          break

  return candidati


def _chiama_gemini_con_retry(
    client: genai.Client,
    model: str,
    prompt: str,
    max_tentativi: int = 4,
) -> str:
  attesa = 2.0
  ultimo_err: Exception | None = None
  for tentativo in range(1, max_tentativi + 1):
    try:
      response = client.models.generate_content(
          model=model,
          contents=prompt,
          config=types.GenerateContentConfig(
              response_mime_type="application/json",
              response_schema=OffertaClassificata,
              temperature=0,
          ),
      )
      return response.text
    except Exception as exc:
      ultimo_err = exc
      msg = str(exc)
      is_retryable = any(
          cod in msg
          for cod in ("503", "429", "UNAVAILABLE", "RESOURCE_EXHAUSTED")
      )
      if not is_retryable or tentativo == max_tentativi:
        raise
      time.sleep(attesa)
      attesa *= 2
  assert ultimo_err is not None
  raise ultimo_err


def classifica_offerta_con_ai(
    client: genai.Client,
    azienda: str,
    industry_default: str,
    paese_default: str,
    url_annuncio: str,
    testo_annuncio: str,
    model: str = "gemini-3.5-flash-lite",
) -> dict:
  testo_ridotto = _estratto_testo_utile(testo_annuncio, 16000)
  prompt = f"""
Leggi attentamente il testo completo della job offer qui sotto (include inizio e fine dell'annuncio).
Estrai le informazioni richieste e classificala esclusivamente nelle categorie ammesse.
Attenzione ai numeri con punto o virgola prima di tre cifre (es. "EUR 56.000", "56,000"): indicano cinquantaseimila (56000), NON decimali.
Se è indicato un minimo salariale annuo lordo (es. "minimum annual gross salary is EUR 56.000"), imposta ral_min_eur a 56000 e ral_max_eur a null se non c'è un massimo.
Se la RAL è scritta come "40k-45k", "42.000 € lordi", "3.000 € al mese x 13 mensilità", convertila in RAL annua lorda in euro.
Se non ci sono riferimenti affidabili alla RAL, imposta ral_min_eur e ral_max_eur a null.

Azienda: {azienda}
Settore indicativo: {industry_default}
Paese di riferimento: {paese_default}
URL: {url_annuncio}

Testo annuncio:
\"\"\"
{testo_ridotto}
\"\"\"
"""
  raw_json = _chiama_gemini_con_retry(client, model, prompt)
  parsed = OffertaClassificata(**json.loads(raw_json))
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

  max_offerte_per_azienda = int(os.environ.get("MAX_OFFERTE_PER_AZIENDA", "10"))
  targets = leggi_aziende_target(target_path)
  print(f"Righe lette da aziende_target.csv: {len(targets)}")

  risultati: list[dict] = []
  adesso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
  progressivo = 1

  for idx, row in enumerate(targets, start=1):
    stato_riga = (row.get("attiva") or "SI").strip().upper()
    if stato_riga in ("NO", "FALSE", "0"):
      continue

    id_azienda = (row.get("id_azienda") or f"AZ-{idx:03d}").strip()
    azienda = (row.get("azienda") or "").strip()
    industry_row = (row.get("industry") or "").strip()
    paese = (row.get("stato_sede") or "").strip()
    ats_tipo = (row.get("ats_tipo") or "").strip().lower()
    url_careers = estrai_url_da_riga(row)

    if not url_careers:
      print(f"[Riga {idx}] Nessun URL valido per '{azienda}', salto.")
      continue

    try:
      html_base, testo_base = scarica_html_e_testo(url_careers)
      if not testo_base.strip():
        raise ValueError("Testo pagina vuoto")

      sub_urls = _scopri_link_offerte(
          url_careers, html_base, ats_tipo, max_offerte=max_offerte_per_azienda
      )
      pagine_da_analizzare = sub_urls if sub_urls else [url_careers]

      for sub_idx, target_url in enumerate(pagine_da_analizzare, start=1):
        try:
          if target_url == url_careers:
            testo_offerta = testo_base
          else:
            _, testo_offerta = scarica_html_e_testo(target_url)
            if not testo_offerta.strip():
              continue

          classificazione = classifica_offerta_con_ai(
              client,
              azienda,
              industry_row,
              paese,
              target_url,
              testo_offerta,
          )
          risultati.append({
              "id_offerta": f"{id_azienda}-{sub_idx:02d}",
              "data_pubblicazione": adesso[:10],
              "ultimo_controllo": adesso,
              "attiva": "SI",
              **classificazione,
              "fonte_careers": url_careers,
          })
          progressivo += 1
          print(
              f"[Riga {idx}.{sub_idx}] OK: {classificazione['titolo_offerta']}"
              f" | {classificazione['citta'] or classificazione['stato_paese']}"
              f" | {classificazione['modalita_lavoro']}"
              f" | {classificazione['dipartimento']}"
              f" | RAL: {classificazione['ral_fascia']}"
          )
          time.sleep(0.4)
        except Exception as sub_exc:
          print(f"[Riga {idx}.{sub_idx}] ERRORE offerta {target_url}: {sub_exc}")

    except Exception as exc:
      print(f"[Riga {idx}] ERRORE su {url_careers}: {exc}")
      risultati.append({
          "id_offerta": f"{id_azienda}-00",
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
          "url_annuncio": url_careers,
          "fonte_careers": url_careers,
      })

  salva_risultati_csv(risultati, output_path)
  print(f"Salvati {len(risultati)} record in {output_path}")


if __name__ == "__main__":
  main()