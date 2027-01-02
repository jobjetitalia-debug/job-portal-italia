import unittest
from datetime import date
from unittest.mock import Mock, patch

import scraper


class TestNormalizzazione(unittest.TestCase):
    def test_paesi_europei_e_alias(self):
        self.assertTrue(scraper.paese_europeo("Germany"))
        self.assertTrue(scraper.paese_europeo("Luxembourg"))
        self.assertFalse(scraper.paese_europeo("United States"))
        self.assertEqual(scraper.normalizza_paese_output("Germany"), "Germania")
        self.assertEqual(scraper.normalizza_paese_output("Luxembourg"), "Lussemburgo")
        self.assertEqual(scraper.normalizza_paese_output("The Netherlands"), "Paesi Bassi")
        self.assertEqual(scraper.normalizza_paese_output("England"), "Regno Unito")
        self.assertEqual(scraper.normalizza_paese_output("Vatican City"), "Città del Vaticano")
        self.assertTrue(scraper.paese_europeo("Città del Vaticano"))

    def test_citta(self):
        self.assertEqual(scraper.normalizza_citta("Milan"), "Milano")
        self.assertEqual(scraper.normalizza_citta("Berlin"), "Berlino")
        self.assertEqual(scraper.normalizza_citta("Roma"), "Roma")

    def test_modalita(self):
        self.assertEqual(scraper.normalizza_modalita("Remote"), "Da remoto")
        self.assertEqual(scraper.normalizza_modalita("Hybrid"), "Ibrido")
        self.assertEqual(scraper.normalizza_modalita("On-site"), "In sede")

    def test_classificazioni(self):
        self.assertEqual(scraper.normalizza_industry("Finance & Banking"), "Finanza e servizi bancari")
        self.assertEqual(scraper.normalizza_dipartimento("Engineering / IT"), "Ingegneria e IT")
        self.assertEqual(scraper.normalizza_seniority("Mid-level"), "Mid")
        self.assertEqual(scraper.normalizza_contratto("Permanent"), "Tempo indeterminato")
        self.assertEqual(scraper.normalizza_contratto("Full-time"), "Non specificato")
        self.assertEqual(scraper.normalizza_orario("Part-time"), "Part-time")
        self.assertEqual(scraper.normalizza_orario("Full-time"), "Tempo pieno")

    def test_data_iso(self):
        self.assertEqual(scraper.normalizza_data("2026-12-30T09:30:00+00:00"), "2026-12-30")
        self.assertEqual(scraper.normalizza_data("30/12/2026"), "2026-12-30")
        self.assertEqual(scraper.normalizza_data("non disponibile"), "")

    def test_date_relative_workday(self):
        oggi = date(2027, 1, 1)
        self.assertEqual(scraper.normalizza_data("Posted 2 days ago", oggi), "2026-12-30")
        self.assertEqual(scraper.normalizza_data("Posted 2 weeks ago", oggi), "2026-12-18")
        self.assertEqual(scraper.normalizza_data("Posted 30+ days ago", oggi), "2026-12-02")
        self.assertEqual(scraper.normalizza_data("Yesterday", oggi), "2026-12-31")

    def test_url_annuncio_vs_pagina_contenitore(self):
        self.assertFalse(scraper.is_job_detail_url("https://www.airbus.com/en/careers"))
        self.assertTrue(scraper.is_job_detail_url("https://careers.example.com/careers/senior-software-engineer"))
        self.assertFalse(scraper.is_job_detail_url("https://ag.wd3.myworkdayjobs.com/Airbus"))
        self.assertFalse(scraper.is_job_detail_url("https://jobs.zalando.com/en/our-culture/perks-and-benefits"))
        self.assertFalse(scraper.is_job_detail_url("https://careers.example.com/careers/benefits"))
        self.assertFalse(scraper.is_job_detail_url("https://careers.example.com/careers/interview-process"))
        self.assertFalse(scraper.is_job_detail_url("https://jobs.enel.com/en_US/careers/Home"))
        self.assertFalse(scraper.is_job_detail_url("https://www.enel.com/careers/teams"))
        self.assertFalse(scraper.is_job_detail_url("https://jobs.enel.com/it_IT/careers/JobOpeningsLegal"))
        self.assertFalse(scraper.is_job_detail_url("https://jobs.enel.com/it_IT/careers/JobOpeningsItaly"))
        self.assertTrue(scraper.is_job_detail_url("https://jobs.enel.com/it_IT/careers/JobDetail/24742?team=Commercial"))
        self.assertTrue(scraper.is_job_detail_url("https://ag.wd3.myworkdayjobs.com/en-US/Airbus/job/Munich/Engineer"))
        self.assertTrue(scraper.is_job_detail_url("https://jobs.zalando.com/en/jobs/2726682-role"))
        self.assertTrue(scraper.is_job_detail_url("https://bendingspoons.hire.trakstar.com/jobs/fk06jac"))
        self.assertTrue(scraper.is_job_detail_url("https://jobs.ashbyhq.com/satispay/45744663-4768-48d1-81c9-218eb54a2027"))
        self.assertTrue(scraper.is_job_detail_url("https://kikomilano.recruitee.com/o/beauty-advisor-150"))

    def test_rilevamento_board_workday(self):
        self.assertTrue(scraper.is_workday_url("https://ag.wd3.myworkdayjobs.com/Airbus"))
        self.assertFalse(scraper.is_workday_url("https://www.airbus.com/en/careers"))

    def test_link_annunci_successfactors_chiesi(self):
        html = """
        <html><body>
          <a href="/job/Parma-Engineer/1378927057/">Engineer</a>
          <a href="/search/">Search jobs</a>
        </body></html>
        """
        urls = scraper.scopri_link_offerte("https://careers.chiesi.com/search/", html)
        self.assertEqual(urls, ["https://careers.chiesi.com/job/Parma-Engineer/1378927057"])

    def test_oracle_candidate_experience_api_e_metadata(self):
        lista = Mock()
        lista.json.return_value = {
            "items": [{
                "TotalJobsCount": 1,
                "requisitionList": [{
                    "Id": "12345",
                    "Title": "Data Analyst",
                    "PrimaryLocation": "Milan",
                    "PrimaryLocationCountry": "Italy",
                    "PostedDate": "2027-01-01",
                    "ShortDescriptionStr": "Analyze business data and build reporting.",
                }],
            }]
        }
        lista.raise_for_status.return_value = None

        dettaglio = Mock()
        dettaglio.json.return_value = {
            "items": [{
                "Title": "Data Analyst",
                "ExternalPostedStartDate": "2027-01-01",
                "ExternalDescriptionStr": "<p>Analyze datasets and build reliable reports.</p>",
                "ExternalResponsibilitiesStr": "<p>Work with stakeholders and data teams.</p>",
                "ExternalQualificationsStr": "<p>Experience with SQL and Python.</p>",
            }]
        }
        dettaglio.raise_for_status.return_value = None

        board = "https://iaagmj.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/jobs"
        with patch.object(scraper.SESSION, "get", side_effect=[lista, dettaglio]) as get:
            urls = scraper.scopri_link_offerte_oracle(board)
            self.assertEqual(
                urls,
                ["https://iaagmj.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/12345"],
            )
            testo = scraper.recupera_dati_annuncio_oracle(urls[0])

        self.assertEqual(get.call_count, 2)
        self.assertIn("Data Analyst", testo)
        self.assertIn("Milan", testo)
        self.assertIn("Analyze datasets", testo)
        self.assertIn("SQL and Python", testo)
        self.assertEqual(scraper.data_pubblicazione_oracle(urls[0]), "2027-01-01")
        self.assertTrue(scraper.is_oracle_url(board))
        scraper.ORACLE_JOB_CACHE.clear()

    def test_smartrecruiters_api_discovery(self):
        response = Mock()
        response.json.return_value = {
            "totalFound": 2,
            "content": [
                {"id": "743999000001", "name": "Data Analyst"},
                {"id": "743999000002", "name": "HR Specialist"},
            ],
        }
        response.raise_for_status.return_value = None
        board = "https://careers.smartrecruiters.com/MaxMaraFashionGroup/"
        with patch.object(scraper.SESSION, "get", return_value=response) as get:
            urls = scraper.scopri_link_offerte_smartrecruiters(board)

        self.assertEqual(len(urls), 2)
        self.assertEqual(
            urls[0],
            "https://jobs.smartrecruiters.com/MaxMaraFashionGroup/743999000001",
        )
        self.assertEqual(get.call_count, 1)
        self.assertTrue(scraper.is_job_detail_url(urls[0]))
        scraper.SMARTRECRUITERS_JOB_CACHE.clear()

    def test_phenom_widget_discovery_and_metadata(self):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "refineSearch": {
                "data": {
                    "totalHits": 1,
                    "jobs": [{
                        "jobSeqNo": "PWCAIT123",
                        "jobId": "123WD",
                        "title": "Analista dati",
                        "city": "Milano",
                        "country": "Italia",
                        "employmentType": "Full time",
                        "descriptionTeaser": "Descrizione dettagliata dell'annuncio " * 12,
                        "jobUrl": "/it/it/job/123WD/analista-dati",
                    }],
                },
            },
        }
        html = """
        <script>
        var phApp = phApp || {
          "widgetApiEndpoint":"https://jobs-it.pwc.com/widgets",
          "country":"it","locale":"it_it","refNum":"PWAPIUIT","siteType":"external"
        };
        </script>
        <script src="https://cdn.phenompeople.com/CareerConnectResources/PWAPIUIT/it_it/desktop/assets/scripts/custom.js"></script>
        """
        board = "https://jobs-it.pwc.com/it/it/search-results"
        with patch.object(scraper.SESSION, "post", return_value=response) as post:
            urls = scraper.scopri_link_offerte_phenom(board, html)

        self.assertEqual(
            urls,
            ["https://jobs-it.pwc.com/it/it/job/123WD/analista-dati"],
        )
        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args.kwargs["json"]["refNum"], "PWAPIUIT")
        testo = scraper.recupera_dati_annuncio_phenom(urls[0])
        self.assertIn("Analista dati", testo)
        self.assertIn("Milano", testo)
        scraper.PHENOM_JOB_CACHE.clear()

    def test_phenom_skips_non_european_and_paginates(self):
        prima = Mock()
        prima.raise_for_status.return_value = None
        prima.json.return_value = {
            "refineSearch": {
                "data": {
                    "totalHits": 2,
                    "jobs": [{
                        "jobSeqNo": "NTT-RIYADH-1",
                        "title": "Project Manager",
                        "city": "Riyadh",
                        "country": "Saudi Arabia",
                        "jobUrl": "/jobs/NTT-RIYADH-1-project-manager",
                    }],
                },
            },
        }
        seconda = Mock()
        seconda.raise_for_status.return_value = None
        seconda.json.return_value = {
            "refineSearch": {
                "data": {
                    "totalHits": 2,
                    "jobs": [{
                        "jobSeqNo": "NTT-MILAN-1",
                        "title": "Data Consultant",
                        "city": "Milano",
                        "country": "Italy",
                        "jobUrl": "/jobs/NTT-MILAN-1-data-consultant",
                    }],
                },
            },
        }
        html = """
        <script>var phApp = {"country":"it","locale":"it_it","refNum":"NTT1GLOBAL","siteType":"external"};</script>
        <script src="https://cdn.phenompeople.com/CareerConnectResources/pp/NTT1GLOBAL/it_it/desktop/assets/scripts/custom.js"></script>
        """
        board = "https://it.nttdata.com/career/posizioni-aperte"
        with patch.object(scraper.SESSION, "post", side_effect=[prima, seconda]) as post:
            urls = scraper.scopri_link_offerte_phenom(board, html)

        self.assertEqual(
            urls,
            ["https://it.nttdata.com/jobs/NTT-MILAN-1-data-consultant"],
        )
        self.assertEqual(post.call_count, 2)
        self.assertTrue(scraper.phenom_localita_fuori_europa({
            "country": "Saudi Arabia", "city": "Riyadh"
        }))
        self.assertFalse(scraper.phenom_localita_fuori_europa({
            "country": "Italy", "city": "Milano"
        }))
        scraper.PHENOM_JOB_CACHE.clear()

    def test_phenom_cisco_url_construction(self):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "refineSearch": {
                "data": {
                    "jobs": [{
                        "jobSeqNo": "CISCISGLOBAL2027912EXTERNALENGLOBAL",
                        "title": "Consulting Engineer",
                        "city": "Rome",
                        "country": "Italy",
                    }],
                },
            },
        }
        html = """
        <script>var phApp = {"country":"global","locale":"en_us","refNum":"CISCISGLOBAL","siteType":"external"};</script>
        """
        board = "https://careers.cisco.com/global/en/search-results?keywords="
        with patch.object(scraper.SESSION, "post", return_value=response):
            urls = scraper.scopri_link_offerte_phenom(board, html)

        self.assertEqual(
            urls,
            ["https://careers.cisco.com/global/en/job/CISCISGLOBAL2027912EXTERNALENGLOBAL"],
        )
        scraper.PHENOM_JOB_CACHE.clear()

    def test_phenom_ntt_url_construction(self):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "refineSearch": {
                "data": {
                    "jobs": [{
                        "jobSeqNo": "a1jsg000009gilpmaa",
                        "title": "Data AI Consultant",
                        "city": "Milano",
                    }],
                },
            },
        }
        html = """
        <script>var phApp = {"country":"it","locale":"it_it","refNum":"NTT1GLOBAL","siteType":"external"};</script>
        <script src="https://cdn.phenompeople.com/CareerConnectResources/pp/NTT1GLOBAL/it_it/desktop/assets/scripts/custom.js"></script>
        """
        board = "https://it.nttdata.com/career/posizioni-aperte"
        with patch.object(scraper.SESSION, "post", return_value=response):
            urls = scraper.scopri_link_offerte_phenom(board, html)

        self.assertEqual(
            urls,
            ["https://it.nttdata.com/jobs/a1jsg000009gilpmaa-data-ai-consultant"],
        )
        scraper.PHENOM_JOB_CACHE.clear()

    def test_generic_job_offers_page_uses_sitemap_fallback(self):
        response = Mock()
        response.status_code = 200
        response.text = """<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><loc>https://www.lvmh.com/en/join-us/our-job-offers/123456</loc></url>
          <url><loc>https://www.lvmh.com/en/join-us/our-job-offers</loc></url>
        </urlset>"""
        board = "https://www.lvmh.com/en/join-us/our-job-offers"
        with patch.object(scraper.SESSION, "get", return_value=response):
            urls = scraper.scopri_link_offerte(board, "<html><body></body></html>")

        self.assertEqual(
            urls,
            ["https://www.lvmh.com/en/join-us/our-job-offers/123456"],
        )

    def test_sitemap_fallback_successfactors(self):
        response = Mock()
        response.status_code = 200
        response.text = """<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><loc>https://careers.carlsberg.com/job/Copenhagen-Director/1467869433/</loc></url>
          <url><loc>https://careers.carlsberg.com/viewalljobs/?locale=it_IT</loc></url>
          <url><loc>https://other.example.com/job/Engineer/123/</loc></url>
        </urlset>"""
        board = "https://careers.carlsberg.com/search/?q=&locationsearch=&startrow=0"
        with patch.object(scraper.SESSION, "get", return_value=response) as get:
            urls = scraper.scopri_link_offerte_sitemap(board)

        self.assertEqual(
            urls,
            ["https://careers.carlsberg.com/job/Copenhagen-Director/1467869433"],
        )
        self.assertEqual(get.call_count, 1)

    def test_greenhouse_datadog_api_e_metadata(self):
        risposta = Mock()
        risposta.json.return_value = {
            "jobs": [{
                "id": 12345,
                "title": "Senior Software Engineer",
                "location": {"name": "Paris, France"},
                "departments": [{"name": "Engineering"}],
                "offices": [{"name": "Paris"}],
                "updated_at": "2027-01-01T10:00:00Z",
                "content": "<p>Build reliable software systems and collaborate with teams.</p>",
            }]
        }
        risposta.raise_for_status.return_value = None
        with patch.object(scraper.SESSION, "get", return_value=risposta) as get:
            urls = scraper.scopri_link_offerte_greenhouse("https://careers.datadoghq.com/")
        self.assertEqual(len(urls), 1)
        self.assertEqual(urls[0], "https://careers.datadoghq.com/detail/12345/?gh_jid=12345")
        self.assertIn("boards-api.greenhouse.io", get.call_args.args[0])
        testo = scraper.recupera_dati_annuncio_greenhouse(urls[0])
        self.assertIn("Senior Software Engineer", testo)
        self.assertIn("Paris, France", testo)
        self.assertIn("Build reliable software systems", testo)
        scraper.GREENHOUSE_JOB_CACHE.clear()

    def test_retry_workday_su_http_429(self):
        limitato = Mock(status_code=429, headers={"Retry-After": "1"})
        riuscito = Mock(status_code=200, headers={})
        riuscito.raise_for_status.return_value = None
        with patch.object(scraper.SESSION, "post", side_effect=[limitato, riuscito]) as post:
            with patch.object(scraper.time, "sleep") as sleep:
                response = scraper.richiesta_workday_json("https://example.test/jobs", {"offset": 0})
        self.assertIs(response, riuscito)
        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(1.0)

    def test_pre_filtro_workday_sede_extraeuropea(self):
        url = "https://ag.wd3.myworkdayjobs.com/job/Riyadh/Engineer_JR123"
        scraper.WORKDAY_JOB_CACHE[url] = {"locationsText": "Riyadh, Saudi Arabia"}
        try:
            self.assertTrue(scraper.workday_localita_fuori_europa(url))
        finally:
            scraper.WORKDAY_JOB_CACHE.pop(url, None)

    def test_pre_filtro_workday_non_esclude_sede_europea(self):
        url = "https://ag.wd3.myworkdayjobs.com/job/Munich/Engineer_JR123"
        scraper.WORKDAY_JOB_CACHE[url] = {"locationsText": "Munich, Germany"}
        try:
            self.assertFalse(scraper.workday_localita_fuori_europa(url))
        finally:
            scraper.WORKDAY_JOB_CACHE.pop(url, None)

    def test_data_pubblicazione_workday(self):
        url = "https://ag.wd3.myworkdayjobs.com/job/Munich/Engineer_JR123"
        scraper.WORKDAY_JOB_CACHE[url] = {"postedOn": "Posted 2 days ago"}
        try:
            self.assertEqual(
                scraper.data_pubblicazione_workday(url),
                scraper.normalizza_data("Posted 2 days ago"),
            )
        finally:
            scraper.WORKDAY_JOB_CACHE.pop(url, None)

    def test_parser_xml_sitemap_deel_con_namespace(self):
        xml = b'''<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><loc>https://jobs.deel.com/klarna/job-details/12345</loc></url>
        </urlset>'''
        self.assertEqual(
            scraper.estrai_loc_sitemap(xml),
            ["https://jobs.deel.com/klarna/job-details/12345"],
        )

    def test_metadata_workday_riutilizzati_senza_chiamata_http(self):
        url = "https://ag.wd3.myworkdayjobs.com/en-US/Airbus/job/Munich/Engineer"
        scraper.WORKDAY_JOB_CACHE[url] = {
            "title": "Optical Instruments Performance Engineer",
            "locationsText": "Munich, Germany",
            "postedOn": "Posted 2 days ago",
            "bulletFields": ["Full time", "Engineering"],
        }
        try:
            testo = scraper.recupera_dati_annuncio_workday(url)
            self.assertIn("Optical Instruments Performance Engineer", testo)
            self.assertIn("Munich, Germany", testo)
            self.assertIn("Full time", testo)
        finally:
            scraper.WORKDAY_JOB_CACHE.pop(url, None)


class TestCacheClassificazioni(unittest.TestCase):
    def test_cache_scartate_salvata_e_riutilizzata(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as cartella:
            percorso = Path(cartella) / "classificazioni_scartate.json"
            with patch.object(scraper, "SCARTI_CACHE_FILE", percorso):
                dati = {
                    "https://example.com/jobs/123": "a" * 64,
                }
                scraper.salva_cache_scartate(dati)
                self.assertEqual(scraper.leggi_cache_scartate(), dati)

    def test_cache_scartate_non_valida_viene_ignorata(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as cartella:
            percorso = Path(cartella) / "classificazioni_scartate.json"
            percorso.write_text("{json non valido", encoding="utf-8")
            with patch.object(scraper, "SCARTI_CACHE_FILE", percorso):
                self.assertEqual(scraper.leggi_cache_scartate(), {})


    def test_cache_valide_salvata_e_riutilizzata(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as cartella:
            percorso = Path(cartella) / "classificazioni_valide.json"
            dati = {
                "https://example.com/jobs/123": {
                    "hash_contenuto": "b" * 64,
                    "titolo_offerta": "Software Engineer",
                    "azienda": "Example",
                }
            }
            with patch.object(scraper, "CACHE_VALIDE_FILE", percorso):
                scraper.salva_cache_classificazioni_valide(dati)
                self.assertEqual(scraper.leggi_cache_classificazioni_valide(), dati)

    def test_cache_valide_non_valida_viene_ignorata(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as cartella:
            percorso = Path(cartella) / "classificazioni_valide.json"
            percorso.write_text("{json non valido", encoding="utf-8")
            with patch.object(scraper, "CACHE_VALIDE_FILE", percorso):
                self.assertEqual(scraper.leggi_cache_classificazioni_valide(), {})


    def test_database_storico_conserva_non_osservate_e_aggiorna_per_url(self):
        import tempfile
        from pathlib import Path

        campi = {
            "id_offerta": "JJ-1",
            "data_pubblicazione": "2027-01-01",
            "ultimo_controllo": "2027-01-01T10:00:00+00:00",
            "attiva": "SI",
            "azienda": "Example",
            "titolo_offerta": "Engineer",
            "url_annuncio": "https://example.com/jobs/1",
            "fonte_careers": "https://example.com/careers",
            "stato_paese": "Italia",
            "citta": "Milano",
            "modalita_lavoro": "Ibrido",
            "industry": "Tech",
            "dipartimento": "Ingegneria e IT",
            "livello_seniority": "Mid",
            "tipo_contratto": "Tempo indeterminato",
            "orario_lavoro": "Tempo pieno",
            "ral_min_eur": "",
            "ral_max_eur": "",
            "ral_fascia": "",
            "hash_contenuto": "a" * 64,
        }
        with tempfile.TemporaryDirectory() as cartella:
            percorso = Path(cartella) / "database_offerte.csv"
            with patch.object(scraper, "DATABASE_FILE", percorso):
                self.assertEqual(scraper.aggiorna_database_storico([campi]), 1)
                nuova = dict(campi, titolo_offerta="Senior Engineer", hash_contenuto="b" * 64)
                self.assertEqual(scraper.aggiorna_database_storico([nuova]), 1)
                archivio = scraper.leggi_database_storico()
                self.assertEqual(len(archivio), 1)
                riga = archivio[scraper.pulisci_url(campi["url_annuncio"])]
                self.assertEqual(riga["titolo_offerta"], "Senior Engineer")
                self.assertEqual(riga["presente_ultima_scansione"], "SI")
                self.assertEqual(scraper.aggiorna_database_storico([]), 1)
                riga = scraper.leggi_database_storico()[scraper.pulisci_url(campi["url_annuncio"])]
                self.assertEqual(riga["presente_ultima_scansione"], "NO")
                self.assertEqual(riga["attiva"], "SI")


class TestRetribuzione(unittest.TestCase):
    def test_importi_europei(self):
        self.assertEqual(scraper.converti_importo("25.000"), 25000)
        self.assertEqual(scraper.converti_importo("25,000"), 25000)
        self.assertEqual(scraper.converti_importo("42.500,50"), 42500)

    def test_range_ral_con_valuta(self):
        self.assertEqual(scraper.estrai_ral_regex("RAL: 25.000 € – 37.000 €"), (25000, 37000))

    def test_ral_singola_e_mensile(self):
        self.assertEqual(scraper.estrai_ral_regex("RAL annuale: 42.000 €"), (42000, None))
        self.assertEqual(scraper.estrai_ral_regex("3.000 € al mese per 13 mensilità"), (39000, None))

    def test_fascia_intervallo_su_punto_medio(self):
        self.assertEqual(scraper.calcola_fascia_ral(25000, 37000), "25.000 - 35.000 €")
        self.assertEqual(scraper.calcola_fascia_ral(54100, None), "45.000 - 60.000 €")

    def test_validazione_importo(self):
        self.assertEqual(scraper.valida_importo_ral(42000), 42000)
        self.assertIsNone(scraper.valida_importo_ral(800))
        self.assertIsNone(scraper.valida_importo_ral("non noto"))

    def test_hash_contenuto_stabile_e_deterministico(self):
        primo = scraper.hash_contenuto_offerta("Satispay", "Finance & Banking", "Italia", "Titolo\nDescrizione")
        stesso = scraper.hash_contenuto_offerta("Satispay", "Finance & Banking", "Italia", "Titolo Descrizione")
        diverso = scraper.hash_contenuto_offerta("Satispay", "Finance & Banking", "Italia", "Titolo diverso")
        self.assertEqual(primo, stesso)
        self.assertNotEqual(primo, diverso)
        self.assertEqual(len(primo), 64)


if __name__ == "__main__":
    unittest.main(verbosity=2)
