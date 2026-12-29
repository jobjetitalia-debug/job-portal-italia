# Job Portal Starter (Python + GitHub Actions + Google Sheets + Blogger)

Pacchetto base per raccogliere offerte di lavoro direttamente dai siti ufficiali delle aziende in `aziende_target.csv`, classificarle, salvarle in `data/offerte_lavoro.json` / `.csv` e sincronizzarle con un Google Sheet.

## Avvio rapido
1. Crea un repository pubblico o privato su GitHub e carica tutti i file di questa cartella (inclusa `.github/workflows/scrape.yml`).
2. Vai su **Actions** -> **Aggiorna Offerte di Lavoro** -> **Run workflow** per lanciare la prima raccolta.
3. (Opzionale per collegare Google Sheets) In **Settings -> Secrets and variables -> Actions** aggiungi:
   - `SHEET_ID`: l'ID del tuo Google Sheet (la parte nell'URL tra `/d/` e `/edit`).
   - `GOOGLE_CREDENTIALS`: il contenuto JSON della chiave di un Service Account Google Cloud condiviso come Editor sul Google Sheet.
