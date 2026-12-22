#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Проверка готового фида bellbimbo-meta-feed.csv по живому сайту.
Берёт случайные строки и проверяет, что ссылки на товары и фото открываются,
и сверяет цену/размер/наличие с карточкой. Только чтение (GET/HEAD).

Коды возврата:
  0  — выборка в порядке (ссылки на товары все открываются, битых фото мало);
  1  — есть системная проблема (мёртвые ссылки или много битых фото) — публиковать нельзя.

Результат пишется в verify.json рядом со скриптом.
"""
import csv, random, re, json, time, os, sys, requests

DIR = os.path.dirname(os.path.abspath(__file__))
CSV = os.path.join(DIR, 'bellbimbo-meta-feed.csv')
OUT = os.path.join(DIR, 'verify.json')

random.seed(1512)
rows = list(csv.DictReader(open(CSV, encoding='utf-8')))
if not rows:
    print('VERIFY FAIL: фид пустой', flush=True)
    sys.exit(1)

S = requests.Session()
S.headers['User-Agent'] = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36'
S.headers['Accept-Language'] = 'ru-RU,ru;q=0.9'


def st(u, m='HEAD'):
    """Статус и content-type с таймаутами и парой повторов, редиректы разрешены."""
    for attempt in range(3):
        time.sleep(0.4)
        try:
            r = S.request(m, u, timeout=(10, 30), allow_redirects=True)
        except Exception as e:
            if attempt == 2:
                return str(e)[:40], ''
            time.sleep(3 * (attempt + 1)); continue
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(5 * (attempt + 1)); continue
        return r.status_code, r.headers.get('content-type', '')
    return 'retry', ''


def is_img(ct):
    return str(ct).split(';')[0].strip() in ('image/jpeg', 'image/png')


out = {'links': [], 'images': [], 'addl': [], 'manual': []}

for r in random.sample(rows, min(20, len(rows))):
    out['links'].append((r['link'],) + st(r['link'], 'GET'))
    out['images'].append((r['image_link'],) + st(r['image_link']))

extra = [u for r in rows for u in r['additional_image_link'].split(',') if u]
for u in random.sample(extra, min(40, len(extra))):
    out['addl'].append((u,) + st(u))

bym = {}
for r in rows:
    bym.setdefault(r['item_group_id'], []).append(r)
multi = [v for v in bym.values() if len(v) >= 3]
for grp in random.sample(multi, min(5, len(multi))):
    r = random.choice(grp)
    time.sleep(0.4)
    try:
        t = S.get(r['link'], timeout=(10, 30)).text
    except Exception:
        t = ''
    sel = re.search(r'data-offer-id="(\d+)"', t)
    act = re.search(r'sku-props__value--active" data-onevalue="\d+" data-title="([^"]*)"', t)
    pr = re.search(r'price__new-val[^>]*>\s*([\d.,\s]+)', t)
    old = 'price__old-val' in t
    btn = re.findall(r'<[^>]*to_cart[^>]*>', t)
    ids = sorted({x for b in btn for x in re.findall(r'data-id="(\d+)"', b)})
    vc = re.search(r"'ID':'(\d+)'", t)
    ld = [o for mm in re.findall(r'<script type="application/ld\+json">(.*?)<\/script>', t, re.S)
          for o in ((json.loads(mm).get('offers') or {}).get('offers') or []) if 'oid=' + r['id'] in o.get('url', '')]
    out['manual'].append({'id': r['id'], 'model': r['item_group_id'], 'feed_price': r['price'],
        'feed_size': r['size'], 'feed_color': r['color'], 'feed_avail': r['availability'],
        'title': r['title'], 'link': r['link'],
        'page_selected_offer': sel and sel.group(1), 'page_active_size': act and act.group(1),
        'page_price': pr and pr.group(1).strip(), 'old_price_on_page': old,
        'to_cart_data_id': ids, 'viewed_id': vc and vc.group(1),
        'ld_avail': ld and ld[0]['availability']})

json.dump(out, open(OUT, 'w', encoding='utf-8'), ensure_ascii=False, indent=0)

# ---- оценка: мёртвые ссылки на товары недопустимы, битых фото — не больше 10% ----
bad_links = [x for x in out['links'] if x[1] != 200]
all_imgs = out['images'] + out['addl']
bad_imgs = [x for x in all_imgs if not is_img(x[2])]
img_bad_share = len(bad_imgs) / len(all_imgs) if all_imgs else 0

print('VERIFY: ссылок %d (битых %d), фото %d (битых %d, %.0f%%)' % (
    len(out['links']), len(bad_links), len(all_imgs), len(bad_imgs), 100 * img_bad_share), flush=True)

fail = False
if bad_links:
    print('VERIFY FAIL: мёртвые ссылки на товары:', bad_links[:5], flush=True); fail = True
if img_bad_share > 0.10:
    print('VERIFY FAIL: битых фото больше 10%:', bad_imgs[:5], flush=True); fail = True

if fail:
    sys.exit(1)
print('VERIFY OK', flush=True)
