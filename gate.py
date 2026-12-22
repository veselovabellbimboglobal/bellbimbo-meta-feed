#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Защита от сломанного фида: решает, можно ли публиковать новый файл.

Проверяет новый bellbimbo-meta-feed.csv:
  - заголовки колонок ровно такие, как требует Meta;
  - нет повторов id;
  - строк не меньше 70% от прошлого опубликованного фида
    (docs/facebook-feed.csv; если его ещё нет — базовая планка 8627 из задания).

Код возврата 0 — публиковать можно; 1 — оставить вчерашний файл, запуск считать упавшим.
"""
import csv, os, sys

DIR = os.path.dirname(os.path.abspath(__file__))
NEW = os.path.join(DIR, 'bellbimbo-meta-feed.csv')
PUB = os.path.join(DIR, 'docs', 'facebook-feed.csv')
BASELINE = 8627  # размер принятого агентством фида на момент настройки

FIELDS = ['id', 'item_group_id', 'title', 'description', 'availability', 'condition',
          'price', 'sale_price', 'link', 'image_link', 'additional_image_link', 'brand',
          'size', 'color', 'gender', 'age_group', 'google_product_category', 'product_type']


def read_rows(path):
    with open(path, encoding='utf-8') as f:
        rd = csv.DictReader(f)
        return rd.fieldnames, list(rd)


if not os.path.exists(NEW):
    print('GATE FAIL: нет файла', NEW, flush=True); sys.exit(1)

header, rows = read_rows(NEW)
fail = False

if header != FIELDS:
    print('GATE FAIL: заголовки колонок не совпадают.', flush=True)
    print('  ожидали:', ','.join(FIELDS), flush=True)
    print('  получили:', ','.join(header or []), flush=True)
    fail = True

ids = [r['id'] for r in rows]
dups = sorted({i for i in ids if ids.count(i) > 1}) if len(ids) != len(set(ids)) else []
if dups:
    print('GATE FAIL: повторяющиеся id (%d):' % len(dups), dups[:10], flush=True); fail = True

prev = BASELINE
if os.path.exists(PUB):
    try:
        _, prev_rows = read_rows(PUB)
        prev = len(prev_rows) or BASELINE
    except Exception as e:
        print('GATE: не прочитал прошлый фид (%s), беру планку %d' % (e, BASELINE), flush=True)

need = int(prev * 0.70)
print('GATE: строк в новом фиде %d, в прошлом %d, порог %d (70%%)' % (len(rows), prev, need), flush=True)
if len(rows) < need:
    print('GATE FAIL: строк меньше 70%% от прошлого фида.', flush=True); fail = True

if fail:
    sys.exit(1)
print('GATE OK: фид можно публиковать', flush=True)
