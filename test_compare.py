#!/usr/bin/env python3
"""Тесты сверки без нейросети.

1. Все 24 комплекта: чтение берётся из answer_key.json (key_readings.py), сверка compare.py.
   Проверяется: статус каждого правила = expected_rules; итог; у ошибочных ровно одна главная
   причина и она совпадает с main_error; «проверьте» только по extra_checks; у нечитаемых поле помечено.
2. Граничные случаи: вес ±0,5 %, округление 1 тенге, без НДС, заявка без цен, разный БИН при одинаковом
   названии, казахские буквы в названии, количество меньше/больше, нечитаемое поле, зависимые ошибки.

Запуск: python test_compare.py
"""
import copy
import json
import sys
from decimal import Decimal
from pathlib import Path

import compare as C
from key_readings import kit_readings, money

ROOT = Path(__file__).resolve().parent
KEY = json.loads((ROOT / "kits" / "answer_key.json").read_text(encoding="utf-8"))
KITS = {k["id"]: k for k in KEY["kits"]}
FAILS = []


def check(cond, msg):
    if not cond:
        FAILS.append(msg)
    return cond


def setv(doc, path, value, status="прочитано"):
    f = C._field(doc, path)
    f["value"], f["status"] = value, status


def top(res, status=None):
    return [p for p in res["problems"] if status is None or p["status"] == status]


# ------------------------------------------------------------------ 1. 24 комплекта
def test_kits():
    print(f"{'комплект':8} {'вид':10} {'итог':18} {'главные причины':28} {'проверьте':12} результат")
    for kit in KEY["kits"]:
        n0 = len(FAILS)
        res = C.compare(kit_readings(kit))
        kid = kit["id"]
        for r, e in kit["expected_rules"].items():
            got = res["rules"][int(r)]
            check(got == e["status"], f"{kid}: правило {r} «{got}», в ключе «{e['status']}»")
        bad = top(res, C.BAD)
        chk = top(res, C.CHECK)
        unr = top(res, C.UNREAD)
        if kit["kind"] == "clean":
            check(res["verdict"] == C.VERDICT_OK, f"{kid}: итог «{res['verdict']}»")
            check(not res["problems"], f"{kid}: лишние проблемы {[p['what'] for p in res['problems']]}")
        elif kit["kind"] == "error":
            me = kit["main_error"]
            check(res["verdict"] == C.VERDICT_BAD, f"{kid}: итог «{res['verdict']}»")
            check(len(bad) == 1 and bad[0]["rule"] == me["rule"],
                  f"{kid}: главные причины {[(p['rule'], p['what']) for p in bad]}, ожидалось правило {me['rule']}")
            check(sorted(p["rule"] for p in chk) == sorted(e["rule"] for e in kit["extra_checks"]),
                  f"{kid}: «проверьте» {[p['what'] for p in chk]}")
            check(not unr, f"{kid}: лишние «не удалось прочитать»")
        else:
            check(res["verdict"] == C.VERDICT_CHECK, f"{kid}: итог «{res['verdict']}»")
            check(not bad, f"{kid}: «не совпало» в нечитаемом комплекте: {[p['what'] for p in bad]}")
            want = {("schet" if u["doc"] == "schet" else "transport", u["field"]) for u in kit["unreadable"]}
            got = {tuple(f) for p in unr for f in p["fields"]}
            check(want <= got, f"{kid}: не помечено нечитаемым {want - got}")
        causes = "; ".join(f"{p['rule']}:{p['what'][:22]}" for p in bad) or "-"
        print(f"{kid:8} {kit['kind']:10} {res['verdict']:18} {causes[:28]:28} "
              f"{','.join(str(p['rule']) for p in chk) or '-':12} {'OK' if len(FAILS) == n0 else 'ОШИБКА'}")
        for f in FAILS[n0:]:
            print("    -", f)


# ------------------------------------------------------------------ 2. граничные случаи
def valid_bin_like(b):
    """Другой БИН с верной контрольной цифрой."""
    for d in range(10):
        cand = b[:6] + str((int(b[6]) + 1 + d) % 10) + b[7:11]
        for last in "0123456789":
            if C.bin_ok(cand + last) and cand + last != b:
                return cand + last
    raise RuntimeError


def run(name, docs, verdict=None, rule=None, status=None, top_bad=None, note_has=None):
    res = C.compare(docs)
    ok = True
    if verdict:
        ok &= check(res["verdict"] == verdict, f"[{name}] итог «{res['verdict']}», нужно «{verdict}»")
    if rule is not None:
        ok &= check(res["rules"][rule] == status, f"[{name}] правило {rule} «{res['rules'][rule]}», нужно «{status}»")
    if top_bad is not None:
        n = len(top(res, C.BAD))
        ok &= check(n == top_bad, f"[{name}] главных причин {n}, нужно {top_bad}: "
                                  f"{[p['what'] for p in top(res, C.BAD)]}")
    if note_has:
        notes = " ".join(c["note"] for c in res["checks"])
        ok &= check(note_has in notes, f"[{name}] нет пометки «{note_has}»")
    print(f"  {'OK' if ok else 'ОШИБКА':7} {name}")
    return res


def test_edges():
    print("\nГраничные случаи:")
    c03 = kit_readings(KITS["C03"])  # ТТН, вес 20 т в заявке
    for w, exp in (("20 100 кг", C.OK), ("19 900 кг", C.OK), ("20 101 кг", C.BAD), ("19 899 кг", C.BAD),
                   ("20,1 т", C.OK)):
        d = copy.deepcopy(c03)
        setv(d["transport"], "weight_total", w)
        run(f"вес 20 т против {w}: {exp}", d, rule=9, status=exp)

    c01 = kit_readings(KITS["C01"])
    s_total = C.S.norm_number(c01["schet"]["total"]["value"])
    vat = C.vat_from_total(s_total).quantize(Decimal("0.01"))
    for delta, exp in ((Decimal("1.00"), C.OK), (Decimal("-1.00"), C.OK), (Decimal("1.01"), C.BAD)):
        d = copy.deepcopy(c01)
        setv(d["schet"], "total_vat", money(vat + delta))
        run(f"НДС счёта отличается на {delta} ₸: {exp}", d, rule=8, status=exp)
    q = C.S.norm_number(c01["schet"]["items"][0]["sum"]["value"])
    for delta, exp in ((Decimal("1.00"), C.OK), (Decimal("1.01"), C.BAD)):
        d = copy.deepcopy(c01)
        setv(d["schet"], "items[0].sum", money(q + delta))
        setv(d["schet"], "total", money(C.S.norm_number(d["schet"]["total"]["value"]) + delta))
        run(f"сумма строки отличается на {delta} ₸: {exp}", d, rule=7, status=exp)

    run("C11 поставщик без НДС: можно отправлять", kit_readings(KITS["C11"]), C.VERDICT_OK, 8, C.OK)
    d = copy.deepcopy(c01)
    setv(d["schet"], "total_vat", "Без НДС")
    run("счёт «Без НДС» — НДС не проверяется, не ошибка", d, rule=8, status=C.OK)
    run("C12 заявка без цен: цена «нет в документе», итог можно отправлять", kit_readings(KITS["C12"]),
        C.VERDICT_OK, 6, C.ABSENT)

    d = copy.deepcopy(c01)
    b = C.S.norm_bin(d["schet"]["buyer_bin"]["value"])
    setv(d["schet"], "buyer_bin", valid_bin_like(b))
    run("разный БИН при одинаковом названии: не совпало", d, C.VERDICT_BAD, 1, C.BAD, top_bad=1)
    d = copy.deepcopy(c01)
    setv(d["schet"], "buyer_bin", b[:11] + str((int(b[11]) + 1) % 10))
    run("неверная контрольная цифра БИН: одна причина", d, C.VERDICT_BAD, 1, C.BAD, top_bad=1)

    e02 = kit_readings(KITS["E02"])  # покупатель «Тест-Тамақ»
    d = copy.deepcopy(e02)
    setv(d["transport"], "buyer_name", "ТОО «Тест-Тамак»")
    setv(d["schet"], "buyer_name", "ТОО «Тест-Тамак»")
    run("«Тест-Тамақ» и «Тест-Тамак»: совпало, пометка «отличается буква»", d, rule=1, status=C.OK,
        note_has="отличается буква")
    d = copy.deepcopy(c01)
    setv(d["schet"], "buyer_name", "ТОО «Тест-Другая»")
    run("название отличается не только буквой, БИН тот же: проверьте", d, C.VERDICT_CHECK, 1, C.CHECK)
    d = copy.deepcopy(c01)
    setv(d["zayavka"], "number", "ҚЗ-00611")
    setv(d["schet"], "basis_number", "КЗ-00611")
    run("в номерах замены қ=к нет: ҚЗ-00611 ≠ КЗ-00611", d, rule=2, status=C.BAD)

    d = copy.deepcopy(c01)
    zq = C.S.norm_number(d["zayavka"]["items"][0]["qty"]["value"])
    _set_qty(d["transport"], 0, zq - 1)
    run("количество в накладной меньше заявки: проверьте", d, C.VERDICT_CHECK, 5, C.CHECK)
    d = copy.deepcopy(c01)
    _set_qty(d["transport"], 0, zq + 1)
    run("количество больше заявки: не совпало, одна причина", d, C.VERDICT_BAD, 5, C.BAD, top_bad=1)

    d = copy.deepcopy(c01)
    setv(d["transport"], "items[0].qty", "", "не удалось прочитать")
    r = run("количество не прочитано: «не удалось прочитать», сверки нет", d, C.VERDICT_CHECK, 5, C.UNREAD)
    check(not any(c["key"] if "key" in c else False for c in r["checks"]), "служебный ключ в выводе")

    d = copy.deepcopy(c01)
    setv(d["schet"], "items[0].sum", money(q + 1000))
    run("сумма строки неверна, итог тоже не сходится: одна причина", d, C.VERDICT_BAD, top_bad=1)
    d = copy.deepcopy(c01)
    p = C.S.norm_number(d["schet"]["items"][0]["price"]["value"])
    setv(d["schet"], "items[0].price", money(p + 10))
    run("цена в счёте неверная, сумма строки не сходится: одна причина", d, C.VERDICT_BAD, top_bad=1)
    d = copy.deepcopy(c01)
    setv(d["schet"], "total", money(s_total + 500))
    run("итог счёта неверный, НДС и прописью от него: одна причина", d, C.VERDICT_BAD, top_bad=1)

    d = copy.deepcopy(c03)
    d["transport"]["doc_type"] = "накладная З-2"
    run("ТТН, которую модель назвала накладной (final-v1, C03): тип по полям, можно отправлять", d, C.VERDICT_OK)
    d = copy.deepcopy(c01)
    d["schet"]["doc_type"] = "накладная З-2"
    run("в слот «Счёт» загружен другой документ: проверьте", d, C.VERDICT_CHECK, 0, C.CHECK)
    d = copy.deepcopy(c01)
    setv(d["schet"], "basis_number", "", "нет в документе")
    run("в счёте нет номера заявки: проверьте (обязательное поле)", d, C.VERDICT_CHECK)


def _set_qty(doc, j, q):
    price = C.S.norm_number(doc["items"][j]["price"]["value"])
    old = C.S.norm_number(doc["items"][j]["sum"]["value"])
    new = q * price
    setv(doc, f"items[{j}].qty", str(q))
    setv(doc, f"items[{j}].sum", money(new))
    total = C.S.norm_number(doc["total"]["value"]) - old + new
    setv(doc, "total", money(total))
    if doc["total_vat"]["status"] == "прочитано" and "без" not in doc["total_vat"]["value"].lower():
        setv(doc, "total_vat", money(C.vat_from_total(total).quantize(Decimal("0.01"))))
        if doc["items"][j]["vat"]["status"] == "прочитано":
            setv(doc, f"items[{j}].vat", money(C.vat_from_total(new).quantize(Decimal("0.01"))))
    setv(doc, "total_words", amount_words(total))


def amount_words(x):
    """Число -> прописью (для тестов)."""
    ones = ["", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
    ones_f = ["", "одна", "две"] + ones[3:]
    teens = ["десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать", "пятнадцать", "шестнадцать",
             "семнадцать", "восемнадцать", "девятнадцать"]
    tens = ["", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят", "восемьдесят",
            "девяносто"]
    hund = ["", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот", "восемьсот", "девятьсот"]

    def tri(n, fem=False):
        w = [hund[n // 100]]
        t = n % 100
        if 10 <= t < 20:
            w.append(teens[t - 10])
        else:
            w += [tens[t // 10], (ones_f if fem else ones)[t % 10]]
        return [x for x in w if x]

    def form(n, f1, f2, f5):
        n %= 100
        if 10 < n < 20:
            return f5
        return f1 if n % 10 == 1 else f2 if n % 10 in (2, 3, 4) else f5

    whole = int(x)
    tiyn = int((Decimal(x) - whole) * 100)
    words = []
    m, th, r = whole // 10 ** 6, whole // 1000 % 1000, whole % 1000
    if m:
        words += tri(m) + [form(m, "миллион", "миллиона", "миллионов")]
    if th:
        words += tri(th, True) + [form(th, "тысяча", "тысячи", "тысяч")]
    words += tri(r)
    s = " ".join(words) or "ноль"
    return f"{s[0].upper()}{s[1:]} тенге {tiyn:02d} тиын"


if __name__ == "__main__":
    test_kits()
    test_edges()
    print(f"\nЗамечаний: {len(FAILS)}.")
    for f in FAILS:
        print(" -", f)
    sys.exit(1 if FAILS else 0)
