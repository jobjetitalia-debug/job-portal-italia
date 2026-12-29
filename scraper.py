import csv
import hashlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from urllib.parse import urljoin

import pandas as pd
import requests
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
}

CITIES = [
    "Milano", "Roma", "Torino", "Bologna", "Firenze", "Napoli", "Brescia",
    "Bergamo", "Verona", "Padova", "Venezia", "Genova", "Trieste", "Parma",
    "Modena", "Bari", "Palermo", "Catania", "Cagliari", "Trento", "Bolzano",
    "Parigi", "Berlino", "Monaco", "Madrid", "Barcellona", "Zurigo", "Ginevra",
    "Londra", "Amsterdam", "Bruxelles", "Vienna", "Dublino", "Stoccolma", "Remote", "Remoto"
]

DEPT_RULES = {
    "Software & IT": ["software", "developer", "backend", "frontend", "fullstack", "full stack", "devops", "cloud", "it ", "cyber", "security", "qa ", "engineer"],
    "Data & Analytics": ["data", "analytics", "bi ", "business intelligence", "scientist", "machine learning", "ai ", "artificial intelligence"],
    "Marketing & Comunicazione": ["marketing", "brand", "communication", "comunicazione", "social media", "pr ", "digital", "content", "merchandising"],
    "Sales & Account Management": ["sales", "commerciale", "account", "business development", "key account", "vendite", "retail", "store"],
    "Accounting & Finance": ["accounting", "finance", "controller", "controlling", "audit", "tax", "amministr", "bilancio", "tesoreria", "financial"],
    "Operations & Supply Chain": ["supply chain", "logistics", "logistica", "operations", "procurement", "purchasing", "acquisti", "production", "produzione", "plant", "maintenance", "manutenzione"],
    "HR & People": ["hr ", "human resources", "recruiter", "talent", "people", "risorse umane", "payroll"],
    "Legal & Compliance": ["legal", "compliance", "privacy", "gdpr", "avvocato", "legale", "governance", "risk"],
    "R&D / Ricerca": ["r&d", "research", "ricerca", "clinical", "scientist", "lab", "sviluppo prodotto", "innovation"],
}

LEVEL_RULES = {
    "Stage / Tirocinio": ["stage", "intern", "internship", "tirocinio", "apprendistato"],
    "Entry Level / Junior": ["junior", "jr", "graduate", "neolaureat", "entry", "trainee"],
    "Lead / Manager": ["manager", "lead", "head of", "responsabile", "team lead", "supervisor"],
    "Executive / Director": ["director", "vp ", "chief", "executive", "cfo", "cto", "ceo", "coo"],
    "Avanzato / Senior": ["senior", "sr.", "sr ", "principal", "expert", "specialist"],
}


def classify_text(text: str, rules: dict, default: str) -> str:
    t = text.lower()
    for label, keywords in rules.items():
        if any(k in t for k in keywords):
            return label
    return default


def detect_work_mode(text: str) -> str:
    t = text.lower()
    if any(k in t for k in ["full remote", "100% remote", "completely remote", "remoto completo", "fully remote"]):
        return "Full Remote"
    if any(k in t for k in ["hybrid", "ibrido", "smart working", "smartworking"]):
        return "Ibrido"
    if any(k in t for k in ["on-site", "onsite", "in sede", "in presenza"]):
        return "In sede"
    return "Non indicata"


def detect_city(text: str, default_country: str) -> str:
    for city in CITIES:
        if re.search(rf"\b{re.escape(city)}\b", text, flags=re.IGNORECASE):
            if city.lower() in ("remote", "remoto"):
                return "Remoto"
            return city
    return "Italia / Multipla" if default_country == "Italia" else "Europa / Multipla"


def extract_ral(text: str):
    match = re.search(r"(\d{2})[.\s]?000\s*[-–a]\s*(\d{2})[.\s]?000", text)
    if match:
        rmin = int(match.group(1)) * 1000
        rmax = int(match.group(2)) * 1000
        avg = (rmin + rmax) / 2
        if avg < 25000:
            fascia = "<25k"
        elif avg < 30000:
            fascia = "25k-30k"
        elif avg < 35000:
            fascia = "30k-35k"
        elif avg < 45000:
            fascia = "35k-45k"
        elif avg < 60000:
            fascia = "45k-60k"
        else:
            fascia = ">60k"
        return fascia, rmin, rmax
    return "Non indicata", None, None


def make_id(url: str) -> str:
    return "OFF-" + hashlib.md5(url.encode("utf-8")).hexdigest()[:8].upper()


def scrape_company(row: dict, today: str) -> list:
    offers = []
    url = row["url_careers"]
    try:
        resp = requests.get(url, headers=HEADERS, timeout=12)
        if resp.status_code != 200:
            print(f"[SKIP] {row['azienda']} -> HTTP {resp.status_code}")
            return offers
        soup = BeautifulSoup(resp.text, "html.parser")
        seen_urls = set()

        for a in soup.find_all("a", href=True):
            title = " ".join(a.get_text(" ", strip=True).split())
            href = a["href"].strip()
            if len(title) < 6 or len(title) > 130:
                continue
            low = (title + " " + href).lower()
            if not any(k in low for k in ["job", "position", "career", "offerta", "role", "vacancy", "opening", "lavora", "candidati", "apply"]):
                continue
            full_url = urljoin(url, href)
            if full_url in seen_urls or full_url.rstrip("/") == url.rstrip("/"):
                continue
            seen_urls.add(full_url)

            context_text = f"{title} {a.parent.get_text(' ', strip=True) if a.parent else ''}"[:260]
            fascia, rmin, rmax = extract_ral(context_text)
            citta = detect_city(context_text, row.get("stato_sede", "Italia"))

            offers.append({
                "id_offerta": make_id(full_url),
                "data_pubblicazione": today,
                "ultimo_controllo": today,
                "attiva": "SI",
                "azienda": row["azienda"],
                "titolo_offerta": title,
                "stato_paese": row["stato_sede"],
                "citta": citta,
                "modalita_lavoro": detect_work_mode(context_text),
                "industry": row["industry"],
                "dipartimento": classify_text(title, DEPT_RULES, "Altro"),
                "livello_seniority": classify_text(title, LEVEL_RULES, "Intermedio / Mid"),
                "tipo_contratto": "Non indicato",
                "ral_fascia": fascia,
                "ral_min_eur": rmin,
                "ral_max_eur": rmax,
                "url_annuncio": full_url,
                "fonte_careers": url,
            })
            if len(offers) >= 60:
                break
    except Exception as exc:
        print(f"[ERR] {row['azienda']}: {exc}")
    return offers


def sync_google_sheet(df: pd.DataFrame):
    creds_json = os.environ.get("GOOGLE_CREDENTIALS", "").strip()
    sheet_id = os.environ.get("SHEET_ID", "").strip()
    if not creds_json or not sheet_id:
        print("[INFO] GOOGLE_CREDENTIALS o SHEET_ID non impostati: salvo solo in locale (data/offerte_lavoro.json / .csv).")
        return

    import gspread
    from google.oauth2.service_account import Credentials

    info = json.loads(creds_json)
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_info(info, scopes=scopes)
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(sheet_id)
    try:
        ws = sh.worksheet("Offerte_Lavoro")
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title="Offerte_Lavoro", rows=2000, cols=20)

    clean_df = df.fillna("")
    rows = [clean_df.columns.tolist()] + clean_df.values.tolist()
    ws.clear()
    ws.update(values=rows, range_name="A1")
    print(f"[OK] Google Sheet aggiornato con {len(clean_df)} offerte.")


def main():
    today = datetime.now().strftime("%Y-%m-%d")
    os.makedirs("data", exist_ok=True)

    csv_path = "data/offerte_lavoro.csv"
    existing_df = pd.read_csv(csv_path) if os.path.exists(csv_path) else pd.DataFrame()

    with open("aziende_target.csv", encoding="utf-8") as f:
        companies = [r for r in csv.DictReader(f) if r.get("attiva", "").upper() == "SI"]

    print(f"[INFO] Avvio scraping su {len(companies)} aziende...")
    new_offers = []
    with ThreadPoolExecutor(max_workers=12) as executor:
        futures = [executor.submit(scrape_company, c, today) for c in companies]
        for fut in as_completed(futures):
            new_offers.extend(fut.result())

    new_df = pd.DataFrame(new_offers)
    if not existing_df.empty and not new_df.empty:
        active_ids = set(new_df["id_offerta"].tolist())
        existing_df["attiva"] = existing_df["id_offerta"].apply(lambda x: "SI" if x in active_ids else "NO")
        existing_df.loc[existing_df["id_offerta"].isin(active_ids), "ultimo_controllo"] = today
        combined = pd.concat([existing_df, new_df], ignore_index=True)
        combined = combined.drop_duplicates(subset=["id_offerta"], keep="first")
    elif not new_df.empty:
        combined = new_df
    else:
        combined = existing_df

    if not combined.empty:
        combined.to_csv(csv_path, index=False, encoding="utf-8")
        combined.to_json("data/offerte_lavoro.json", orient="records", force_ascii=False, indent=2)
        sync_google_sheet(combined)
        print(f"[DONE] Totale offerte nel database: {len(combined)} (attive: {(combined['attiva'] == 'SI').sum()})")
    else:
        print("[DONE] Nessuna offerta estratta in questo giro.")


if __name__ == "__main__":
    main()
