"""Scraper do LinkedIn com gravação dos anúncios no PostgreSQL."""

import random
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

import requests
from bs4 import BeautifulSoup

PIPELINE_ROOT = Path(__file__).resolve().parents[1]
if str(PIPELINE_ROOT) not in sys.path:
    sys.path.insert(0, str(PIPELINE_ROOT))

from database import ensure_schema, get_connection, save_jobs
from execution_logger import _write_scraper_status

# QUERY é o termo usado no site (role, não tecnologia).
# A tecnologia é extraída depois pelo scraper de keywords a partir da descrição.
QUERY = '"Software Engineer" OR "Backend Engineer" OR "Frontend Engineer" OR "Full Stack Engineer"'
TECHNOLOGY_NAME = None
LOCATION = "Portugal" 
MAX_START = 150 # se aumentarmos muito até onde vai, ele econtra vagas do dia mas que já não se relacionam com a query
PAGE_SIZE = 10
SOURCE = "linkedin"

USER_AGENTS = [
    # Chrome em Windows 10/11.
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/143.0.0.0 Safari/537.36",

    # Chrome em macOS.
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/143.0.0.0 Safari/537.36",

    # Firefox em Windows.
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:146.0) "
    "Gecko/20100101 Firefox/146.0",
]

def main():
    # Liga à base de dados e garante que o esquema existe.
    with get_connection() as conn:
        ensure_schema(conn)

        total_pages = 0
        total_cards_found = 0
        total_jobs_ready = 0
        total_jobs_skipped = 0
        total_jobs_saved = 0

        # O LinkedIn devolve resultados por blocos de 25.
        # start=0   -> primeiros 25 resultados
        # start=25  -> resultados 26-50
        # start=50  -> resultados 51-75
        seen = set()

        # Começa sempre do início
        start_value = 0

        with requests.Session() as session:
            # UA e idioma escolhidos uma única vez por execução: a sessão
            # inteira usa o mesmo fingerprint (mudar a meio com os mesmos
            # cookies é sinal de bot e provoca 429 à segunda página).
            user_agent = random.choice(USER_AGENTS)
            headers = {
                "User-Agent": user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                # Tem de ser fixo em pt-PT: o LinkedIn devolve a Location do anúncio no idioma da pagina (ex.: "Lisboa, Lisboa, Portugal" vs "Lisboa, Lisbon, Portugal")
                # Como a deduplicação compara a Location exacta, variar o idioma entre execuções faz a mesma vaga ser inserida como nova.
                "Accept-Language": "pt-PT,pt;q=0.9,en;q=0.8",
                "Referer": "https://www.linkedin.com/jobs/",
                "sec-fetch-site": "same-origin",
                "sec-fetch-mode": "cors",
                "sec-fetch-dest": "empty",
            }
            # Os headers sec-ch-ua só existem em Chrome; o Firefox não os envia.
            if "Chrome/" in user_agent:
                headers.update(
                    {
                        "sec-ch-ua": '"Google Chrome";v="143", "Chromium";v="143", "Not A(Brand";v="24"',
                        "sec-ch-ua-mobile": "?0",
                        "sec-ch-ua-platform": '"macOS"' if "Macintosh" in user_agent else '"Windows"',
                    }
                )
            session.headers.update(headers)

            # Aquecimento: visitar a pesquisa normal antes de chamar a API guest,
            # para a sessão receber os cookies do LinkedIn (bcookie, li_gc, ...).
            # Sem isto vamos direitos à API sem cookie nenhum, o que denuncia o bot.
            warmup_url = (
                "https://pt.linkedin.com/jobs/search?"
                f"{urlencode({'keywords': QUERY, 'location': LOCATION})}"
            )
            warmup = session.get(warmup_url, timeout=20)
            print(
                f"Aquecimento -> status={warmup.status_code} | "
                f"cookies={len(session.cookies)}"
            )
            # O nosso range cresce a partir do ponto onde ficamos na ultima execução. ou seja se ficamos no start=20 o range maximo fica 1000+20
            for start in range(start_value, MAX_START + start_value, PAGE_SIZE):
                total_pages += 1
                params = urlencode({"keywords": QUERY, "location": LOCATION, "start": start, "f_TPR" : "r86400"})  # ordenar por data (mais recente primeiro)
                url = (
                    "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
                    f"?{params}"
                )
                print(f"A abrir LinkedIn com start={start} url: {url}")

                # Pausa crescente com a página: reduz pedidos/minuto à medida
                # que a paginação avança, para atrasar o rate limiting.
                time.sleep(random.uniform(5, 8) + start * 0.15)
                                
                # Faz o pedido à página de resultados.
                response = session.get(url, timeout=20)
                print(
                    f"HTTP -> status={response.status_code} | "
                    f"len_html={len(response.text)} | start={start}"
                )

                if response.status_code == 429 or response.status_code == 500:
                    # Lança uma excepção para respostas HTTP de erro.
                    response.raise_for_status() # faz com que a execução termine com success=False, registando corretamente as logs para este tipo de erro


                soup = BeautifulSoup(response.text, "html.parser")
                job_cards = soup.select("li.base-search-card, li > div.base-card")
                print(f"Cartões encontrados nesta página: {len(job_cards)}")
                total_cards_found += len(job_cards)

                # Conta quantos anúncios novos foram encontrados nesta página.
                new_found = 0
                page_jobs = []
                skipped_jobs = 0

                # Selecciona possíveis cartões de anúncio.
                for card in job_cards:
                    title = card.select_one(".base-search-card__title")
                    company = card.select_one(".base-search-card__subtitle")
                    location = card.select_one("[class*='_location']")
                    timetag = card.select_one("[class*='job-search-card__listdate']")
                    link = card.select_one("a.base-card__full-link")

                    # Confirma que existem elementos essenciais antes de continuar.
                    if not title or not company or not link or not timetag:
                        skipped_jobs += 1
                        continue

                    url_job = link.get("href")
                    if not url_job or url_job in seen:
                        skipped_jobs += 1
                        continue

                    seen.add(url_job)
                    new_found += 1

                    job_data = {
                        "title": title.get_text(strip=True),
                        "company": company.get_text(strip=True),
                        "location": location.get_text(strip=True) if location else "",
                        "date_posted": timetag["datetime"],
                        "url": url_job,
                    }
                    page_jobs.append(job_data)

                    # Mostra os dados principais do anúncio no terminal.
                    print(
                        new_found,
                        "|",
                        job_data["title"],
                        "|",
                        job_data["company"],
                        "|",
                        job_data["location"],
                        "|",
                        job_data["date_posted"],
                        "|",
                    )

                total_jobs_ready += len(page_jobs)
                total_jobs_skipped += skipped_jobs

                if skipped_jobs:
                    print(f"Anúncios ignorados por falta de dados ou duplicados: {skipped_jobs}")

                # Guarda os anúncios recolhidos na base de dados.
                if page_jobs:
                    # As stats vêm da camada de BD, porque é lá que a decisão
                    # real acontece: inserir, ignorar existentes ou rejeitar inválidos.
                    stats = save_jobs(
                        conn,
                        page_jobs,
                        SOURCE,
                        QUERY,
                    )
                    total_jobs_saved += stats["inserted"]
                    print(
                        "BD -> "
                        f"processados: {stats['processed']}, "
                        f"novos: {stats['inserted']}, "
                        f"existentes: {stats['skipped_existing']}, "
                        f"inválidos: {stats['skipped_invalid']}"
                    )
                
                # Se não apareceram anúncios novos, pára a paginação.
                if new_found == 0:
                    break

        print("\nResumo total do run:")
        print(f"Páginas processadas: {total_pages}")
        print(f"Cartões encontrados no total: {total_cards_found}")
        print(f"Anúncios válidos preparados: {total_jobs_ready}")
        print(f"Anúncios ignorados: {total_jobs_skipped}")
        print(f"Anúncios inseridos na base de dados: {total_jobs_saved}")


if __name__ == "__main__":
    success = False
    try:
        main()
        success = True
    except Exception as e:
        print(f"[LinkedIn] Erro fatal: {e}")
        success = False
    finally:
        _write_scraper_status("l", success)
