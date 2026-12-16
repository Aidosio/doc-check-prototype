#!/usr/bin/env python3
"""Генератор 24 тестовых комплектов: заявка + накладная З-2 (или ТТН) + счёт на оплату.

Все компании и люди вымышленные, названия начинаются с «Тест-», на каждом листе «ОБРАЗЕЦ».
Раскладка З-2 и счёта по бланкам из templates/ (приказ МФ РК № 562, прил. 26; счёт как в бланке).
Заявка и ТТН: условная форма (утверждённого бланка нет в templates/).

Запуск:  python3 make_kits.py [--out kits]
Нужно: Python 3.10+, reportlab, Pillow, poppler (pdftoppm). Шрифт DejaVu Sans в папке fonts/.
"""
import argparse
import json
import random
import shutil
import subprocess
import tempfile
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

SEED = 20261217
VAT_RATE = Decimal("16")
FONT_DIR = Path(__file__).resolve().parent / "fonts"  # DejaVu Sans лежит рядом, работает на Windows/macOS/Linux
pdfmetrics.registerFont(TTFont("R", str(FONT_DIR / "DejaVuSans.ttf")))
pdfmetrics.registerFont(TTFont("B", str(FONT_DIR / "DejaVuSans-Bold.ttf")))

D2 = Decimal("0.01")


def q2(x):
    return Decimal(x).quantize(D2, ROUND_HALF_UP)


def q0(x):
    return Decimal(x).quantize(Decimal("1"), ROUND_HALF_UP)


def vat_in(total, rate=VAT_RATE):
    """НДС, включённый в сумму: сумма × ставка / (100 + ставка)."""
    return q2(Decimal(total) * rate / (Decimal(100) + rate))


# ---------------------------------------------------------------- БИН
W1 = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]
W2 = [3, 4, 5, 6, 7, 8, 9, 10, 11, 1, 2]


def bin_check_digit(d11):
    s = sum(int(a) * b for a, b in zip(d11, W1)) % 11
    if s == 10:
        s = sum(int(a) * b for a, b in zip(d11, W2)) % 11
        if s == 10:
            return None
    return s


def make_bin(rng):
    while True:
        d11 = f"{rng.randint(5, 24):02d}{rng.randint(1, 12):02d}4{rng.randint(0, 1)}{rng.randint(0, 99999):05d}"
        c = bin_check_digit(d11)
        if c is not None:
            return d11 + str(c)


# ---------------------------------------------------------------- суммы прописью
U_M = ["", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
U_F = ["", "одна", "две"] + U_M[3:]
TEENS = ["десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать", "пятнадцать",
         "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать"]
TENS = ["", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят", "восемьдесят", "девяносто"]
HUND = ["", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот", "восемьсот", "девятьсот"]
GROUPS = [(("тысяча", "тысячи", "тысяч"), "f"), (("миллион", "миллиона", "миллионов"), "m"),
          (("миллиард", "миллиарда", "миллиардов"), "m")]


def _plural(n, forms):
    if 11 <= n % 100 <= 14:
        return forms[2]
    return forms[0] if n % 10 == 1 else forms[1] if 2 <= n % 10 <= 4 else forms[2]


def _triad(n, gender):
    words = [HUND[n // 100]]
    t = n % 100
    if 10 <= t <= 19:
        words.append(TEENS[t - 10])
    else:
        words.append(TENS[t // 10])
        words.append((U_F if gender == "f" else U_M)[t % 10])
    return [w for w in words if w]


def int_words(n):
    if n == 0:
        return "ноль"
    parts, gi = [], -1
    while n:
        n, tri = divmod(n, 1000)
        if tri:
            if gi < 0:
                parts.insert(0, " ".join(_triad(tri, "m")))
            else:
                forms, g = GROUPS[gi]
                parts.insert(0, " ".join(_triad(tri, g) + [_plural(tri, forms)]))
        gi += 1
    return " ".join(parts)


def amount_words(total):
    total = q2(total)
    tenge = int(total)
    tiyn = int((total - tenge) * 100)
    w = int_words(tenge)
    return f"{w[0].upper()}{w[1:]} тенге {tiyn:02d} тиын"


POS_WORDS = {1: "одна позиция", 2: "две позиции", 3: "три позиции", 4: "четыре позиции", 5: "пять позиций",
             6: "шесть позиций", 7: "семь позиций", 8: "восемь позиций"}

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
          "ноября", "декабря"]


def d_num(d):
    return d.strftime("%d.%m.%Y")


def d_words(d):
    return f"{d.day} {MONTHS[d.month - 1]} {d.year} г."


def money(x, style="comma"):
    """comma: 1 250 000,00   dot: 1 250 000.00   plain: 1250000 (или 1250000.50)."""
    x = q2(x)
    if style == "plain":
        return str(int(x)) if x == int(x) else f"{x:.2f}"
    s = f"{x:,.2f}".replace(",", " ")
    return s.replace(".", ",") if style == "comma" else s


def qty_str(q):
    q = Decimal(q)
    return str(int(q)) if q == int(q) else f"{q}".replace(".", ",")


# ---------------------------------------------------------------- справочники (всё вымышленное)
SUPPLIERS = ["Тест-Астық", "Тест-Сауда", "Тест-Құрылыс", "Тест-Опт", "Тест-Химия", "Тест-Сусын", "Тест-Құбыр",
             "Тест-Май", "Тест-Дән", "Тест-Жем", "Тест-Кеңсе", "Тест-Ыдыс"]
BUYERS = ["Тест-Маркет", "Тест-Дүкен", "Тест-Логистик", "Тест-Строй", "Тест-Агро", "Тест-Тамақ", "Тест-Сервис",
          "Тест-База"]
STREETS = ["Тест көшесі", "ул. Тестовая", "Сынақ даңғылы", "ул. Образцовая", "Үлгі көшесі"]
DISTRICTS = ["Есіл ауданы", "Сарыарқа ауданы", "Алматы ауданы", "Байқоңыр ауданы", "Нұра ауданы"]
PEOPLE = ["Тестов Ерлан", "Тестова Әсел", "Сынақов Нұрлан", "Үлгіева Гүлнұр", "Тестов Қайрат", "Образцова Айгүл",
          "Сынақова Мөлдір", "Тестов Ұлан"]

CAT = {
    "flour": [("Мука пшеничная высший сорт, 50 кг", "мешок", (15500, 17500), Decimal("50.2"))],
    "sugar": [("Сахар-песок, 50 кг", "мешок", (21000, 23500), Decimal("50.2")),
              ("Соль поваренная йодированная, 25 кг", "мешок", (1900, 2300), Decimal("25.1"))],
    "cement": [("Цемент М400, 50 кг", "мешок", (2600, 2900), Decimal("50.0"))],
    "chem": [("Стиральный порошок, 3 кг", "упак.", (2900, 3300), Decimal("3.1")),
             ("Средство для мытья посуды, 1 л", "шт", (650, 800), Decimal("1.05")),
             ("Мыло хозяйственное, 200 г", "шт", (250, 320), Decimal("0.2")),
             ("Отбеливатель, 1 л", "шт", (450, 560), Decimal("1.1")),
             ("Чистящее средство, 500 г", "шт", (520, 640), Decimal("0.55"))],
    "drinks": [("Вода питьевая 1,5 л (6 шт.)", "упак.", (1200, 1450), Decimal("9.3")),
               ("Сок яблочный 1 л (12 шт.)", "упак.", (6900, 7600), Decimal("12.6")),
               ("Лимонад 1 л (12 шт.)", "упак.", (4800, 5400), Decimal("12.5"))],
    "build": [("Кирпич облицовочный", "шт", (95, 120), Decimal("2.6")),
              ("Гипсокартон 12,5 мм", "лист", (2900, 3400), Decimal("23")),
              ("Шпаклёвка финишная, 25 кг", "мешок", (4200, 4800), Decimal("25.2")),
              ("Грунтовка, 10 л", "канистра", (6800, 7500), Decimal("10.5")),
              ("Профиль ПП 60×27, 3 м", "шт", (950, 1150), Decimal("1.4")),
              ("Саморезы 3,5×25 (1000 шт.)", "упак.", (2400, 2800), Decimal("1.1")),
              ("Утеплитель минвата 50 мм", "упак.", (9800, 11200), Decimal("9")),
              ("Плитка керамическая 30×30", "м²", (3900, 4600), Decimal("16"))],
    "pipes": [("Труба стальная 57×3,5 мм", "м", (2400, 2800), Decimal("4.62")),
              ("Труба ПНД 110 мм", "м", (2100, 2500), Decimal("3.2"))],
    "oil": [("Масло подсолнечное 1 л (15 шт.)", "упак.", (13500, 15500), Decimal("14.6")),
            ("Масло подсолнечное 5 л", "шт", (4300, 4900), Decimal("4.7")),
            ("Маргарин 250 г (40 шт.)", "упак.", (11000, 12500), Decimal("10.4"))],
    "grains": [("Рис длиннозёрный, 25 кг", "мешок", (13000, 15000), Decimal("25.1")),
               ("Гречка, 25 кг", "мешок", (14500, 16500), Decimal("25.1")),
               ("Пшено, 25 кг", "мешок", (8800, 9800), Decimal("25.1")),
               ("Овсяные хлопья, 20 кг", "мешок", (9000, 10500), Decimal("20.1")),
               ("Перловка, 25 кг", "мешок", (6500, 7400), Decimal("25.1")),
               ("Горох колотый, 25 кг", "мешок", (6900, 7800), Decimal("25.1"))],
    "feed": [("Комбикорм для КРС, 40 кг", "мешок", (6200, 7000), Decimal("40.1")),
             ("Отруби пшеничные, 30 кг", "мешок", (2800, 3300), Decimal("30.1"))],
    "stat": [("Бумага офисная А4, 500 листов", "упак.", (2300, 2600), Decimal("2.5")),
             ("Ручка шариковая синяя", "шт", (90, 140), Decimal("0.01")),
             ("Папка-регистратор 75 мм", "шт", (950, 1200), Decimal("0.4"))],
    "dishes": [("Тарелка 24 см", "шт", (900, 1200), Decimal("0.5")),
               ("Кружка 300 мл", "шт", (700, 950), Decimal("0.35")),
               ("Кастрюля 5 л", "шт", (7500, 9000), Decimal("1.6"))],
}

# id, товары, позиций, формат, транспортный документ, особенности
SPECS = [
    ("C01", "flour", 1, "pdf", "nakladnaya", {}),
    ("C02", "sugar", 2, "pdf", "nakladnaya", {"fixed": [(50, 21000), (100, 2000)], "schet_money": "plain"}),
    ("C03", "cement", 1, "scan", "ttn", {"fixed": [(400, 2750)], "zayavka_weight_t": True}),
    ("C04", "chem", 5, "pdf", "nakladnaya", {"zdate": date(2027, 1, 3), "ndate": date(2027, 1, 5)}),
    ("C05", "drinks", 3, "photo", "nakladnaya", {"schet_name_reversed": True}),
    ("C06", "build", 8, "scan", "nakladnaya", {"shuffle": True}),
    ("C07", "pipes", 2, "pdf", "ttn", {"bin_spaces": True}),
    ("C08", "oil", 2, "photo", "nakladnaya", {"same_date": True}),
    ("C09", "grains", 6, "pdf", "nakladnaya", {"vat_round_int": True}),
    ("C10", "feed", 2, "scan", "nakladnaya", {"schet_two_pages": True}),
    ("C11", "stat", 3, "pdf", "nakladnaya", {"no_vat": True}),
    ("C12", "dishes", 3, "scan", "nakladnaya", {"zayavka_no_prices": True}),
    ("E01", "flour", 1, "pdf", "nakladnaya", {"error": "bin_buyer_schet", "no_sign": True}),
    ("E02", "sugar", 2, "scan", "nakladnaya", {"fixed": [(102, 22000), (60, 2100)], "error": "qty_more_nakl",
                                               "no_sign": True}),
    ("E03", "cement", 1, "photo", "ttn", {"fixed": [(400, 2800)], "zayavka_weight_t": True,
                                          "error": "weight_ttn", "no_sign": True}),
    ("E04", "chem", 4, "pdf", "nakladnaya", {"error": "line_sum_schet", "no_sign": True}),
    ("E05", "drinks", 3, "pdf", "nakladnaya", {"error": "price_schet", "no_sign": True}),
    ("E06", "build", 5, "scan", "nakladnaya", {"error": "date_nakl", "generic": True}),
    ("E07", "pipes", 1, "pdf", "ttn", {"error": "basis_schet", "generic": True}),
    ("E08", "grains", 4, "photo", "nakladnaya", {"error": "vat_schet", "generic": True}),
    ("E09", "oil", 3, "pdf", "nakladnaya", {"error": "missing_item_nakl", "generic": True}),
    ("E10", "feed", 2, "scan", "nakladnaya", {"error": "words_schet", "generic": True}),
    ("U01", "drinks", 2, "photo", "nakladnaya", {"unreadable": "schet_total"}),
    ("U02", "sugar", 2, "scan", "nakladnaya", {"unreadable": "schet_basis"}),
]

RULES = {
    1: "БИН продавца и покупателя одинаковые, контрольная цифра верна",
    2: "Номер заявки-основания в ТТН и счёте = номеру заявки",
    3: "Даты: заявка ≤ накладная (ТТН), заявка ≤ счёт",
    4: "Состав позиций одинаковый",
    5: "Количество: больше заявки = не совпало, меньше = проверьте",
    6: "Цена в накладной и счёте = цене в заявке",
    7: "Сумма строки = количество × цена",
    8: "Итого = сумма строк; НДС 16% только если документ с НДС",
    9: "Вес брутто в ТТН = весу в заявке (±0,5%)",
    10: "Сумма прописью = сумме цифрами",
    11: "Есть подпись получателя",
    12: "Название груза не слишком общее",
}
GENERIC = {"nakladnaya": "Товар", "ttn": "Груз"}


# ---------------------------------------------------------------- данные комплекта
def company(rng, name, used_bins):
    b = make_bin(rng)
    while b in used_bins:
        b = make_bin(rng)
    used_bins.add(b)
    return {"name": name, "form": "ТОО", "bin": b,
            "address": f"Астана қ., {rng.choice(DISTRICTS)}, {rng.choice(STREETS)}, {rng.randint(1, 99)}"}


def build_kit(idx, spec):
    kid, cat, n, fmt, tdoc, ex = spec
    rng = random.Random(SEED * 100 + idx)
    used = set()
    sup = company(rng, SUPPLIERS[idx % len(SUPPLIERS)], used)
    buy = company(rng, BUYERS[idx % len(BUYERS)], used)
    carrier = company(rng, "Тест-Транс", used)
    no_vat = ex.get("no_vat", False)

    goods = CAT[cat][:n]
    items = []
    for i, (name, unit, (pmin, pmax), w) in enumerate(goods):
        if "fixed" in ex:
            qty, price = ex["fixed"][i]
        else:
            qty = rng.choice([5, 8, 10, 12, 15, 20, 24, 25, 30, 40, 50, 60, 80, 100, 120, 150, 200])
            if unit == "м":
                qty = rng.choice([120, 150, 200, 240, 300])
            if unit == "шт" and pmax < 200:
                qty = rng.choice([500, 1000, 1500, 2000])
            price = rng.randrange(pmin, pmax, 10)
        items.append({"name": name, "unit": unit, "qty": Decimal(qty), "price": Decimal(price),
                      "unit_weight": w, "nomenclature": f"{rng.randint(1000, 9999)}"})

    if ex.get("vat_round_int"):
        # ловушка C09: НДС строк округлён до тенге, сумма строк отличается от НДС итога на 0,3..1 ₸
        for _ in range(500):
            for it, g in zip(items, goods):
                it["price"] = Decimal(rng.randrange(g[2][0], g[2][1])) + Decimal(rng.choice([0, 0.5])).quantize(D2)
            lines = [q2(it["qty"] * it["price"]) for it in items]
            diff = abs(sum(q0(vat_in(s)) for s in lines) - vat_in(sum(lines)))
            if Decimal("0.3") <= diff <= Decimal("1"):
                break
        else:
            raise RuntimeError("C09: не подобрались цены")

    zdate = ex.get("zdate") or date(2026, 12, 1) + timedelta(days=rng.randint(0, 25))
    ndate = ex.get("ndate") or zdate + timedelta(days=rng.randint(1, 3))
    if ex.get("same_date"):
        ndate = zdate
    sdate = ndate

    znum = f"ЗК-{rng.randint(100, 999):05d}"
    weight_kg = q0(sum(it["qty"] * it["unit_weight"] for it in items))
    signer = rng.sample(PEOPLE, 4)

    # ---- заявка
    z = {"doc": "zayavka", "title": "Заявка на поставку товара", "number": znum, "date": zdate,
         "supplier": sup, "buyer": buy, "delivery_address": buy["address"],
         "items": [{"name": it["name"], "unit": it["unit"], "qty": it["qty"],
                    "price": None if ex.get("zayavka_no_prices") else it["price"],
                    "sum": None if ex.get("zayavka_no_prices") else q2(it["qty"] * it["price"])} for it in items],
         "vat_mode": "без НДС" if no_vat else "с НДС",
         "weight_kg": weight_kg, "weight_display": "t" if ex.get("zayavka_weight_t") else "kg",
         "contact": signer[0]}
    z["total"] = None if ex.get("zayavka_no_prices") else sum(i["sum"] for i in z["items"])

    # ---- накладная З-2 или ТТН
    if tdoc == "nakladnaya":
        nitems = []
        for it in items:
            s = q2(it["qty"] * it["price"])
            v = None if no_vat else (q0(vat_in(s)) if ex.get("vat_round_int") else vat_in(s))
            nitems.append({"name": it["name"], "nomenclature": it["nomenclature"], "unit": it["unit"],
                           "qty_to_release": it["qty"], "qty": it["qty"], "price": it["price"], "sum": s, "vat": v})
        t = {"doc": "nakladnaya", "title": "Накладная на отпуск запасов на сторону (форма З-2)",
             "number": f"{rng.randint(1, 999):011d}", "date": ndate, "supplier": sup, "buyer": buy,
             "responsible": signer[1], "items": nitems, "vat_mode": z["vat_mode"],
             "basis_number": None, "weight_kg": None,
             "receiver_signed": True, "receiver_name": signer[2], "released_by": signer[1]}
    else:
        titems = []
        for it in items:
            titems.append({"name": it["name"], "unit": it["unit"], "qty": it["qty"],
                           "places": max(1, int(it["qty"] // 50)) if it["unit"] == "мешок" else max(1, int(it["qty"] // 60)),
                           "weight_kg": q0(it["qty"] * it["unit_weight"])})
        t = {"doc": "ttn", "title": "Товарно-транспортная накладная (условная форма)",
             "number": f"{rng.randint(1, 9999):07d}", "date": ndate, "shipper": sup, "consignee": buy,
             "carrier": carrier, "vehicle": f"{rng.randint(100, 999)} TST 01", "driver": signer[3],
             "load_point": sup["address"], "unload_point": buy["address"], "basis_number": znum,
             "basis_date": zdate, "items": titems, "receiver_signed": True, "receiver_name": signer[2]}
        t["weight_kg"] = sum(i["weight_kg"] for i in titems)

    # ---- счёт
    sitems = [{"name": it["name"], "unit": it["unit"], "qty": it["qty"], "price": it["price"],
               "sum": q2(it["qty"] * it["price"])} for it in items]
    s = {"doc": "schet", "title": "Счёт на оплату", "number": f"{rng.randint(1, 999):011d}", "date": sdate,
         "supplier": sup, "buyer": dict(buy), "basis_number": znum, "basis_date": zdate, "items": sitems,
         "vat_mode": z["vat_mode"], "vat_rate": None if no_vat else VAT_RATE,
         "iik": f"KZ00TEST{rng.randint(0, 999999999999):012d}", "bik": "TESTKZKA", "bank": "АО «Тест-Банк»",
         "executor": signer[1]}

    kit = {"id": kid, "format": fmt, "transport_doc": tdoc, "z": z, "t": t, "s": s, "ex": ex,
           "kind": "clean" if kid[0] == "C" else "error" if kid[0] == "E" else "unreadable"}

    # ---- заложенные ошибки (одна главная причина; зависимые суммы пересчитываются ниже)
    err = ex.get("error")
    main = None
    if err == "bin_buyer_schet":
        b = s["buyer"]["bin"]
        pos = 7
        nd = str((int(b[pos]) + rng.randint(1, 8)) % 10)
        s["buyer"] = dict(buy, bin=b[:pos] + nd + b[pos + 1:])
        main = (1, "schet", "buyer.bin", f"БИН покупателя {s['buyer']['bin']} вместо {b}")
    elif err == "qty_more_nakl":
        t["items"][0]["qty"] = Decimal(120)
        t["items"][0]["qty_to_release"] = Decimal(120)
        t["items"][0]["sum"] = q2(t["items"][0]["qty"] * t["items"][0]["price"])
        t["items"][0]["vat"] = vat_in(t["items"][0]["sum"])
        main = (5, "nakladnaya", "items[0].qty", "Количество 120 вместо 102 по заявке (больше заявки)")
    elif err == "weight_ttn":
        t["items"][0]["weight_kg"] = Decimal(18000)
        t["weight_kg"] = Decimal(18000)
        main = (9, "ttn", "weight_kg", "Вес брутто 18 000 кг вместо 20 т по заявке")
    elif err == "line_sum_schet":
        it = s["items"][1]
        it["sum"] = q2(it["qty"] * it["price"] + it["price"] * 2)
        main = (7, "schet", "items[1].sum", f"Сумма строки {it['sum']} ≠ {it['qty']} × {it['price']}")
    elif err == "price_schet":
        it = s["items"][1]
        old = it["price"]
        it["price"] = old + Decimal(150)
        it["sum"] = q2(it["qty"] * it["price"])
        main = (6, "schet", "items[1].price", f"Цена {it['price']} вместо {old} по заявке")
    elif err == "date_nakl":
        t["date"] = zdate - timedelta(days=2)
        main = (3, "nakladnaya", "date", "Дата накладной на 2 дня раньше даты заявки")
    elif err == "basis_schet":
        wrong = znum[:-2] + znum[-1] + znum[-2] if znum[-1] != znum[-2] else znum[:-1] + str((int(znum[-1]) + 1) % 10)
        s["basis_number"] = wrong
        main = (2, "schet", "basis_number", f"Основание {wrong} вместо {znum}")
    elif err == "vat_schet":
        s["vat_rate"] = Decimal(12)
        main = (8, "schet", "vat", "НДС посчитан по 12% вместо 16%")
    elif err == "missing_item_nakl":
        t["items"] = t["items"][:2]
        main = (4, "nakladnaya", "items", "Третья позиция не отгружена по накладной, но выставлена в счёте")
    elif err == "words_schet":
        main = (10, "schet", "total_words", "Сумма прописью не совпадает с цифрами")

    # ---- проверки «проверьте»
    extra = []
    if ex.get("no_sign"):
        t["receiver_signed"] = False
        extra.append((11, t["doc"], "receiver_signature", "Нет подписи получателя"))
    if ex.get("generic"):
        t["items"][0]["name"] = GENERIC[t["doc"]]
        extra.append((12, t["doc"], "items[0].name", f"Слишком общее название: «{GENERIC[t['doc']]}»"))

    if ex.get("shuffle"):
        rng.shuffle(t["items"])
        rng.shuffle(s["items"])

    # ---- пересчёт итогов
    if tdoc == "nakladnaya":
        t["total"] = sum(i["sum"] for i in t["items"])
        t["total_vat"] = None if no_vat else sum(i["vat"] for i in t["items"])
        t["total_words"] = amount_words(t["total"])
        t["positions_words"] = POS_WORDS[len(t["items"])]
    s["total"] = sum(i["sum"] for i in s["items"])
    s["vat"] = None if no_vat else vat_in(s["total"], s["vat_rate"])
    s["total_words"] = amount_words(s["total"])
    if err == "words_schet":
        tot = int(s["total"])
        digits = list(str(tot))
        i = next(k for k in range(1, len(digits) - 1) if digits[k] != digits[k + 1])
        digits[i], digits[i + 1] = digits[i + 1], digits[i]
        s["total_words"] = amount_words(Decimal("".join(digits)) + (s["total"] - tot))

    kit["main_error"] = main
    kit["extra_checks"] = extra
    return kit


# ---------------------------------------------------------------- отрисовка
class Doc:
    """Обёртка над canvas: координаты сверху-слева, запоминание рамок полей."""

    def __init__(self, path, size):
        self.c = canvas.Canvas(str(path), pagesize=size)
        self.W, self.H = size
        self.page = 0
        self.boxes = {}

    def text(self, x, y, s, size=8, bold=False, align="l", color=(0, 0, 0), key=None):
        c = self.c
        c.setFillColorRGB(*color)
        c.setFont("B" if bold else "R", size)
        Y = self.H - y - size
        w = pdfmetrics.stringWidth(s, "B" if bold else "R", size)
        if align == "r":
            x0 = x - w
        elif align == "c":
            x0 = x - w / 2
        else:
            x0 = x
        c.drawString(x0, Y, s)
        if key:
            self.boxes[key] = (self.page, x0 - 2, y - 2, x0 + w + 2, y + size * 1.3 + 2)
        return w

    def wrap(self, x, y, w, s, size=8, bold=False, lead=1.25):
        font = "B" if bold else "R"
        words, line, lines = s.split(), "", []
        for wd in words:
            t = (line + " " + wd).strip()
            if pdfmetrics.stringWidth(t, font, size) > w and line:
                lines.append(line)
                line = wd
            else:
                line = t
        if line:
            lines.append(line)
        for i, ln in enumerate(lines):
            self.text(x, y + i * size * lead, ln, size, bold)
        return y + len(lines) * size * lead

    def line(self, x0, y0, x1, y1, width=0.5):
        self.c.setLineWidth(width)
        self.c.setStrokeColorRGB(0, 0, 0)
        self.c.line(x0, self.H - y0, x1, self.H - y1)

    def rect(self, x, y, w, h, width=0.5):
        self.c.setLineWidth(width)
        self.c.setStrokeColorRGB(0, 0, 0)
        self.c.rect(x, self.H - y - h, w, h, stroke=1, fill=0)

    def table(self, x, y, widths, header, rows, size=7.5, hsize=6.8, aligns=None, row_keys=None, hh=None):
        aligns = aligns or ["l"] * len(widths)
        # шапка
        hh = hh or 26
        cx = x
        for w, h in zip(widths, header):
            self.rect(cx, y, w, hh)
            yy = y + 3
            for part in h.split("\n"):
                self.text(cx + w / 2, yy, part, hsize, align="c")
                yy += hsize * 1.2
            cx += w
        y += hh
        for ri, r in enumerate(rows):
            # высота строки по самой длинной ячейке
            nlines = 1
            for w, v in zip(widths, r):
                nlines = max(nlines, int(pdfmetrics.stringWidth(str(v), "R", size) // (w - 6)) + 1)
            rh = 6 + nlines * size * 1.25
            cx = x
            for ci, (w, v, a) in enumerate(zip(widths, r, aligns)):
                self.rect(cx, y, w, rh)
                key = row_keys[ri][ci] if row_keys and row_keys[ri] else None
                if a == "l" and nlines > 1:
                    self.wrap(cx + 3, y + 3, w - 6, str(v), size)
                else:
                    tx = cx + 3 if a == "l" else cx + w - 3 if a == "r" else cx + w / 2
                    self.text(tx, y + 3, str(v), size, align=a, key=key)
                cx += w
            y += rh
        return y

    def watermark(self):
        c = self.c
        c.saveState()
        c.setFillColorRGB(0.55, 0.55, 0.55)
        c.setFillAlpha(0.18)
        c.setFont("B", 96)
        c.translate(self.W / 2, self.H / 2)
        c.rotate(30)
        c.drawCentredString(0, -30, "ОБРАЗЕЦ")
        c.restoreState()
        c.saveState()
        c.setStrokeColorRGB(0.75, 0.1, 0.1)
        c.setFillColorRGB(0.75, 0.1, 0.1)
        c.setLineWidth(1.2)
        c.rect(self.W - 112, self.H - 30, 92, 18, stroke=1, fill=0)
        c.setFont("B", 11)
        c.drawCentredString(self.W - 66, self.H - 25, "ОБРАЗЕЦ")
        c.restoreState()

    def signature(self, x, y, rng, w=60):
        c = self.c
        c.saveState()
        c.setStrokeColorRGB(0.08, 0.15, 0.55)
        c.setLineWidth(0.9)
        p = c.beginPath()
        px, py = x, self.H - y
        p.moveTo(px, py)
        for _ in range(4):
            nx = px + w / 4
            p.curveTo(px + rng.uniform(2, 10), py + rng.uniform(4, 12), nx - rng.uniform(2, 10),
                      py - rng.uniform(4, 12), nx, py + rng.uniform(-3, 3))
            px = nx
        c.drawPath(p, stroke=1, fill=0)
        c.restoreState()

    def blot(self, box, rng):
        """Пятно поверх поля (для U01)."""
        _, x0, y0, x1, y1 = box
        c = self.c
        c.saveState()
        c.setFillColorRGB(0.28, 0.18, 0.1)
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        rw, rh = (x1 - x0) / 2 + 3, (y1 - y0) / 2 + 0.5
        for _ in range(10):
            dx, dy = rng.uniform(-rw * 0.7, rw * 0.7), rng.uniform(-rh * 0.2, rh * 0.2)
            r = rng.uniform(rh * 0.6, rh * 0.95)
            c.circle(cx + dx, self.H - (cy + dy), r, stroke=0, fill=1)
        c.ellipse(cx - rw, self.H - cy - rh, cx + rw, self.H - cy + rh, stroke=0, fill=1)
        c.restoreState()

    def next_page(self):
        self.c.showPage()
        self.page += 1

    def save(self):
        self.c.showPage()
        self.c.save()


def party_line(p, reversed_name=False, bin_spaces=False):
    name = f"«{p['name']}» {p['form']}" if reversed_name else f"{p['form']} «{p['name']}»"
    b = " ".join(p["bin"][i:i + 3] for i in range(0, 12, 3)) if bin_spaces else p["bin"]
    return name, b


def draw_zayavka(path, kit, rng):
    z = kit["z"]
    d = Doc(path, A4)
    d.watermark()
    x = 40
    d.text(x, 40, "Тапсырыс / Заявка", 9)
    d.text(d.W / 2, 62, f"ЗАЯВКА НА ПОСТАВКУ ТОВАРА № {z['number']} от {d_num(z['date'])}", 12, True, "c")
    y = 95
    for label, p in (("Покупатель:", z["buyer"]), ("Поставщик:", z["supplier"])):
        name, b = party_line(p)
        d.text(x, y, label, 9, True)
        d.text(x + 80, y, f"{name}, БИН {b}", 9)
        d.text(x + 80, y + 13, p["address"], 8)
        y += 34
    d.text(x, y, "Адрес доставки:", 9, True)
    d.text(x + 100, y, z["delivery_address"], 9)
    y += 16
    d.text(x, y, "Желаемая дата поставки:", 9, True)
    d.text(x + 150, y, d_num(z["date"] + timedelta(days=3)), 9)
    y += 24
    has_price = z["items"][0]["price"] is not None
    vat_word = "без НДС" if z["vat_mode"] == "без НДС" else "с НДС"
    if has_price:
        widths = [24, 225, 50, 50, 83, 83]
        header = ["№", "Наименование товара", "Ед.", "Кол-во", f"Цена {vat_word}, ₸", f"Сумма {vat_word}, ₸"]
        rows = [[i + 1, it["name"], it["unit"], qty_str(it["qty"]), money(it["price"]), money(it["sum"])]
                for i, it in enumerate(z["items"])]
        aligns = ["c", "l", "c", "r", "r", "r"]
    else:
        widths = [24, 325, 70, 96]
        header = ["№", "Наименование товара", "Ед.", "Кол-во"]
        rows = [[i + 1, it["name"], it["unit"], qty_str(it["qty"])] for i, it in enumerate(z["items"])]
        aligns = ["c", "l", "c", "r"]
    y = d.table(x, y, widths, header, rows, size=8.5, aligns=aligns, hh=20)
    y += 12
    if has_price:
        d.text(x + sum(widths), y, f"Итого: {money(z['total'])} ₸", 10, True, "r")
        y += 15
        d.text(x + sum(widths), y, "Цены без НДС" if z["vat_mode"] == "без НДС" else "Цены включают НДС 16%", 8,
               align="r")
        y += 18
    else:
        d.text(x, y, "Цены согласно действующему прайс-листу поставщика.", 8.5)
        y += 20
    wkg = z["weight_kg"]
    wtxt = f"{qty_str(wkg / 1000)} т" if z["weight_display"] == "t" else f"{money(wkg).split(',')[0]} кг"
    d.text(x, y, f"Общий вес брутто: {wtxt}", 9.5, True)
    y += 40
    d.text(x, y, "Заявку составил:", 9)
    d.signature(x + 110, y + 8, rng)
    d.text(x + 190, y, f"/ {z['contact']} /", 9)
    d.text(x, y + 30, "Өтінімді растаңыз / Просим подтвердить заявку.", 8)
    d.save()
    return d.boxes


def draw_nakladnaya(path, kit, rng):
    t = kit["t"]
    W = landscape(A4)
    d = Doc(path, W)
    d.watermark()
    x = 30
    for i, s in enumerate(["Приложение 26", "к приказу Министра финансов", "Республики Казахстан",
                           "от 20 декабря 2012 года № 562"]):
        d.text(d.W - 30, 36 + i * 10, s, 7, align="r")
    d.text(d.W - 30, 82, "Форма З-2", 8, True, "r")
    sup_name, sup_bin = party_line(t["supplier"])
    buy_name, buy_bin = party_line(t["buyer"])
    d.text(x, 94, "Организация (индивидуальный", 7.5)
    d.text(x, 104, "предприниматель)", 7.5)
    d.text(x + 150, 98, f"{sup_name}, {t['supplier']['address']}", 8.5, True)
    d.line(x + 148, 110, d.W - 190, 110)
    d.text(d.W - 180, 100, "ИИН/БИН", 7.5)
    d.rect(d.W - 130, 96, 100, 16)
    d.text(d.W - 80, 100, sup_bin, 8.5, align="c")
    d.rect(d.W - 230, 122, 100, 26)
    d.rect(d.W - 130, 122, 100, 26)
    d.text(d.W - 180, 124, "Номер документа", 7, align="c")
    d.text(d.W - 80, 124, "Дата составления", 7, align="c")
    d.text(d.W - 180, 136, t["number"], 8.5, align="c")
    d.text(d.W - 80, 136, d_num(t["date"]), 8.5, align="c", key="nakladnaya.date")
    d.text(d.W / 2 - 60, 160, "НАКЛАДНАЯ НА ОТПУСК ЗАПАСОВ НА СТОРОНУ", 11, True, "c")
    heads = ["Организация (индивидуальный\nпредприниматель) — отправитель",
             "Организация (индивидуальный\nпредприниматель) — получатель",
             "Ответственный за поставку\n(Ф.И.О.)", "Транспортная\nорганизация",
             "Товарно-транспортная накладная\n(номер, дата)"]
    ws = [170, 170, 150, 120, 172]
    vals = [f"{sup_name}\nБИН: {sup_bin}", f"{buy_name}\nБИН: {buy_bin}", t["responsible"], "", ""]
    cx, y = x, 180
    for w, h, v in zip(ws, heads, vals):
        d.rect(cx, y, w, 22)
        d.rect(cx, y + 22, w, 28)
        for k, part in enumerate(h.split("\n")):
            d.text(cx + w / 2, y + 3 + k * 8, part, 6.5, align="c")
        for k, part in enumerate(v.split("\n")):
            d.text(cx + w / 2, y + 26 + k * 11, part, 8, align="c")
        cx += w
    y = 240
    no_vat = t["vat_mode"] == "без НДС"
    widths = [34, 216, 58, 52, 62, 62, 92, 98, 108]
    header = ["Номер\nпо\nпорядку", "Наименование, характеристика", "Номенкла-\nтурный\nномер", "Единица\nизмерения",
              "Количество\nподлежит\nотпуску", "Количество\nотпущено", "Цена за единицу,\nв KZT",
              "Сумма с НДС,\nв KZT", "Сумма НДС,\nв KZT"]
    rows, keys = [], []
    for i, it in enumerate(t["items"]):
        rows.append([i + 1, it["name"], it["nomenclature"], it["unit"], qty_str(it["qty_to_release"]),
                     qty_str(it["qty"]), money(it["price"]), money(it["sum"]),
                     "Без НДС" if no_vat else money(it["vat"])])
        keys.append(None)
    rows.append(["", "", "", "", "Итого", "x", "x", money(t["total"]),
                 "Без НДС" if no_vat else money(t["total_vat"])])
    keys.append([None] * 7 + ["nakladnaya.total", None])
    y = d.table(x, y, widths, header, rows, size=8, aligns=["c", "l", "c", "c", "r", "r", "r", "r", "r"],
                row_keys=keys, hh=30)
    y += 12
    d.text(x, y, f"Всего отпущено количество запасов (прописью): {t['positions_words']}", 8)
    y += 13
    d.text(x, y, f"на сумму (прописью), в KZT: {t['total_words']}", 8)
    y += 28
    # подписи
    d.text(x, y, "Отпуск разрешил", 8)
    d.line(x + 80, y + 10, x + 150, y + 10)
    d.line(x + 160, y + 10, x + 230, y + 10)
    d.signature(x + 165, y + 6, rng)
    d.line(x + 240, y + 10, x + 340, y + 10)
    d.text(x + 245, y, t["released_by"], 8)
    d.text(x + 95, y + 12, "должность", 6)
    d.text(x + 180, y + 12, "подпись", 6)
    d.text(x + 255, y + 12, "расшифровка подписи", 6)
    d.text(x + 420, y, "По доверенности №_______ от «___»__________ 20__ года", 8)
    d.text(x + 420, y + 14, "выданной", 8)
    y += 36
    d.text(x, y, "Главный бухгалтер", 8)
    d.text(x + 160, y, "Не предусмотрен", 8)
    d.text(x, y + 18, "М.П.", 8)
    rx = x + 420
    d.text(rx, y + 4, "Запасы получил", 8)
    d.line(rx + 80, y + 14, rx + 160, y + 14)
    d.line(rx + 170, y + 14, rx + 300, y + 14)
    if t["receiver_signed"]:
        d.signature(rx + 90, y + 10, rng)
        d.text(rx + 175, y + 4, t["receiver_name"], 8)
    d.text(rx + 105, y + 16, "подпись", 6)
    d.text(rx + 200, y + 16, "расшифровка подписи", 6)
    y += 40
    d.text(x, y, "Отпустил", 8)
    d.line(x + 80, y + 10, x + 150, y + 10)
    d.signature(x + 85, y + 6, rng)
    d.line(x + 160, y + 10, x + 260, y + 10)
    d.text(x + 165, y, t["released_by"], 8)
    d.save()
    return d.boxes


def draw_ttn(path, kit, rng):
    t = kit["t"]
    bs = kit["ex"].get("bin_spaces", False)
    d = Doc(path, landscape(A4))
    d.watermark()
    x = 30
    d.text(x, 36, "Тауар-көлік жүкқұжаты", 8)
    d.text(d.W / 2, 50, f"ТОВАРНО-ТРАНСПОРТНАЯ НАКЛАДНАЯ № {t['number']}", 12, True, "c")
    d.text(d.W / 2, 66, f"от {d_num(t['date'])}", 10, align="c", key="ttn.date")
    y = 90
    rows = [("Грузоотправитель:", t["shipper"]), ("Грузополучатель:", t["consignee"]), ("Перевозчик:", t["carrier"])]
    for label, p in rows:
        name, b = party_line(p, bin_spaces=bs)
        d.text(x, y, label, 8.5, True)
        d.text(x + 105, y, f"{name}, БИН {b}, {p['address']}", 8.5)
        y += 15
    d.text(x, y, "Автомобиль:", 8.5, True)
    d.text(x + 105, y, f"гос. номер {t['vehicle']}", 8.5)
    d.text(x + 330, y, "Водитель:", 8.5, True)
    d.text(x + 390, y, t["driver"], 8.5)
    y += 15
    d.text(x, y, "Пункт погрузки:", 8.5, True)
    d.text(x + 105, y, t["load_point"], 8.5)
    y += 15
    d.text(x, y, "Пункт разгрузки:", 8.5, True)
    d.text(x + 105, y, t["unload_point"], 8.5)
    y += 15
    d.text(x, y, "Основание:", 8.5, True)
    d.text(x + 105, y, f"Заявка № {t['basis_number']} от {d_num(t['basis_date'])}", 8.5, key="ttn.basis_number")
    y += 24
    widths = [30, 330, 70, 80, 80, 120]
    header = ["№", "Наименование груза", "Ед. изм.", "Кол-во", "Кол-во мест", "Масса брутто, кг"]
    rows = [[i + 1, it["name"], it["unit"], qty_str(it["qty"]), it["places"], money(it["weight_kg"]).split(",")[0]]
            for i, it in enumerate(t["items"])]
    rows.append(["", "Итого", "", "", sum(it["places"] for it in t["items"]), money(t["weight_kg"]).split(",")[0]])
    y = d.table(x, y, widths, header, rows, size=8.5, aligns=["c", "l", "c", "r", "r", "r"], hh=20)
    y += 30
    d.text(x, y, "Груз сдал:", 8.5)
    d.signature(x + 70, y + 8, rng)
    d.text(x + 150, y, f"/ {kit['s']['executor']} /", 8.5)
    d.text(x + 300, y, "Груз принял к перевозке:", 8.5)
    d.signature(x + 420, y + 8, rng)
    d.text(x + 500, y, f"/ {t['driver']} /", 8.5)
    y += 32
    d.text(x, y, "Груз получил (грузополучатель):", 8.5)
    d.line(x + 165, y + 11, x + 250, y + 11)
    if t["receiver_signed"]:
        d.signature(x + 170, y + 8, rng)
        d.text(x + 260, y, f"/ {t['receiver_name']} /", 8.5)
    else:
        d.text(x + 260, y, "/ ______________ /", 8.5)
    d.text(x + 175, y + 13, "подпись", 6)
    d.save()
    return d.boxes


def draw_schet(path, kit, rng):
    s = kit["s"]
    ex = kit["ex"]
    style = ex.get("schet_money", "dot")
    d = Doc(path, A4)
    d.watermark()
    x, R = 34, A4[0] - 34
    d.wrap(x + 60, 40, R - x - 60, "Внимание! Оплата данного счета означает согласие с условиями поставки товара. "
           "Уведомление об оплате обязательно, в противном случае не гарантируется наличие товара на складе. "
           "Товар отпускается по факту прихода денег на р/с Поставщика, самовывозом, при наличии доверенности "
           "и документов, удостоверяющих личность.", 7)
    y = 92
    d.text(x, y, "Образец платежного поручения", 8.5, True)
    y += 14
    sup_name, sup_bin = party_line(s["supplier"], bin_spaces=ex.get("bin_spaces", False))
    d.rect(x, y, 300, 40)
    d.rect(x + 300, y, 150, 40)
    d.rect(x + 450, y, R - x - 450, 40)
    d.text(x + 3, y + 3, "Бенефициар:", 7.5, True)
    d.text(x + 3, y + 15, sup_name, 8)
    d.text(x + 3, y + 27, f"БИН: {sup_bin}", 8)
    d.text(x + 303, y + 3, "ИИК", 7.5, True)
    d.text(x + 303, y + 17, s["iik"], 7.5)
    d.text(x + 453, y + 3, "Кбе", 7.5, True)
    d.text(x + 453, y + 17, "17", 8)
    y += 40
    d.rect(x, y, 300, 28)
    d.rect(x + 300, y, 150, 28)
    d.rect(x + 450, y, R - x - 450, 28)
    d.text(x + 3, y + 3, "Банк бенефициара:", 7.5, True)
    d.text(x + 3, y + 15, s["bank"], 8)
    d.text(x + 303, y + 3, "БИК", 7.5, True)
    d.text(x + 303, y + 15, s["bik"], 8)
    d.text(x + 453, y + 3, "КНП", 7.5, True)
    d.text(x + 453, y + 15, "710", 8)
    y += 46
    d.text(x, y, f"Счет на оплату № {s['number']} от {d_words(s['date'])}", 13, True)
    y += 20
    d.line(x, y, R, y, 1.5)
    y += 10
    rev = ex.get("schet_name_reversed", False)
    for label, p, key in (("Поставщик:", s["supplier"], "s"), ("Покупатель:", s["buyer"], "b")):
        nm, b = party_line(p, reversed_name=rev, bin_spaces=ex.get("bin_spaces", False))
        d.text(x, y, label, 8.5)
        y = d.wrap(x + 70, y, R - x - 70, f"БИН / ИИН {b}, {nm}, {p['address']}", 8.5, True) + 6
    d.text(x, y, "Договор:", 8.5)
    w = d.text(x + 70, y, "Заявка № ", 8.5, True)
    bw = d.text(x + 70 + w, y, s["basis_number"], 8.5, True, key="schet.basis_number")
    d.text(x + 70 + w + bw, y, f" от {d_num(s['basis_date'])}", 8.5, True)
    y += 22
    widths = [24, 260, 52, 50, 70, R - x - 456]
    header = ["№", "Наименование", "Кол-во", "Ед.", "Цена, ₸", "Сумма, ₸"]
    rows = [[i + 1, it["name"], qty_str(it["qty"]), it["unit"], money(it["price"], style), money(it["sum"], style)]
            for i, it in enumerate(s["items"])]
    y = d.table(x, y, widths, header, rows, size=8.5, aligns=["c", "l", "r", "c", "r", "r"], hh=16)
    if ex.get("schet_two_pages"):
        d.text(d.W / 2, d.H - 30, "Страница 1 из 2", 7, align="c")
        d.next_page()
        d.watermark()
        y = 50
        d.text(x, y, f"Счет на оплату № {s['number']} от {d_words(s['date'])} (продолжение)", 9)
        y += 24
    y += 8
    d.text(R - 110, y, "Итого:", 9, True, "r")
    d.text(R, y, money(s["total"], style), 9, True, "r", key="schet.total")
    y += 14
    no_vat = s["vat_mode"] == "без НДС"
    vat_label = "В том числе НДС:" if s["vat_rate"] in (None, VAT_RATE) else f"В том числе НДС {s['vat_rate']}%:"
    d.text(R - 110, y, vat_label, 9, True, "r")
    d.text(R, y, "Без НДС" if no_vat else money(s["vat"], style), 9, True, "r", key="schet.vat")
    y += 20
    d.text(x, y, f"Всего наименований {len(s['items'])}, на сумму ", 8.5)
    ww = pdfmetrics.stringWidth(f"Всего наименований {len(s['items'])}, на сумму ", "R", 8.5)
    d.text(x + ww, y, money(s["total"], style), 8.5, key="schet.total_line")
    ww2 = pdfmetrics.stringWidth(money(s["total"], style), "R", 8.5)
    d.text(x + ww + ww2 + 3, y, "KZT", 8.5)
    y += 14
    d.text(x, y, f"Всего к оплате: {s['total_words']}", 9, True)
    y += 16
    d.line(x, y, R, y, 1.5)
    y += 22
    d.text(x, y, "Исполнитель", 9, True)
    d.line(x + 70, y + 11, x + 200, y + 11)
    d.signature(x + 80, y + 8, rng)
    d.text(x + 210, y, f"/{s['executor']}/", 9)
    if ex.get("schet_two_pages"):
        d.text(d.W / 2, d.H - 30, "Страница 2 из 2", 7, align="c")
    if ex.get("unreadable") == "schet_total":
        d.blot(d.boxes["schet.total"], rng)
        d.blot(d.boxes["schet.total_line"], rng)
    d.save()
    return d.boxes


# ---------------------------------------------------------------- растр: скан и фото
def rasterize(pdf, dpi, gray):
    tmp = Path(tempfile.mkdtemp())
    args = ["pdftoppm", "-r", str(dpi), "-png"] + (["-gray"] if gray else []) + [str(pdf), str(tmp / "p")]
    subprocess.run(args, check=True)
    pages = [Image.open(p).convert("L" if gray else "RGB") for p in sorted(tmp.glob("p*.png"))]
    shutil.rmtree(tmp)
    return pages


def blur_box(img, box, dpi, radius):
    _, x0, y0, x1, y1 = box
    k = dpi / 72
    b = tuple(int(v) for v in (x0 * k - 4, y0 * k - 4, x1 * k + 4, y1 * k + 4))
    region = img.crop(b).filter(ImageFilter.GaussianBlur(radius))
    img.paste(region, b)
    return img


def to_scan(pages, rng):
    out = []
    for im in pages:
        im = im.rotate(rng.uniform(-1.2, 1.2), resample=Image.BICUBIC, expand=False, fillcolor=255)
        noise = Image.effect_noise(im.size, 18)
        im = ImageChops.add(im, noise, scale=1.0, offset=-128)
        im = im.filter(ImageFilter.GaussianBlur(0.6))
        im = ImageEnhance.Contrast(im).enhance(1.25)
        im = ImageEnhance.Brightness(im).enhance(0.97)
        out.append(im)
    return out


def to_photo(im, rng):
    w, h = im.size
    pad = int(0.08 * w)
    bg = Image.new("RGB", (w + 2 * pad, h + 2 * pad), (118, 92, 70))
    # текстура стола
    grain = Image.effect_noise(bg.size, 22).convert("RGB")
    bg = ImageChops.add(bg, grain, scale=1.0, offset=-128)
    doc = im.rotate(rng.uniform(-3, 3), resample=Image.BICUBIC, expand=True, fillcolor=(118, 92, 70))
    bg.paste(doc, (pad + (w - doc.size[0]) // 2 + rng.randint(-10, 10), pad + (h - doc.size[1]) // 2 + rng.randint(-10, 10)))
    W, H = bg.size
    j = lambda: rng.randint(0, int(0.04 * W))  # noqa: E731
    quad = (j(), j(), j(), H - j(), W - j(), H - j(), W - j(), j())
    bg = bg.transform((W, H), Image.QUAD, quad, resample=Image.BICUBIC)
    # тень и неровный свет
    grad = Image.linear_gradient("L").rotate(rng.choice([0, 90, 180, 270])).resize((W, H))
    shade = grad.point(lambda v: 150 + int(v * 105 / 255))
    bg = ImageChops.multiply(bg, Image.merge("RGB", [shade] * 3))
    bg = ImageEnhance.Color(bg).enhance(0.9)
    r, g, b = bg.split()
    bg = Image.merge("RGB", (r.point(lambda v: min(255, v + 6)), g, b.point(lambda v: max(0, v - 8))))
    bg = bg.filter(ImageFilter.GaussianBlur(0.7))
    return bg.resize((int(W * 0.75), int(H * 0.75)), Image.LANCZOS)


# ---------------------------------------------------------------- ключ ответов
def jv(v):
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, dict):
        return {k: jv(x) for k, x in v.items()}
    if isinstance(v, list):
        return [jv(x) for x in v]
    return v


def party_key(p):
    return {"name": f"{p['form']} «{p['name']}»", "bin": p["bin"], "address": p["address"]}


def doc_key(doc, kit):
    d = dict(doc)
    for k in ("supplier", "buyer", "shipper", "consignee", "carrier"):
        if k in d:
            d[k] = party_key(d[k])
    return jv(d)


def field_statuses(kit, docs):
    """Ожидаемый статус чтения каждого поля: прочитано / нет в документе / не удалось прочитать."""
    out = []
    unread = {"schet_total": ("schet", "total"), "schet_basis": ("schet", "basis_number")}.get(kit["ex"].get("unreadable"))

    def walk(doc, prefix, v):
        if isinstance(v, dict) and not {"bin", "name"} <= set(v):
            for k, x in v.items():
                walk(doc, f"{prefix}.{k}" if prefix else k, x)
        elif isinstance(v, list):
            for i, x in enumerate(v):
                walk(doc, f"{prefix}[{i}]", x)
        elif isinstance(v, dict):
            for k in ("name", "bin"):
                walk(doc, f"{prefix}.{k}", v[k])
        else:
            if prefix in ("doc", "title", "receiver_name", "released_by", "contact", "responsible", "executor",
                          "weight_display", "iik", "bik", "bank", "vehicle", "driver", "load_point", "unload_point",
                          "delivery_address", "positions_words") or prefix.endswith(".nomenclature") \
                    or prefix.endswith(".unit_weight"):
                return
            st = "прочитано"
            if v is None:
                st = "нет в документе"
            if unread and (doc, prefix) == unread:
                st = "не удалось прочитать"
            out.append({"doc": doc, "field": prefix, "status": st})

    for name, d in docs.items():
        walk(name, "", d)
    return out


def expected_rules(kit):
    st = {r: "совпало" for r in RULES}
    if kit["transport_doc"] == "nakladnaya":
        st[9] = "нет в документе"
    if kit["ex"].get("zayavka_no_prices"):
        st[6] = "нет в документе"
    if kit["main_error"]:
        st[kit["main_error"][0]] = "не совпало"
    for r, *_ in kit["extra_checks"]:
        st[r] = "проверьте"
    u = kit["ex"].get("unreadable")
    if u == "schet_total":
        st[8] = st[10] = "не удалось прочитать"
    if u == "schet_basis":
        st[2] = "не удалось прочитать"
    return {str(r): {"rule": RULES[r], "status": s} for r, s in st.items()}


TRAPS = {
    "C01": "нет, базовый случай", "C02": "числа «1 250 000,00» и «1250000»", "C03": "вес 20 т и 20 000 кг",
    "C04": "дата «05.01.2027» и «5 января 2027 г.»", "C05": "ТОО «Тест-…» и «Тест-…» ТОО",
    "C06": "позиции в разном порядке", "C07": "БИН с пробелами", "C08": "все документы в один день",
    "C09": "НДС строк округлён до тенге, расхождение с НДС от итога 0,3–1 ₸",
    "C10": "счёт на двух страницах, итог на второй", "C11": "поставщик без НДС", "C12": "в заявке нет цен",
}


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent / "kits"))
    args = ap.parse_args()
    out = Path(args.out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    key = {"generator": "make_kits.py", "seed": SEED, "rules": {str(k): v for k, v in RULES.items()},
           "status_values": ["совпало", "не совпало", "проверьте", "нет в документе", "не удалось прочитать"],
           "note": "Суммы в счёте и накладной с НДС; НДС = сумма × 16/116. Заявка и ТТН — условная форма.",
           "kits": []}
    for idx, spec in enumerate(SPECS):
        kit = build_kit(idx, spec)
        kid = kit["id"]
        rng = random.Random(SEED * 1000 + idx)
        kdir = out / kid
        kdir.mkdir()
        tmp = Path(tempfile.mkdtemp())
        tname = "nakladnaya" if kit["transport_doc"] == "nakladnaya" else "ttn"
        pdfs = {"zayavka": tmp / "zayavka.pdf", tname: tmp / f"{tname}.pdf", "schet": tmp / "schet.pdf"}
        boxes = {}
        boxes["zayavka"] = draw_zayavka(pdfs["zayavka"], kit, rng)
        boxes[tname] = (draw_nakladnaya if tname == "nakladnaya" else draw_ttn)(pdfs[tname], kit, rng)
        boxes["schet"] = draw_schet(pdfs["schet"], kit, rng)
        files = {}
        for name, pdf in pdfs.items():
            if kit["format"] == "pdf":
                dst = kdir / f"{name}.pdf"
                shutil.copy(pdf, dst)
                files[name] = [dst.name]
            elif kit["format"] == "scan":
                pages = rasterize(pdf, 150, gray=True)
                if name == "schet" and kit["ex"].get("unreadable") == "schet_basis":
                    pages[boxes["schet"]["schet.basis_number"][0]] = blur_box(
                        pages[boxes["schet"]["schet.basis_number"][0]], boxes["schet"]["schet.basis_number"], 150, 5)
                pages = to_scan(pages, rng)
                dst = kdir / f"{name}.pdf"
                pages[0].save(dst, save_all=True, append_images=pages[1:], resolution=150)
                files[name] = [dst.name]
            else:
                pages = rasterize(pdf, 150, gray=False)
                files[name] = []
                for i, p in enumerate(pages):
                    dst = kdir / (f"{name}.jpg" if len(pages) == 1 else f"{name}_{i + 1}.jpg")
                    to_photo(p, rng).save(dst, quality=82)
                    files[name].append(dst.name)
        shutil.rmtree(tmp)

        docs = {"zayavka": doc_key(kit["z"], kit), tname: doc_key(kit["t"], kit), "schet": doc_key(kit["s"], kit)}
        for dname in docs:
            docs[dname].pop("doc", None)
        entry = {
            "id": kid, "kind": kit["kind"], "format": kit["format"], "transport_doc": tname,
            "files": files,
            "trap": TRAPS.get(kid),
            "main_error": None if not kit["main_error"] else dict(zip(("rule", "doc", "field", "description"),
                                                                      kit["main_error"]), status="не совпало"),
            "extra_checks": [dict(zip(("rule", "doc", "field", "description"), e), status="проверьте")
                             for e in kit["extra_checks"]],
            "unreadable": {"schet_total": [{"doc": "schet", "field": "total",
                                            "note": "пятно закрывает «Итого» и «на сумму … KZT»; по прописи не угадывать"}],
                           "schet_basis": [{"doc": "schet", "field": "basis_number"}]}.get(kit["ex"].get("unreadable"), []),
            "expected_rules": expected_rules(kit),
            "documents": docs,
            "field_status": field_statuses(kit, docs),
        }
        key["kits"].append(entry)
        print(f"{kid}: {kit['format']:5} {tname:10} {', '.join(sum(files.values(), []))}")
    (out / "answer_key.json").write_text(json.dumps(key, ensure_ascii=False, indent=1), encoding="utf-8")
    print("answer_key.json:", len(key["kits"]), "комплектов")


if __name__ == "__main__":
    main()
