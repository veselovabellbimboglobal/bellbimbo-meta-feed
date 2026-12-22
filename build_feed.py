#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Сборка товарного фида Meta для bellbimbo.by из публичных страниц сайта.
Только чтение (GET/HEAD), как обычный посетитель. Без админки, корзины, форм, REST API.
Запуск:  python3 build_feed.py            (полная сборка; страницы кешируются в pages/)
         python3 build_feed.py --fresh    (очистить кеш страниц и собрать заново)
"""
import re, os, sys, json, html, time, csv, hashlib, random, collections, shutil
import requests, threading
from concurrent.futures import ThreadPoolExecutor

BASE = 'https://bellbimbo.by'
DIR = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(DIR, 'pages')
OUT = os.path.join(DIR, 'bellbimbo-meta-feed.csv')
STATE = os.path.join(DIR, 'feed_state.json')
UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36'
ROOTS = {'devochkam': 'female', 'malchikam': 'male'}
SECTION_NAME_FIX = {'komplekt1': 'Комплекты для девочек'}  # у раздела h1 «Одежда для девочек»
ROOT_NAMES = {'devochkam': 'Девочкам', 'malchikam': 'Мальчикам'}
DELAY = 0.4   # общий интервал между запросами: не больше 2.5 запроса/с на все потоки
WORKERS = 4   # сервер отвечает ~2 с на страницу, поэтому несколько потоков, но под общим лимитом

_tls = threading.local()
HEADERS = {'User-Agent': UA, 'Accept-Language': 'ru-RU,ru;q=0.9'}
def _sess():
    s = getattr(_tls, 's', None)
    if s is None:
        s = requests.Session(); s.headers.update(HEADERS); _tls.s = s
    return s
_last = [0.0]
_lock = threading.Lock()
NREQ = collections.Counter()

def _wait():
    with _lock:
        d = time.time() - _last[0]
        if d < DELAY:
            time.sleep(DELAY - d)
        _last[0] = time.time()

def req(method, url, **kw):
    for attempt in range(6):
        _wait()
        try:
            r = _sess().request(method, url, timeout=(10, 30), allow_redirects=True, **kw)
        except requests.RequestException as e:
            time.sleep(5 * (attempt + 1)); continue
        NREQ[method] += 1
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(10 * (attempt + 1)); continue
        return r
    return None

def get(url):
    os.makedirs(CACHE, exist_ok=True)
    fn = os.path.join(CACHE, hashlib.md5(url.encode()).hexdigest() + '.html')
    if os.path.exists(fn):
        return open(fn, encoding='utf-8').read()
    r = req('GET', url)
    if r is None or r.status_code != 200:
        return None
    r.encoding = 'utf-8'
    open(fn, 'w', encoding='utf-8').write(r.text)
    return r.text

def strip_tags(t):
    t = re.sub(r'<br\s*/?>', '\n', t or '')
    t = re.sub(r'<[^>]+>', ' ', t)
    t = html.unescape(t)
    t = re.sub(r'[ \t\r\f\v]+', ' ', t)
    t = re.sub(r'\s*\n\s*', '\n', t)
    return t.strip()

# ---------------- 1. списки каталога ----------------
def list_items(page_html):
    """data-item в списке: ID предложения -> dict; плюс ссылки на карточки."""
    offers = {}
    for raw in re.findall(r'data-item="([^"]*)"', page_html):
        try:
            d = json.loads(html.unescape(raw))
        except Exception:
            continue
        if d.get('IBLOCK_ID') == 45 and d.get('ID'):
            offers[int(d['ID'])] = d
    links = re.findall(r'catalog-block__info-title[^"]*"[^>]*>\s*<a href="([^"]+)"', page_html)
    return offers, links

def max_page(page_html):
    p = [int(x) for x in re.findall(r'PAGEN_\d+=(\d+)', page_html)]
    return max(p) if p else 1

def pagen_name(page_html):
    m = re.search(r'(PAGEN_\d+)=\d+', page_html)
    return m.group(1) if m else 'PAGEN_1'

def crawl_listing(path):
    first = get(BASE + path)
    if not first:
        return {}, [], None
    h1 = re.search(r'<h1[^>]*>(.*?)</h1>', first, re.S)
    title = strip_tags(h1.group(1)) if h1 else ''
    pages = [first]
    n, pn = max_page(first), pagen_name(first)
    for i in range(2, n + 1):
        t = get(BASE + path + '?' + pn + '=' + str(i))
        if t: pages.append(t)
    offers, links = {}, []
    for t in pages:
        o, l = list_items(t)
        offers.update(o); links += l
    return offers, links, title

def subsections(root, page_html):
    res = []
    for m in re.finditer(r'href="(/catalog/' + root + r'/[a-z0-9_\-]+/)"', page_html):
        slug = m.group(1).rstrip('/').split('/')[-1]
        if slug.endswith('-e'):   # это карточка товара, а не раздел
            continue
        if m.group(1) not in res:
            res.append(m.group(1))
    return res

def card_key(url):
    # /catalog/<root>/<...>/<code>/?oid=.. -> code
    p = url.split('?')[0].rstrip('/').split('/')
    return p[-1]

# ---------------- 2. карточка товара ----------------
def parse_detail(t):
    d = {}
    m = re.search(r'data-item-id="(\d+)"\s+data-iblockid="44"', t)
    if not m:
        m = re.search(r"'PRODUCT_ID':'(\d+)'", t)
    if not m:
        m = re.search(r'id="bx_basket_div_(\d+)"', t)
    d['model_id'] = m.group(1) if m else None
    h1 = re.search(r'<h1[^>]*>(.*?)</h1>', t, re.S)
    d['h1'] = strip_tags(h1.group(1)) if h1 else ''
    m = re.search(r'js-detail-description">(.*?)</div>', t, re.S)
    d['desc'] = strip_tags(m.group(1)) if m else ''
    d['crumbs'] = [html.unescape(x).strip() for x in re.findall(r'breadcrumbs__item-name">([^<]+)', t)]
    m = re.search(r'<link rel="canonical" href="([^"]+)"', t)
    d['canonical'] = m.group(1) if m else ''
    d['ld'] = None
    for m in re.findall(r'<script type="application/ld\+json">(.*?)<\/script>', t, re.S):
        try:
            j = json.loads(m)
        except Exception:
            continue
        if j.get('@type') == 'Product':
            d['ld'] = j
    m = re.search(r'offers-template-json">(.*?)</template>', t, re.S)
    try:
        d['tree'] = json.loads(m.group(1)) if m else []
    except Exception:
        d['tree'] = []
    d['vals'] = {v: html.unescape(tt) for v, tt in re.findall(r'data-onevalue="(\d+)" data-title="([^"]*)"', t)}
    imgs = []
    for u in re.findall(r'<a href="([^"]+)" data-fancybox="gallery', t):
        if 'no_photo' in u or 'noimage' in u.lower():
            continue
        if u not in imgs: imgs.append(u)
    d['imgs'] = imgs
    m = re.search(r"Viewed\.addProduct\(\s*(\d+),\s*(\{.*?\})\s*\);", t, re.S)
    d['viewed'] = None
    if m:
        v = m.group(2)
        pid = re.search(r"'ID':'(\d+)'", v)
        po = re.search(r"'PRICEOLD':'([\d.]*)'", v)
        pp = re.search(r"'PRICE':'([\d.]*)'", v)
        d['viewed'] = {'id': pid.group(1) if pid else None,
                       'old': float(po.group(1)) if po and po.group(1) else None,
                       'price': float(pp.group(1)) if pp and pp.group(1) else None}
    m = re.search(r'data-offer-id="(\d+)"', t)
    d['sel_offer'] = m.group(1) if m else None
    m = re.search(r'price__new-val[^>]*>\s*([\d\s.,]+)', t)
    d['price_new_html'] = m.group(1).strip() if m else None
    m = re.search(r'price__old-val[^>]*>\s*([\d\s.,]+)', t)
    d['price_old_html'] = m.group(1).strip() if m else None
    return d

# ---------------- 3. картинки: оригинал JPG/PNG вместо webp ----------------
KNOWN_EXT = {}   # '/upload/iblock/xx/name' -> 'jpg' из data-item IMG в списках каталога
def original_image_guess(webp_url, fallback_ext):
    """Без HEAD-запросов: расширение оригинала берём из списка каталога (IMG), иначе как у главного фото карточки."""
    m = re.match(r'(?:https?://[^/]+)?/upload/dev2fun\.imagecompress/webp/(.+)\.webp$', webp_url)
    if not m:
        return (webp_url if webp_url.startswith('http') else BASE + webp_url), True
    stem = '/upload/' + m.group(1)
    if stem in KNOWN_EXT:
        return BASE + stem + '.' + KNOWN_EXT[stem], True
    return BASE + stem + '.' + fallback_ext, False

IMG_STATE = {}
def original_image(webp_url):
    """/upload/dev2fun.imagecompress/webp/iblock/xx/name.webp -> /upload/iblock/xx/name.<ext> (JPEG/PNG для Meta)."""
    if webp_url in IMG_STATE:
        return IMG_STATE[webp_url]
    res = None
    m = re.match(r'(?:https?://[^/]+)?/upload/dev2fun\.imagecompress/webp/(.+)\.webp$', webp_url)
    if m:
        stem = '/upload/' + m.group(1)
        for ext in ('jpg', 'JPG', 'png', 'jpeg', 'PNG', 'JPEG'):
            r = req('HEAD', BASE + stem + '.' + ext)
            if r is not None and r.status_code == 200 and (r.headers.get('content-type', '').startswith('image/jpeg') or r.headers.get('content-type', '').startswith('image/png')):
                res = BASE + stem + '.' + ext; break
    elif re.search(r'\.(jpe?g|png)$', webp_url, re.I):
        res = webp_url if webp_url.startswith('http') else BASE + webp_url
    IMG_STATE[webp_url] = res
    return res

# ---------------- 4. справочники ----------------
CAT_RULES = [
    (r'pitom|dlya-koshek|sobak', 5004),
    (r'verkhnyaya|kurtk|pukhovik|palto|park|vetrovk|kombinezon', 203),
    (r'zhilet', 1831),
    (r'sarafan|plate', 2271),
    (r'yubk', 1581),
    (r'short', 207),
    (r'bryuk|dzhins|legins|dzhogger', 204),
    (r'komplekt|kostyum', 7313),
    (r'pizham', 2580),
    (r'kolgotk|golfy', 215),
    (r'noski', 209),
    (r'golovn|shapk|kepk|panam', 173),
    (r'dlya-volos|obodok|zakolk|rezink', 171),
    (r'ryukzak|sumk', 100),
    (r'aksessuar', 167),
    (r'dzhemp|futbolk|bluzk|sorochk|rubash|longsliv|svitshot|khudi|tolstovk|vodolazk|top', 212),
]
TYPES = ['брюки', 'джеггинсы', 'леггинсы', 'джинсы', 'джемпер', 'свитшот', 'худи', 'толстовка', 'олимпийка',
         'кардиган', 'лонгслив', 'водолазка', 'футболка', 'поло', 'блузка', 'блуза', 'рубашка', 'сорочка', 'платье',
         'сарафан', 'юбка', 'шорты', 'жакет', 'бомбер', 'пиджак', 'куртка', 'пуховик', 'пальто', 'парка', 'ветровка',
         'комбинезон', 'жилет', 'комплект', 'костюм', 'пижама', 'колготки', 'носки', 'рюкзак', 'шапка']
def typ(title):
    """Тип вещи = самое левое слово-тип в названии ("жакет" в "жакет с юбкой")."""
    tl = title.lower().replace('ё', 'е')
    best = None
    for w in TYPES:
        m = re.search(r'\b' + w, tl)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), w)
    return best[1] if best else None

def gcat(text):
    for rx, c in CAT_RULES:
        if re.search(rx, text):
            return c
    return 1604

def color_from_name(name):
    parts = [p.strip() for p in (name or '').split(',')]
    for i, p in enumerate(parts):
        if p.startswith('М.') or p.startswith('M.'):
            rest = [x for x in parts[i + 1:] if not re.match(r'^р\.', x)]
            return ', '.join(rest)
    return ''

def size_from_name(name):
    m = re.search(r',\s*р\.\s*([^,]+)', name or '')
    return m.group(1).strip() if m else ''

def clean_title(h1):
    t = re.sub(r',?\s*(?:на\s+)?рост\s*[\d\s\-–]+(?:см)?\.?\s*$', '', h1, flags=re.I).strip()
    return t[:150]

def money(x):
    return '%.2f BYN' % x

# ---------------- main ----------------
def main():
    if '--fresh' in sys.argv and os.path.isdir(CACHE):
        shutil.rmtree(CACHE)
    t0 = time.time()
    st = {'excluded': collections.Counter(), 'problems': []}
    # 1. корни и подразделы
    list_offers = {}            # offer id -> data-item из списка
    card_root = collections.defaultdict(set)   # code -> {devochkam, malchikam}
    card_url = {}               # code -> url из списка
    card_sections = collections.defaultdict(list)  # code -> [(root, name, slug)]
    for root in ROOTS:
        offers, links, _ = crawl_listing('/catalog/' + root + '/')
        list_offers.update(offers)
        for l in links:
            k = card_key(l); card_root[k].add(root); card_url.setdefault(k, l.split('?')[0])
        for d in offers.values():
            k = card_key(d['DETAIL_PAGE_URL']); card_root[k].add(root); card_url.setdefault(k, d['DETAIL_PAGE_URL'].split('?')[0])
        first = get(BASE + '/catalog/' + root + '/')
        for sub in subsections(root, first):
            so, sl, stitle = crawl_listing(sub)
            list_offers.update(so)
            slug = sub.rstrip('/').split('/')[-1]
            stitle = SECTION_NAME_FIX.get(slug, stitle)
            for l in sl + [d['DETAIL_PAGE_URL'] for d in so.values()]:
                k = card_key(l)
                if (root, stitle, slug) not in card_sections[k]:
                    card_sections[k].append((root, stitle, slug))
                card_root[k].add(root); card_url.setdefault(k, l.split('?')[0])
        print('listing', root, 'cards so far', len(card_url), 'offers', len(list_offers), 'req', dict(NREQ), flush=True)
    for dd in list_offers.values():
        im = dd.get('IMG') or ''
        mm = re.match(r'(/upload/iblock/.+)\.([A-Za-z]+)$', im)
        if mm: KNOWN_EXT[mm.group(1)] = mm.group(2)
    # 2. карточки: сначала параллельно скачиваем недостающие страницы (общий лимит скорости)
    urls = [BASE + u for u in sorted(card_url.values())]
    with ThreadPoolExecutor(WORKERS) as ex:
        for i, _ in enumerate(ex.map(get, urls)):
            if i % 200 == 0:
                print('prefetch', i, '/', len(urls), 'req', dict(NREQ), round(time.time() - t0), 's', flush=True)
    rows, seen_ids, models = [], set(), set()
    st['img_guessed'] = 0; st['img_known'] = 0
    for n, (code, url) in enumerate(sorted(card_url.items())):
        if n % 100 == 0:
            print('detail', n, '/', len(card_url), 'rows', len(rows), 'req', dict(NREQ), round(time.time() - t0), 's', flush=True)
        t = get(BASE + url)
        if not t:
            st['excluded']['карточка не открылась'] += 1; st['problems'].append('не открылась ' + url); continue
        d = parse_detail(t)
        ld = d['ld']
        if not ld or not ld.get('offers'):
            st['excluded']['нет данных о предложениях'] += 1; st['problems'].append('нет JSON-LD offers ' + url); continue
        lo = ld['offers'].get('offers') or []
        size_by_id = {}
        for o in d['tree']:
            vals = [d['vals'].get(str(v), '') for v in (o.get('TREE') or {}).values()]
            size_by_id[str(o['ID'])] = ' '.join(x for x in vals if x)
        offers = []
        for o in lo:
            m = re.search(r'oid=(\d+)', o.get('url', ''))
            if not m:
                st['excluded']['предложение без ID (oid)'] += 1; continue
            offers.append({'id': m.group(1), 'price': float(o.get('price') or 0),
                           'avail': 'in stock' if 'InStock' in (o.get('availability') or '') else 'out of stock'})
        # старая цена: по выбранному предложению; если скидка есть или цены разные, открываем каждое ?oid=
        old_by_id = {}
        v = d['viewed']
        need_each = False
        if v and v['old'] and v['price'] and v['old'] > v['price'] + 0.001:
            need_each = True
        if len(set(o['price'] for o in offers)) > 1:
            need_each = True
        if need_each:
            for o in offers:
                to = get(BASE + url + '?oid=' + o['id'])
                vo = parse_detail(to)['viewed'] if to else None
                if vo and vo['id'] == o['id']:
                    old_by_id[o['id']] = (vo['old'], vo['price'])
                else:
                    st['problems'].append('не удалось проверить старую цену ' + url + '?oid=' + o['id'])
        # картинки
        fb = 'jpg'
        for u in d['imgs']:
            mm = re.match(r'(?:https?://[^/]+)?/upload/dev2fun\.imagecompress/webp/(.+)\.webp$', u)
            if mm and ('/upload/' + mm.group(1)) in KNOWN_EXT:
                fb = KNOWN_EXT['/upload/' + mm.group(1)]; break
        imgs = []
        for u in d['imgs']:
            x, known = original_image_guess(u, fb)
            st['img_known' if known else 'img_guessed'] += 1
            imgs.append(x)
        title = clean_title(d['h1'])
        desc = d['desc']
        if not desc:
            props = {p['name']: p['value'] for p in (ld.get('additionalProperty') or [])}
            bits = [title + '.']
            for key in ('Основная ткань изделия', 'Ткань подкладки', 'Модельные особенности', 'Коллекция'):
                if props.get(key):
                    bits.append('%s: %s.' % (key, props[key].replace('|', ', ')))
            desc = ' '.join(bits)
            st['excluded_note_desc'] = st.get('excluded_note_desc', 0) + 1
        roots = card_root.get(code, set())
        gender = 'unisex' if len(roots) > 1 else ROOTS.get(next(iter(roots)) if roots else '', 'unisex')
        secs = card_sections.get(code, [])
        if secs:
            r0 = secs[0]
            ptype = ROOT_NAMES[r0[0]] + ' > ' + r0[1]
        else:
            ptype = ' > '.join(ROOT_NAMES[r] for r in sorted(roots)) or 'Каталог'
        catkey = ' '.join(s[2] for s in secs) + ' ' + code
        cat = gcat(catkey)
        model = d['model_id'] or ('card-' + code)
        if not d['model_id']:
            st['problems'].append('нет ID модели, взят код карточки ' + url)
        model_colors = [color_from_name(list_offers[int(o['id'])]['NAME']) for o in offers if int(o['id']) in list_offers]
        model_color = next((c for c in model_colors if c), '')
        for o in offers:
            oid = o['id']
            if oid in seen_ids:
                st['excluded']['дубль ID'] += 1; continue
            lname = list_offers.get(int(oid), {}).get('NAME', '')
            size = size_by_id.get(oid) or size_from_name(lname)
            if size.strip().lower() in ('нет', '-', 'б/р', 'без размера'):
                size = ''
            color = color_from_name(lname) or model_color
            price, sale = o['price'], ''
            if oid in old_by_id:
                old, cur = old_by_id[oid]
                if cur: price = cur
                if old and cur and old > cur + 0.001:
                    price, sale = old, cur
            if price <= 0:
                st['excluded']['цена 0 или нет цены'] += 1; continue
            if not imgs:
                st['excluded']['нет фото'] += 1; continue
            seen_ids.add(oid); models.add(model)
            rows.append({
                'id': oid, 'item_group_id': model, 'title': title, 'description': desc[:5000],
                'availability': o['avail'], 'condition': 'new',
                'price': money(price), 'sale_price': money(sale) if sale else '',
                'link': (d['canonical'] or (BASE + url)) + '?oid=' + oid,
                'image_link': imgs[0], 'additional_image_link': ','.join(imgs[1:11]),
                'brand': 'Bell Bimbo', 'size': size, 'color': color, 'gender': gender,
                'age_group': 'kids', 'google_product_category': str(cat), 'product_type': ptype,
            })
    # разделы для карточек, которых нет в подразделах 1-го уровня: по первому слову названия
    # берём самый частый раздел среди уже разложенных карточек того же пола (только если он однозначен)
    vote = collections.defaultdict(collections.Counter)
    type_vote = collections.defaultdict(collections.Counter)
    for r in rows:
        if ' > ' in r['product_type']:
            vote[(r['product_type'].split(' > ')[0], r['title'].split()[0].lower())][r['product_type']] += 1
            if typ(r['title']):
                type_vote[(r['product_type'].split(' > ')[0], typ(r['title']))][r['product_type']] += 1
    st['ptype_inferred'] = 0; st['ptype_root_only'] = 0
    for r in rows:
        if ' > ' not in r['product_type'] or r['product_type'].split(' > ')[1] in ('Мальчикам', 'Девочкам'):
            base = r['product_type'].split(' > ')[0]
            if r['product_type'] == 'Девочкам > Мальчикам':
                r['product_type'] = 'Девочкам'
            v = vote.get((base, r['title'].split()[0].lower()))
            if not v or max(v.values()) < 0.8 * sum(v.values()):
                t = typ(r['title'])
                if t:
                    v = type_vote.get((base, t)) or v
            if v:
                best, n = v.most_common(1)[0]
                if n >= 0.8 * sum(v.values()):
                    r['product_type'] = best; st['ptype_inferred'] += 1; continue
            st['ptype_root_only'] += 1
    # фото: оригиналы, расширение которых не подтверждено списком каталога, проверяем HEAD-запросом
    # (кеш img_check.json; при пересборке повторно не проверяются). Без --check-images
    # непроверенные доп. фото выкидываются, чтобы в Meta не ушли битые ссылки.
    chk_path = os.path.join(DIR, 'img_check.json')
    chk = json.load(open(chk_path, encoding='utf-8')) if os.path.exists(chk_path) else {}
    def is_known(u):
        stem = u.replace(BASE, '').rsplit('.', 1)[0]
        return stem in KNOWN_EXT and u.endswith('.' + KNOWN_EXT[stem])
    todo = sorted({u for r in rows for u in [r['image_link']] + [x for x in r['additional_image_link'].split(',') if x]
                   if not is_known(u) and u not in chk})
    if '--check-images' in sys.argv and todo:
        def probe(u):
            stem = u.rsplit('.', 1)[0]
            for ext in (u.rsplit('.', 1)[1], 'JPG', 'jpg', 'png', 'PNG', 'jpeg', 'JPEG'):
                r = req('HEAD', stem + '.' + ext)
                if r is not None and r.status_code == 200 and r.headers.get('content-type', '').split(';')[0] in ('image/jpeg', 'image/png'):
                    return stem + '.' + ext
            return None
        print('check images', len(todo), flush=True)
        with ThreadPoolExecutor(WORKERS) as ex:
            for i, (u, res) in enumerate(zip(todo, ex.map(probe, todo))):
                chk[u] = res
                if i % 500 == 0:
                    json.dump(chk, open(chk_path, 'w', encoding='utf-8'))
                    print('images', i, '/', len(todo), round(time.time() - t0), 's', flush=True)
        json.dump(chk, open(chk_path, 'w', encoding='utf-8'))
    def fix(u):
        if is_known(u): return u
        return chk.get(u)
    st['img_dropped'] = 0; st['img_ext_fixed'] = 0
    keep = []
    for r in rows:
        m = fix(r['image_link'])
        ex_ = [fix(x) for x in r['additional_image_link'].split(',') if x]
        st['img_dropped'] += sum(1 for x in ex_ if not x)
        ex_ = [x for x in ex_ if x]
        if not m and ex_:
            m = ex_.pop(0)
        if not m:
            st['excluded']['нет проверенного фото'] = st['excluded'].get('нет проверенного фото', 0) + 1; continue
        st['img_ext_fixed'] += sum(1 for a, b in zip([r['image_link']] + r['additional_image_link'].split(','), [m] + ex_) if a != b)
        r['image_link'] = m; r['additional_image_link'] = ','.join(ex_[:10]); keep.append(r)
    rows = keep
    models = {r['item_group_id'] for r in rows}
    fields = ['id', 'item_group_id', 'title', 'description', 'availability', 'condition', 'price', 'sale_price', 'link',
              'image_link', 'additional_image_link', 'brand', 'size', 'color', 'gender', 'age_group',
              'google_product_category', 'product_type']
    with open(OUT, 'w', encoding='utf-8', newline='') as f:
        w = csv.DictWriter(f, fieldnames=fields, quoting=csv.QUOTE_MINIMAL)
        w.writeheader(); w.writerows(rows)
    st['rows'] = len(rows); st['models'] = len(models); st['cards'] = len(card_url)
    st['list_offers'] = len(list_offers); st['requests'] = dict(NREQ); st['seconds'] = round(time.time() - t0)
    st['excluded'] = dict(st['excluded'])
    json.dump(st, open(STATE, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('DONE', json.dumps({k: v for k, v in st.items() if k != 'problems'}, ensure_ascii=False), 'problems', len(st['problems']))

if __name__ == '__main__':
    main()
