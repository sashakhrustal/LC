import os
import re
import csv
import json
import time
import random
import logging
import hashlib
from urllib.parse import urljoin, quote

import requests
from bs4 import BeautifulSoup

# ---------------------------------------------------------------------
# НАСТРОЙКИ
# ---------------------------------------------------------------------
TARGET_COUNT   = 65                      # сколько дел нужно собрать
OUTPUT_MD      = "cases_table.md"        # итоговая Markdown-таблица
OUTPUT_CSV     = "cases_table.csv"       # итоговая CSV-таблица
CACHE_FILE     = "cache_urls.json"       # кэш уже обработанных ссылок
LOG_FILE       = "collector.log"         # лог работы скрипта
BASE_URL       = "https://sudact.ru"

# Ключевые запросы для поиска (можно расширять)
QUERIES = [
    "лингвистическая экспертиза возбуждение ненависти",
    "психолого-лингвистическая экспертиза ст 282 УК РФ",
    "лингвистическое исследование ст 20.3.1 КоАП",
    "судебная лингвистическая экспертиза экстремизм",
    "комплексная психолого-лингвистическая экспертиза",
    "лингвистическая экспертиза унижение достоинства",
    "лингвистическое исследование комментарии соцсеть",
]

# Заголовки таблицы
HEADERS = ['№', 'Дата', 'Статья', 'Наказание', 'Вердикт (суть)',
           'Объект', 'Основа (цитаты)', 'Тип экспертизы',
           'Инструменты / Методы', 'Связь с цифровой средой', 'URL']

# Словари ключевых слов
OBJECT_KEYWORDS = ['комментари', 'публикаци', 'видео', 'аудио',
                   'книг', 'монографи', 'стать', 'пост', 'сообщени',
                   'изображени', 'ролик']

METHOD_KEYWORDS = ['семантический', 'контекстуальный', 'стилистический',
                   'речевых актов', 'инвективн', 'психологический',
                   'лингвистический анализ', 'смыслового содержания',
                   'мотивационно-целевой']

DIGITAL_KEYWORDS = ['ВКонтакте', 'ВК', 'Telegram', 'Телеграм',
                    'Instagram', 'Инстаграм', 'WhatsApp', 'Ватсап',
                    'Интернет', 'соцсет', 'мессенджер', 'сайт',
                    'страниц', 'YouTube', 'Ютуб', 'Одноклассники']

# ---------------------------------------------------------------------
# ЛОГИРОВАНИЕ
# ---------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[
        logging.FileHandler(LOG_FILE, encoding='utf-8'),
        logging.StreamHandler()
    ]
)
log = logging.getLogger(__name__)

# ---------------------------------------------------------------------
# HTTP-СЕССИЯ
# ---------------------------------------------------------------------
SESSION = requests.Session()
SESSION.headers.update({
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                   'AppleWebKit/537.36 (KHTML, like Gecko) '
                   'Chrome/124.0.0.0 Safari/537.36'),
    'Accept-Language': 'ru-RU,ru;q=0.9,en;q=0.8',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
})


def safe_get(url, retries=3, timeout=20):
    """GET с повторами и паузами (защита от временных сбоев)."""
    for attempt in range(1, retries + 1):
        try:
            r = SESSION.get(url, timeout=timeout)
            if r.status_code == 200:
                return r
            log.warning(f"HTTP {r.status_code} на {url} (попытка {attempt})")
        except requests.RequestException as e:
            log.warning(f"Ошибка запроса {url}: {e} (попытка {attempt})")
        time.sleep(random.uniform(2, 5))
    return None


# ---------------------------------------------------------------------
# КЭШ ССЫЛОК (чтобы не парсить одно и то же дважды)
# ---------------------------------------------------------------------
def load_cache():
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE, 'r', encoding='utf-8') as f:
            return set(json.load(f))
    return set()


def save_cache(cache):
    with open(CACHE_FILE, 'w', encoding='utf-8') as f:
        json.dump(sorted(cache), f, ensure_ascii=False, indent=2)


def url_hash(url):
    """Короткий хеш для дедупликации."""
    return hashlib.md5(url.encode('utf-8')).hexdigest()


# ---------------------------------------------------------------------
# ПОИСК ССЫЛОК НА ДЕЛА
# ---------------------------------------------------------------------
def get_case_links(query, max_pages=10):
    """
    Возвращает список URL решений по поисковому запросу.
    sudact.ru поддерживает параметр page — проходим по страницам выдачи.
    """
    links = []
    for page in range(1, max_pages + 1):
        # Формируем URL поисковой выдачи
        url = (f"{BASE_URL}/regular/doc/"
               f"?regular-txt={quote(query)}"
               f"&regular-case_doc=&regular-lawchunkinfo="
               f"&regular-date_from=&regular-date_to="
               f"&regular-workflow_stage=&regular-area="
               f"&regular-court=&regular-judge="
               f"&_={page}")
        log.info(f"Поиск: «{query}», страница {page}")
        r = safe_get(url)
        if not r:
            continue

        soup = BeautifulSoup(r.text, 'html.parser')
        # Ссылки на карточки решений
        page_links = soup.select('a[href*="/regular/doc/"]')
        if not page_links:
            log.info("  Больше ссылок нет — выходим из цикла страниц")
            break

        new_count = 0
        for a in page_links:
            href = a.get('href', '')
            if '/regular/doc/' in href and not href.endswith('/doc/'):
                full = urljoin(BASE_URL, href)
                if full not in links:
                    links.append(full)
                    new_count += 1
        log.info(f"  Найдено новых ссылок: {new_count}")

        if new_count == 0:
            break
        # Пауза между страницами, чтобы не злить сервер
        time.sleep(random.uniform(3, 7))

    return links


# ---------------------------------------------------------------------
# ЗАГРУЗКА ТЕКСТА РЕШЕНИЯ
# ---------------------------------------------------------------------
def fetch_case_text(url):
    """Возвращает чистый текст решения или пустую строку."""
    r = safe_get(url)
    if not r:
        return ''
    soup = BeautifulSoup(r.text, 'html.parser')

    # Основной блок с текстом решения на sudact.ru
    block = (soup.find('div', class_='doc')
             or soup.find('div', id='doc')
             or soup.find('article'))
    if not block:
        return ''

    # Убираем скрипты и стили
    for tag in block(['script', 'style', 'noscript']):
        tag.decompose()

    text = block.get_text(separator='\n')
    # Чистим пустые строки
    text = re.sub(r'\n{2,}', '\n', text)
    return text.strip()


# ---------------------------------------------------------------------
# ИЗВЛЕЧЕНИЕ ПОЛЕЙ ИЗ ТЕКСТА
# ---------------------------------------------------------------------
def extract_case_data(text, url):
    """Возвращает словарь со всеми полями таблицы."""
    data = {'url': url}
    low = text.lower()

    # ---------- Дата ----------
    m = re.search(r'от\s+(\d{1,2}\s+[а-яё]+\s+\d{4}\s*г?\.?)', text)
    if not m:
        m = re.search(r'(\d{2}\.\d{2}\.\d{4})', text)
    data['date'] = m.group(1).strip() if m else '—'

    # ---------- Статья ----------
    article_patterns = [
        r'(п\.\s*«[а-яё]»\s*ч\.\s*\d+\s*ст\.\s*\d+(?:\.\d+)?\s*УК\s*РФ)',
        r'(ч\.\s*\d+\s*ст\.\s*\d+(?:\.\d+)?\s*(?:УК|КоАП)\s*РФ)',
        r'(ст\.\s*\d+(?:\.\d+)?\s*(?:УК|КоАП|ГК)\s*РФ)',
    ]
    data['article'] = '—'
    for pat in article_patterns:
        m = re.search(pat, text)
        if m:
            data['article'] = m.group(1)
            break

    # ---------- Наказание ----------
    punishment = ''
    m = re.search(r'штраф[а-я]*\s*(?:в размере)?\s*(\d[\d\s]*)\s*(?:руб|₽)', text, re.IGNORECASE)
    if m:
        punishment = f"Штраф {m.group(1).strip()} руб."
    else:
        m = re.search(r'лишени[ея] свободы на срок (\d+\s*(?:год|года|лет)\s*\d*\s*(?:мес|месяц|месяцев)?)', text, re.IGNORECASE)
        if m:
            punishment = f"Лишение свободы {m.group(1).strip()}"
        else:
            m = re.search(r'обязательные работы на срок до (\d+)\s*час', text, re.IGNORECASE)
            if m:
                punishment = f"Обязательные работы {m.group(1)} ч."
            else:
                m = re.search(r'административный арест на срок до (\d+)\s*сут', text, re.IGNORECASE)
                if m:
                    punishment = f"Арест {m.group(1)} сут."
    data['punishment'] = punishment or '—'

    # ---------- Вердикт ----------
    if re.search(r'оправда[тн]', low):
        data['verdict'] = 'Оправдан (нет состава)'
    elif re.search(r'признан[а]?\s+виновн', low):
        data['verdict'] = 'Признан виновным'
    elif re.search(r'отказ[а-я]*\s+в\s+удовлетворении', low):
        data['verdict'] = 'Отказано в иске'
    elif re.search(r'призна[тн][а-я]*\s+.*экстремистск', low):
        data['verdict'] = 'Признано экстремистским'
    elif re.search(r'прекращ[а-я]*\s+производств', low):
        data['verdict'] = 'Производство прекращено'
    else:
        data['verdict'] = '—'

    # ---------- Объект ----------
    obj = ''
    for kw in OBJECT_KEYWORDS:
        if kw in low:
            obj = kw.capitalize()
            break
    data['object'] = obj or '—'

    # ---------- Цитаты ----------
    quotes = re.findall(r'«([^»]{20,200})»', text)
    if quotes:
        # берём 2 самые длинные (обычно самые информативные)
        top = sorted(quotes, key=len, reverse=True)[:2]
        data['basis'] = '; '.join(f'«{q.strip()[:120]}...»' if len(q) > 120 else f'«{q.strip()}»'
                                  for q in top)
    else:
        data['basis'] = '—'

    # ---------- Тип экспертизы ----------
    if 'комплексн' in low and 'психолого-лингвистическ' in low:
        data['expertise_type'] = 'Комплексная психолого-лингвистическая'
    elif 'психолого-лингвистическ' in low:
        data['expertise_type'] = 'Психолого-лингвистическая'
    elif 'лингвистическ' in low:
        data['expertise_type'] = 'Лингвистическая'
    elif 'психологическ' in low:
        data['expertise_type'] = 'Психологическая'
    else:
        data['expertise_type'] = '—'

    # ---------- Методы ----------
    found = [kw for kw in METHOD_KEYWORDS if kw in low]
    # уникализируем, сохраняя порядок
    found = list(dict.fromkeys(found))
    data['methods'] = ', '.join(found) or '—'

    # ---------- Цифровая среда ----------
    found_d = [kw for kw in DIGITAL_KEYWORDS if kw.lower() in low]
    found_d = list(dict.fromkeys(found_d))
    data['digital'] = ', '.join(found_d) or '—'

    return data


# ---------------------------------------------------------------------
# СОХРАНЕНИЕ РЕЗУЛЬТАТОВ
# ---------------------------------------------------------------------
def save_markdown(cases, filepath):
    with open(filepath, 'w', encoding='utf-8') as f:
        f.write('# Реестр судебных дел по лингвокриминалистике\n\n')
        f.write('| ' + ' | '.join(HEADERS) + ' |\n')
        f.write('|' + '|'.join([' :--- ' for _ in HEADERS]) + '|\n')
        for i, c in enumerate(cases, 1):
            row = [
                str(i), c['date'], c['article'], c['punishment'],
                c['verdict'], c['object'], c['basis'],
                c['expertise_type'], c['methods'], c['digital'], c['url']
            ]
            # защита от пайпов внутри ячеек
            row = [cell.replace('|', '/') for cell in row]
            f.write('| ' + ' | '.join(row) + ' |\n')
    log.info(f"Markdown сохранён: {filepath}")


def save_csv(cases, filepath):
    with open(filepath, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=HEADERS, delimiter=';')
        writer.writeheader()
        for i, c in enumerate(cases, 1):
            row = {
                '№': i, 'Дата': c['date'], 'Статья': c['article'],
                'Наказание': c['punishment'], 'Вердикт (суть)': c['verdict'],
                'Объект': c['object'], 'Основа (цитаты)': c['basis'],
                'Тип экспертизы': c['expertise_type'],
                'Инструменты / Методы': c['methods'],
                'Связь с цифровой средой': c['digital'],
                'URL': c['url'],
            }
            writer.writerow(row)
    log.info(f"CSV сохранён: {filepath}")


# ---------------------------------------------------------------------
# ГЛАВНЫЙ ЦИКЛ
# ---------------------------------------------------------------------
def main():
    cache = load_cache()
    cases = []
    seen_urls = set()

    for query in QUERIES:
        if len(cases) >= TARGET_COUNT:
            break

        log.info(f"=== Запрос: {query} ===")
        links = get_case_links(query, max_pages=10)

        for url in links:
            if len(cases) >= TARGET_COUNT:
                break
            if url in seen_urls or url_hash(url) in cache:
                continue

            log.info(f"[{len(cases)+1}/{TARGET_COUNT}] {url}")
            text = fetch_case_text(url)
            if len(text) < 500:  # отбрасываем пустые/битые страницы
                log.warning("  Слишком короткий текст — пропускаем")
                continue

            data = extract_case_data(text, url)
            # Отбрасываем записи без статьи и вердикта — это «шум»
            if data['article'] == '—' and data['verdict'] == '—':
                log.warning("  Нет статьи и вердикта — пропускаем")
                continue

            cases.append(data)
            seen_urls.add(url)
            cache.add(url_hash(url))

            # промежуточное сохранение каждые 10 дел
            if len(cases) % 10 == 0:
                save_markdown(cases, OUTPUT_MD)
                save_csv(cases, OUTPUT_CSV)
                save_cache(cache)
                log.info(f"Промежуточно сохранено {len(cases)} дел")

            # пауза между запросами к страницам
            time.sleep(random.uniform(2, 6))

    # финальное сохранение
    save_markdown(cases, OUTPUT_MD)
    save_csv(cases, OUTPUT_CSV)
    save_cache(cache)

    log.info(f"ГОТОВО. Собрано дел: {len(cases)}")
    log.info(f"Файлы: {OUTPUT_MD}, {OUTPUT_CSV}")


if __name__ == '__main__':
    main()
