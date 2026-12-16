#!/usr/bin/env python3
"""Проверка тестовых комплектов, независимо от make_kits.py.

1. По значениям из answer_key.json заново считает 12 правил сверки и сравнивает с expected_rules.
2. Чистые (C): нет «не совпало» и «проверьте». Ошибочные (E): ровно одно «не совпало», и оно совпадает
   с main_error (правило и документ); «проверьте» только по extra_checks. U: поле помечено нечитаемым,
   «не совпало» нет.
3. Файлы на месте. В PDF с текстом: есть «ОБРАЗЕЦ», нет номера комплекта, видны казахские буквы и ₸,
   напечатаны номер, БИН и итог из ключа.

Запуск: python3 check_kits.py [--kits kits]
"""
import argparse
import json
import re
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

UNREAD = object()
TOL = Decimal("1")
GENERIC = {"товар", "товары", "груз", "продукция", "тмц"}
PRIORITY = ["не совпало", "не удалось прочитать", "проверьте", "совпало", "нет в документе"]

# --- прописью -> число
NUM = {"ноль": 0, "один": 1, "одна": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5, "шесть": 6,
       "семь": 7, "восемь": 8, "девять": 9, "десять": 10, "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13,
       "четырнадцать": 14, "пятнадцать": 15, "шестнадцать": 16, "семнадцать": 17, "восемнадцать": 18,
       "девятнадцать": 19, "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50, "шестьдесят": 60,
       "семьдесят": 70, "восемьдесят": 80, "девяносто": 90, "сто": 100, "двести": 200, "триста": 300,
       "четыреста": 400, "пятьсот": 500, "шестьсот": 600, "семьсот": 700, "восемьсот": 800, "девятьсот": 900}
MULT = {"тысяча": 1000, "тысячи": 1000, "тысяч": 1000, "миллион": 10 ** 6, "миллиона": 10 ** 6,
        "миллионов": 10 ** 6, "миллиард": 10 ** 9, "миллиарда": 10 ** 9, "миллиардов": 10 ** 9}


def words_to_amount(text):
    m = re.match(r"(.+?)\s+тенге\s+(\d{2})\s+тиын", text.strip().lower())
    if not m:
        raise ValueError(f"не разобрать сумму прописью: {text}")
    total, cur = 0, 0
    for w in m.group(1).split():
        if w in NUM:
            cur += NUM[w]
        elif w in MULT:
            total += max(cur, 1) * MULT[w]
            cur = 0
        else:
            raise ValueError(f"незнакомое слово «{w}» в «{text}»")
    return Decimal(total + cur) + Decimal(m.group(2)) / 100


def bin_ok(b):
    if not re.fullmatch(r"\d{12}", b):
        return False
    d = [int(c) for c in b]
    s = sum(x * w for x, w in zip(d[:11], range(1, 12))) % 11
    if s == 10:
        s = sum(x * w for x, w in zip(d[:11], [3, 4, 5, 6, 7, 8, 9, 10, 11, 1, 2])) % 11
        if s == 10:
            return False
    return s == d[11]


def D(v):
    return None if v is None else v if v is UNREAD else Decimal(v)


def worst(statuses):
    statuses = [s for s in statuses if s]
    if not statuses:
        return "нет в документе"
    return min(statuses, key=PRIORITY.index)


def norm_name(n):
    return re.sub(r"[^\wа-яёәғқңөұүһі]+", " ", n.lower()).strip()


def apply_unreadable(kit):
    docs = json.loads(json.dumps(kit["documents"]))
    for u in kit["unreadable"]:
        docs[u["doc"]][u["field"]] = UNREAD
    return docs


def match_items(zitems, ditems):
    """Сопоставить строки документа строкам заявки. Общие названия — по ед. и количеству."""
    pairs, generic, used = [], [], set()
    for di, it in enumerate(ditems):
        n = norm_name(it["name"])
        if n in GENERIC:
            generic.append(di)
            continue
        zi = next((k for k, z in enumerate(zitems) if k not in used and norm_name(z["name"]) == n), None)
        if zi is not None:
            used.add(zi)
            pairs.append((zi, di))
    unmatched_d = []
    for di in generic:
        it = ditems[di]
        zi = next((k for k, z in enumerate(zitems) if k not in used and z["unit"] == it["unit"]
                   and D(z["qty"]) == D(it["qty"])), None)
        if zi is None:
            unmatched_d.append(di)
        else:
            used.add(zi)
            pairs.append((zi, di))
    unmatched_d += [di for di in range(len(ditems)) if di not in {d for _, d in pairs} and di not in unmatched_d
                    and di not in generic]
    missing_z = [k for k in range(len(zitems)) if k not in used]
    return pairs, generic, unmatched_d, missing_z


def compute_rules(kit):
    docs = apply_unreadable(kit)
    z, s = docs["zayavka"], docs["schet"]
    tname = kit["transport_doc"]
    t = docs[tname]
    r = {}

    # 1. БИН
    st = []
    t_sup = t["supplier"] if tname == "nakladnaya" else t["shipper"]
    t_buy = t["buyer"] if tname == "nakladnaya" else t["consignee"]
    for parties in ((z["supplier"], t_sup, s["supplier"]), (z["buyer"], t_buy, s["buyer"])):
        bins = [re.sub(r"\D", "", p["bin"]) for p in parties]
        st.append("совпало" if len(set(bins)) == 1 and all(bin_ok(b) for b in bins) else "не совпало")
    r[1] = worst(st)

    # 2. основание
    st = []
    for d in (t, s):
        b = d.get("basis_number")
        if b is UNREAD:
            st.append("не удалось прочитать")
        elif b is not None:
            st.append("совпало" if b == z["number"] else "не совпало")
    r[2] = worst(st)

    # 3. даты
    r[3] = worst(["совпало" if d["date"] >= z["date"] else "не совпало" for d in (t, s)])

    # 4, 5, 6, 12: позиции
    st4, st5, st6, st12 = [], [], [], []
    for d in (t, s):
        pairs, generic, unmatched_d, missing_z = match_items(z["items"], d["items"])
        st4.append("совпало" if not unmatched_d and not missing_z else "не совпало")
        st12.append("проверьте" if generic else "совпало")
        for zi, di in pairs:
            zq, dq = D(z["items"][zi]["qty"]), D(d["items"][di]["qty"])
            st5.append("совпало" if dq == zq else "не совпало" if dq > zq else "проверьте")
            if "price" in d["items"][di]:
                zp = D(z["items"][zi]["price"])
                if zp is None:
                    st6.append("нет в документе")
                else:
                    st6.append("совпало" if abs(D(d["items"][di]["price"]) - zp) < Decimal("0.01") else "не совпало")
    r[4], r[5], r[6], r[12] = worst(st4), worst(st5), worst(st6), worst(st12)

    # 7. сумма строки
    st = []
    for d in (z, t, s):
        for it in d["items"]:
            if it.get("price") is not None and it.get("sum") is not None:
                st.append("совпало" if abs(D(it["qty"]) * D(it["price"]) - D(it["sum"])) <= TOL else "не совпало")
    r[7] = worst(st)

    # 8. итого и НДС (суммы с НДС, НДС = сумма × 16/116)
    def vat_ok(total, vat):
        return abs(D(total) * 16 / 116 - D(vat)) <= TOL

    st = []
    if z.get("total") is not None:
        st.append("совпало" if abs(sum(D(i["sum"]) for i in z["items"]) - D(z["total"])) <= TOL else "не совпало")
    if tname == "nakladnaya":
        st.append("совпало" if abs(sum(D(i["sum"]) for i in t["items"]) - D(t["total"])) <= TOL else "не совпало")
        if t["vat_mode"] == "с НДС":
            for i in t["items"]:
                st.append("совпало" if vat_ok(i["sum"], i["vat"]) else "не совпало")
            st.append("совпало" if abs(sum(D(i["vat"]) for i in t["items"]) - D(t["total_vat"])) <= TOL
                      and vat_ok(t["total"], t["total_vat"]) else "не совпало")
    if s["total"] is UNREAD:
        st.append("не удалось прочитать")
    else:
        st.append("совпало" if abs(sum(D(i["sum"]) for i in s["items"]) - D(s["total"])) <= TOL else "не совпало")
        if s["vat_mode"] == "с НДС":
            st.append("совпало" if vat_ok(s["total"], s["vat"]) else "не совпало")
        elif s.get("vat") is not None:
            st.append("не совпало")
    r[8] = worst(st)

    # 9. вес
    if tname == "ttn":
        zw, tw = D(z["weight_kg"]), D(t["weight_kg"])
        r[9] = "совпало" if abs(zw - tw) <= zw * Decimal("0.005") else "не совпало"
    else:
        r[9] = "нет в документе"

    # 10. прописью
    st = []
    if tname == "nakladnaya":
        st.append("совпало" if words_to_amount(t["total_words"]) == D(t["total"]) else "не совпало")
    if s["total"] is UNREAD:
        st.append("не удалось прочитать")
    else:
        st.append("совпало" if words_to_amount(s["total_words"]) == D(s["total"]) else "не совпало")
    r[10] = worst(st)

    # 11. подпись получателя
    r[11] = "совпало" if t["receiver_signed"] else "проверьте"
    return r


def pdf_text(path):
    return subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, text=True).stdout


def check_kit(kit, kdir):
    errs = []
    got = compute_rules(kit)
    exp = {int(k): v["status"] for k, v in kit["expected_rules"].items()}
    for rule in sorted(exp):
        if got[rule] != exp[rule]:
            errs.append(f"правило {rule}: посчитано «{got[rule]}», в ключе «{exp[rule]}»")
    bad = [k for k, v in got.items() if v == "не совпало"]
    check = [k for k, v in got.items() if v == "проверьте"]
    extra_rules = sorted(e["rule"] for e in kit["extra_checks"])
    if kit["kind"] == "clean":
        if bad or check:
            errs.append(f"чистый, но есть не совпало {bad} / проверьте {check}")
    elif kit["kind"] == "error":
        me = kit["main_error"]
        if bad != [me["rule"]]:
            errs.append(f"ожидалась одна причина (правило {me['rule']}), получено не совпало: {bad}")
        if sorted(check) != extra_rules:
            errs.append(f"«проверьте» {check}, ожидалось {extra_rules}")
    else:
        if bad:
            errs.append(f"нечитаемый комплект, но есть не совпало {bad}")
        if not kit["unreadable"] or "не удалось прочитать" not in got.values():
            errs.append("нечитаемое поле не помечено")
        marked = {(f["doc"], f["field"]) for f in kit["field_status"] if f["status"] == "не удалось прочитать"}
        for u in kit["unreadable"]:
            if (u["doc"], u["field"]) not in marked:
                errs.append(f"в field_status нет пометки для {u}")

    # файлы
    for doc, names in kit["files"].items():
        for n in names:
            p = kdir / n
            if not p.exists() or p.stat().st_size < 1000:
                errs.append(f"нет файла {n}")
    # текст PDF
    if kit["format"] == "pdf":
        for doc, names in kit["files"].items():
            txt = pdf_text(kdir / names[0])
            flat = re.sub(r"\s+", "", txt)
            if "ОБРАЗЕЦ" not in txt:
                errs.append(f"{doc}: нет пометки ОБРАЗЕЦ")
            if re.search(rf"\b{kit['id']}\b", txt):
                errs.append(f"{doc}: в документе виден номер комплекта")
            if not re.search(r"[әғқңөұүһі]", txt, re.I):
                errs.append(f"{doc}: не видно казахских букв")
            d = kit["documents"][doc]
            if d["number"] not in txt:
                errs.append(f"{doc}: не найден номер {d['number']}")
            for role in ("supplier", "buyer", "shipper", "consignee"):
                if role in d and re.sub(r"\D", "", d[role]["bin"]) not in re.sub(r"(?<=\d)\s(?=\d)", "", txt):
                    errs.append(f"{doc}: не найден БИН {role}")
            if doc in ("zayavka",) and "₸" not in txt:
                errs.append(f"{doc}: не виден знак ₸")
            tot = d.get("total") or d.get("weight_kg")
            if tot:
                digits = str(Decimal(tot).quantize(Decimal("1"))) if doc == "ttn" else f"{Decimal(tot):.2f}"
                variants = {digits, digits.replace(".", ","), digits.split(".")[0]}
                if not any(v in flat.replace(" ", "") for v in variants):
                    errs.append(f"{doc}: не найден итог {digits}")
    return got, errs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kits", default=str(Path(__file__).resolve().parent / "kits"))
    args = ap.parse_args()
    kits_dir = Path(args.kits)
    key = json.loads((kits_dir / "answer_key.json").read_text(encoding="utf-8"))
    total_err = 0
    print(f"{'комплект':8} {'вид':10} {'формат':6} {'не совпало':12} {'проверьте':10} {'не прочитано':12} итог")
    for kit in key["kits"]:
        got, errs = check_kit(kit, kits_dir / kit["id"])
        bad = ",".join(str(k) for k, v in got.items() if v == "не совпало") or "-"
        chk = ",".join(str(k) for k, v in got.items() if v == "проверьте") or "-"
        unr = ",".join(str(k) for k, v in got.items() if v == "не удалось прочитать") or "-"
        print(f"{kit['id']:8} {kit['kind']:10} {kit['format']:6} {bad:12} {chk:10} {unr:12} {'OK' if not errs else 'ОШИБКА'}")
        for e in errs:
            print("    -", e)
        total_err += len(errs)
    n = len(key["kits"])
    kinds = {k: sum(1 for x in key["kits"] if x["kind"] == k) for k in ("clean", "error", "unreadable")}
    print(f"\nКомплектов: {n} (чистых {kinds['clean']}, с ошибкой {kinds['error']}, нечитаемых {kinds['unreadable']})."
          f" Замечаний: {total_err}.")
    sys.exit(1 if total_err or n != 24 else 0)


if __name__ == "__main__":
    main()
