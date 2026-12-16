#!/usr/bin/env python3
"""Сверка трёх документов по правилам 1–12. Обычный код, без нейросети.

Вход: чтение трёх документов в формате schema.Document (dict):
    {"zayavka": {...}, "transport": {...}, "schet": {...}}
transport — накладная З-2 или ТТН; вид берётся из doc_type.

Выход: dict с итогом («Можно отправлять» / «Проверьте» / «Есть ошибки»), проблемами (главные причины,
зависимые ошибки вложены в них), всеми проверками и статусом по каждому правилу.

Правила сравнения:
- Названия: сначала точное сравнение (без учёта ТОО/ИП/АО, кавычек, порядка слов и регистра),
  затем с заменой казахских букв на русские. Совпало только после замены — «совпало» с пометкой
  «отличается буква».
- В БИН, номерах, датах и суммах замен казахских букв нет. Латиница и кириллица одинакового вида
  (K/К, M/М) в номерах считаются одной буквой: на бумаге их не различить.
- Поле «не удалось прочитать»: статус «не удалось прочитать», сверка по нему не делается.
- Суммы: допуск 1 тенге. Вес: допуск ±0,5 % от веса в заявке. НДС 16 % проверяется, только если
  в документе есть сумма НДС; «Без НДС» не ошибка.

Запуск: python compare.py чтение.json   (JSON с ключами zayavka, transport, schet)
"""
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Dict, List, Optional, Tuple

import schema as S

OK, BAD, CHECK, ABSENT, UNREAD = "совпало", "не совпало", "проверьте", "нет в документе", "не удалось прочитать"
PROBLEM = (BAD, UNREAD, CHECK)
PRIORITY = [BAD, UNREAD, CHECK, OK, ABSENT]
TOL_MONEY = Decimal("1")
TOL_WEIGHT = Decimal("0.005")
VAT_RATE = Decimal("16")

VERDICT_OK, VERDICT_CHECK, VERDICT_BAD = "Можно отправлять", "Проверьте", "Есть ошибки"

RULES = {
    0: "Тип документа",
    1: "БИН и названия сторон",
    2: "Номер и дата заявки-основания",
    3: "Даты: заявка не позже накладной (ТТН) и счёта",
    4: "Состав позиций",
    5: "Количество",
    6: "Цена",
    7: "Сумма строки = количество × цена",
    8: "Итого и НДС",
    9: "Вес брутто (±0,5 %)",
    10: "Сумма прописью",
    11: "Подпись получателя",
    12: "Название груза",
}

FIELD_LABEL = {
    "number": "номер", "date": "дата", "basis_number": "номер заявки-основания",
    "basis_date": "дата заявки-основания", "supplier_name": "поставщик", "supplier_bin": "БИН поставщика",
    "buyer_name": "покупатель", "buyer_bin": "БИН покупателя", "carrier_name": "перевозчик",
    "carrier_bin": "БИН перевозчика", "total": "итого", "total_vat": "НДС итого", "total_words": "сумма прописью",
    "weight_total": "вес брутто", "receiver_signature": "подпись получателя",
    "name": "название", "unit": "ед. изм.", "qty": "количество", "price": "цена", "sum": "сумма", "vat": "НДС",
    "weight": "вес",
}
FIELD_RULE = {
    "supplier_name": 1, "supplier_bin": 1, "buyer_name": 1, "buyer_bin": 1, "carrier_name": 1, "carrier_bin": 1,
    "basis_number": 2, "basis_date": 2, "number": 2, "date": 3, "total": 8, "total_vat": 8, "total_words": 10,
    "weight_total": 9, "receiver_signature": 11,
    "name": 4, "unit": 4, "qty": 5, "price": 6, "sum": 7, "vat": 8, "weight": 9,
}

# обязательные поля по виду документа (без них итог не может быть «Можно отправлять»)
PARTIES = ["supplier_name", "supplier_bin", "buyer_name", "buyer_bin"]
REQUIRED = {
    "заявка": (["number", "date"] + PARTIES, ["name", "unit", "qty"]),
    "накладная З-2": (["number", "date"] + PARTIES + ["total", "total_vat", "total_words", "receiver_signature"],
                      ["name", "unit", "qty", "price", "sum"]),
    "ТТН": (["number", "date", "basis_number", "weight_total", "receiver_signature", "carrier_name", "carrier_bin"]
            + PARTIES, ["name", "unit", "qty"]),
    "счёт на оплату": (["number", "date", "basis_number", "total", "total_vat", "total_words"] + PARTIES,
                       ["name", "unit", "qty", "price", "sum"]),
}
SLOT_TYPES = {"zayavka": {"заявка"}, "transport": {"накладная З-2", "ТТН"}, "schet": {"счёт на оплату"}}
ROLES = ["zayavka", "transport", "schet"]

GENERIC = {"товар", "товары", "груз", "грузы", "продукция", "тмц", "разное", "прочее", "материалы", "продукты"}

KAZ_FOLD = str.maketrans("әғқңөұүһіӘҒҚҢӨҰҮҺІ", "агкноуухиАГКНОУУХИ")


# ------------------------------------------------------------------ результат
@dataclass
class Finding:
    rule: int
    status: str
    what: str
    values: Dict[str, str] = field(default_factory=dict)  # «Счёт» -> значение
    fields: List[Tuple[str, str]] = field(default_factory=list)  # (роль, путь поля) — для исправления
    note: str = ""
    dependents: List["Finding"] = field(default_factory=list)
    key: str = ""  # внутренний ключ для группировки

    def to_dict(self):
        d = asdict(self)
        d["rule_name"] = RULES.get(self.rule, "")
        d.pop("key")
        return d


# ------------------------------------------------------------------ чтение полей
def _field(doc, path):
    m = re.fullmatch(r"items\[(\d+)\]\.(\w+)", path)
    if m:
        items = doc.get("items") or []
        i = int(m.group(1))
        return items[i].get(m.group(2)) if i < len(items) else None
    return doc.get(path)


def status_of(doc, path):
    f = _field(doc, path)
    if not f:
        return ABSENT
    st = f.get("status")
    if st == S.STATUS_UNREADABLE:
        return UNREAD
    if st == S.STATUS_READ and (f.get("value") or "").strip():
        return "прочитано"
    return ABSENT


def val(doc, path) -> Optional[str]:
    return _field(doc, path)["value"].strip() if status_of(doc, path) == "прочитано" else None


def num(doc, path) -> Optional[Decimal]:
    v = val(doc, path)
    return S.norm_number(v) if v is not None else None


def fmt_money(d: Optional[Decimal]) -> str:
    if d is None:
        return "—"
    q = d.quantize(Decimal("0.01"))
    s = f"{q:,.2f}".replace(",", " ").replace(".", ",")
    return s


# ------------------------------------------------------------------ сравнение строк
def name_key(s: str) -> str:
    return S.norm_name(s.translate(S.HOMOGLYPHS)) or ""


def item_key(s: str) -> str:
    t = S.norm_text(s) or ""
    return re.sub(r"[^\wәғқңөұүһі]+", " ", t).strip()


def compare_names(a: str, b: str, key=name_key) -> Tuple[bool, bool]:
    """(совпало, только после замены казахских букв)."""
    ka, kb = key(a), key(b)
    if ka == kb:
        return True, False
    if ka.translate(KAZ_FOLD) == kb.translate(KAZ_FOLD):
        return True, True
    return False, False


def code_key(s: str) -> str:
    return re.sub(r"\s+", "", s.translate(S.HOMOGLYPHS)).upper()


def is_generic(name: str) -> bool:
    words = [w for w in re.findall(r"[а-яёәғқңөұүһіa-z]+", (S.norm_text(name) or ""))]
    return bool(words) and all(w in GENERIC for w in words)


# ------------------------------------------------------------------ сумма прописью
NUM = {"ноль": 0, "один": 1, "одна": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5, "шесть": 6,
       "семь": 7, "восемь": 8, "девять": 9, "десять": 10, "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13,
       "четырнадцать": 14, "пятнадцать": 15, "шестнадцать": 16, "семнадцать": 17, "восемнадцать": 18,
       "девятнадцать": 19, "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50, "шестьдесят": 60,
       "семьдесят": 70, "восемьдесят": 80, "девяносто": 90, "сто": 100, "двести": 200, "триста": 300,
       "четыреста": 400, "пятьсот": 500, "шестьсот": 600, "семьсот": 700, "восемьсот": 800, "девятьсот": 900}
MULT = {"тысяча": 1000, "тысячи": 1000, "тысяч": 1000, "миллион": 10 ** 6, "миллиона": 10 ** 6,
        "миллионов": 10 ** 6, "миллиард": 10 ** 9, "миллиарда": 10 ** 9, "миллиардов": 10 ** 9}


def words_to_amount(text: str) -> Optional[Decimal]:
    """«Два миллиона триста семьдесят тысяч тенге 00 тиын» -> 2370000.00. Не разобрать — None."""
    t = text.lower().replace("ё", "е")
    m = re.search(r"([а-я\s\-]+?)\s+тенге\b(?:\s+(\d{1,2})\s*тиын)?", t)
    if not m:
        return None
    total, cur, seen = 0, 0, False
    for w in m.group(1).split():
        if w in NUM:
            cur += NUM[w]
            seen = True
        elif w in MULT:
            total += max(cur, 1) * MULT[w]
            cur = 0
            seen = True
        elif seen:
            return None
    if not seen:
        return None
    tiyn = Decimal(m.group(2)) / 100 if m.group(2) else Decimal(0)
    return Decimal(total + cur) + tiyn


def bin_ok(b: str) -> bool:
    if not re.fullmatch(r"\d{12}", b):
        return False
    d = [int(c) for c in b]
    s = sum(x * w for x, w in zip(d[:11], range(1, 12))) % 11
    if s == 10:
        s = sum(x * w for x, w in zip(d[:11], [3, 4, 5, 6, 7, 8, 9, 10, 11, 1, 2])) % 11
        if s == 10:
            return False
    return s == d[11]


def vat_from_total(total: Decimal) -> Decimal:
    """НДС, включённый в сумму, с округлением до тиына: сумма × 16/116."""
    return (total * VAT_RATE / (100 + VAT_RATE)).quantize(Decimal("0.01"))


def is_no_vat(v: Optional[str]) -> bool:
    return bool(v) and "без" in v.lower()


def transport_type(t: dict) -> str:
    """ТТН или накладная З-2. Решают поля документа, а не только ответ модели: в final-v1 модель назвала
    ТТН накладной З-2 (C03), и сверка потребовала цен, которых в ТТН нет."""
    ttn_marks = any(status_of(t, f) == "прочитано" for f in ("carrier_name", "carrier_bin", "weight_total"))
    items = t.get("items") or []
    money = status_of(t, "total") == "прочитано" or any(
        status_of(t, f"items[{i}].{f}") == "прочитано" for i in range(len(items)) for f in ("price", "sum"))
    if ttn_marks and not money:
        return "ТТН"
    if money and not ttn_marks:
        return "накладная З-2"
    return t.get("doc_type") if t.get("doc_type") in ("ТТН", "накладная З-2") else "накладная З-2"


def slot_type(role: str, d: dict) -> str:
    """Какой документ на самом деле лежит в слоте (для проверки «тот ли файл загружен»)."""
    dt = d.get("doc_type") or "другое"
    if role == "transport" and dt in SLOT_TYPES["transport"]:
        return transport_type(d)
    return dt


# ------------------------------------------------------------------ сверка
class Checker:
    def __init__(self, docs: Dict[str, dict]):
        self.docs = docs
        self.f: List[Finding] = []
        t = docs.get("transport") or {}
        self.ttype = transport_type(t)
        self.label = {"zayavka": "Заявка", "transport": "ТТН" if self.ttype == "ТТН" else "Накладная",
                      "schet": "Счёт"}
        self.kind = {"zayavka": "заявка", "transport": self.ttype, "schet": "счёт на оплату"}

    def add(self, rule, status, what, values=None, fields=None, note="", key=""):
        fnd = Finding(rule, status, what, values or {}, fields or [], note, [], key)
        self.f.append(fnd)
        return fnd

    def lbl(self, role):
        return self.label[role]

    def fname(self, path):
        m = re.fullmatch(r"items\[(\d+)\]\.(\w+)", path)
        if m:
            return f"строка {int(m.group(1)) + 1}, {FIELD_LABEL.get(m.group(2), m.group(2))}"
        return FIELD_LABEL.get(path, path)

    # 0. тип документа и обязательные поля; нечитаемые поля
    def precheck(self):
        for role in ROLES:
            d = self.docs[role]
            dt = d.get("doc_type")
            if dt not in SLOT_TYPES[role]:
                self.add(0, CHECK, f"{self.lbl(role)}: документ похож на «{dt}»",
                         {self.lbl(role): dt or "—"}, note="Проверьте, тот ли файл загружен.", key=f"type:{role}")
            head, item_f = REQUIRED[self.kind[role]]
            for p in head:
                st = status_of(d, p)
                if st == ABSENT:
                    self.add(FIELD_RULE[p], CHECK, f"{self.lbl(role)}: нет поля «{self.fname(p)}»",
                             {self.lbl(role): "нет в документе"}, [(role, p)],
                             "Обязательное поле не найдено.", key=f"req:{role}:{p}")
            if not d.get("items"):
                self.add(4, CHECK, f"{self.lbl(role)}: не найдены строки с товаром", {self.lbl(role): "—"},
                         key=f"req:{role}:items")
            for i, _ in enumerate(d.get("items") or []):
                for name in item_f:
                    p = f"items[{i}].{name}"
                    if status_of(d, p) == ABSENT:
                        self.add(FIELD_RULE[name], CHECK, f"{self.lbl(role)}: нет поля «{self.fname(p)}»",
                                 {self.lbl(role): "нет в документе"}, [(role, p)], "Обязательное поле не найдено.",
                                 key=f"req:{role}:{p}")
            # все нечитаемые поля
            paths = list(S.HEADER_FIELDS) + [f"items[{i}].{n}" for i in range(len(d.get("items") or []))
                                             for n in S.ITEM_FIELDS]
            for p in paths:
                if status_of(d, p) == UNREAD:
                    base = p.split(".")[-1]
                    self.add(FIELD_RULE.get(base, 0), UNREAD, f"{self.lbl(role)}: {self.fname(p)}",
                             {self.lbl(role): "не удалось прочитать"}, [(role, p)],
                             "Сверка по этому полю не делалась. Впишите значение с бумаги.", key=f"unread:{role}:{p}")

    # 1. БИН и названия
    def rule1(self):
        for party, plabel in (("supplier", "поставщика"), ("buyer", "покупателя")):
            bp, np_ = f"{party}_bin", f"{party}_name"
            bins = {r: S.norm_bin(val(self.docs[r], bp)) for r in ROLES if val(self.docs[r], bp)}
            names = {r: val(self.docs[r], np_) for r in ROLES if val(self.docs[r], np_)}
            fields = [(r, bp) for r in bins]
            vals = {self.lbl(r): val(self.docs[r], bp) for r in bins}
            bin_bad = None
            if len(set(bins.values())) > 1:
                odd = self._odd_one(bins)
                note = f"Отличается: {', '.join(self.lbl(r) for r in odd)}." if odd else ""
                bin_bad = self.add(1, BAD, f"БИН {plabel} разный в документах", vals, fields, note, key=f"bin:{party}")
            for r, b in bins.items():
                if not bin_ok(b):
                    msg = f"{self.lbl(r)}: БИН {plabel} {val(self.docs[r], bp)} — неверная контрольная цифра"
                    if bin_bad:
                        bin_bad.note += " " + msg + "."
                    else:
                        bin_bad = self.add(1, BAD, msg, {self.lbl(r): val(self.docs[r], bp)}, [(r, bp)],
                                           key=f"binck:{party}:{r}")
            if not bin_bad and bins:
                self.add(1, OK, f"БИН {plabel}", vals, fields, key=f"bin:{party}")
            # названия
            if len(names) > 1:
                base_r = "zayavka" if "zayavka" in names else next(iter(names))
                diff, fold = [], []
                for r, n in names.items():
                    if r == base_r:
                        continue
                    same, folded = compare_names(names[base_r], n)
                    if not same:
                        diff.append(r)
                    elif folded:
                        fold.append(r)
                nvals = {self.lbl(r): n for r, n in names.items()}
                nfields = [(r, np_) for r in names]
                if diff:
                    fnd = Finding(1, CHECK, f"Название {plabel} отличается", nvals, nfields,
                                  "БИН совпадает, проверьте написание." if not bin_bad else "", [], f"name:{party}")
                    if bin_bad:
                        bin_bad.dependents.append(fnd)
                    else:
                        self.f.append(fnd)
                else:
                    note = ("отличается буква: " + ", ".join(self.lbl(r) for r in fold)) if fold else ""
                    self.add(1, OK, f"Название {plabel}", nvals, nfields, note, key=f"name:{party}")
        # перевозчик в ТТН: только контрольная цифра
        if self.ttype == "ТТН":
            b = val(self.docs["transport"], "carrier_bin")
            if b and not bin_ok(S.norm_bin(b)):
                self.add(1, BAD, f"ТТН: БИН перевозчика {b} — неверная контрольная цифра", {"ТТН": b},
                         [("transport", "carrier_bin")], key="bin:carrier")
            elif b:
                self.add(1, OK, "БИН перевозчика", {"ТТН": b}, [("transport", "carrier_bin")], key="bin:carrier")

    @staticmethod
    def _odd_one(vals: Dict[str, str]) -> List[str]:
        counts = {}
        for v in vals.values():
            counts[v] = counts.get(v, 0) + 1
        top = max(counts.values())
        if top == 1:
            return []
        major = next(v for v, c in counts.items() if c == top)
        return [r for r, v in vals.items() if v != major]

    # 2. основание
    def rule2(self):
        z = self.docs["zayavka"]
        zn, zd = val(z, "number"), S.norm_date(val(z, "date") or "")
        for role in ("transport", "schet"):
            d = self.docs[role]
            bn = val(d, "basis_number")
            if bn and zn:
                st = OK if code_key(bn) == code_key(zn) else BAD
                self.add(2, st, f"{self.lbl(role)}: номер заявки-основания",
                         {"Заявка": zn, self.lbl(role): bn}, [("zayavka", "number"), (role, "basis_number")],
                         key=f"basis:{role}")
            bd = val(d, "basis_date")
            if bd and zd:
                pd = S.norm_date(bd)
                st = CHECK if pd is None else OK if pd == zd else BAD
                self.add(2, st, f"{self.lbl(role)}: дата заявки-основания",
                         {"Заявка": val(z, "date"), self.lbl(role): bd}, [("zayavka", "date"), (role, "basis_date")],
                         "Дату не удалось разобрать." if pd is None else "", key=f"basisdate:{role}")

    # 3. даты
    def rule3(self):
        zv = val(self.docs["zayavka"], "date")
        zd = S.norm_date(zv or "")
        if zv and zd is None:
            self.add(3, CHECK, "Заявка: дату не удалось разобрать", {"Заявка": zv}, [("zayavka", "date")],
                     key="date:zayavka")
            return
        for role in ("transport", "schet"):
            dv = val(self.docs[role], "date")
            if not dv or not zd:
                continue
            dd = S.norm_date(dv)
            if dd is None:
                self.add(3, CHECK, f"{self.lbl(role)}: дату не удалось разобрать", {self.lbl(role): dv},
                         [(role, "date")], key=f"date:{role}")
                continue
            st = OK if dd >= zd else BAD
            self.add(3, st, f"{self.lbl(role)}: дата не раньше заявки", {"Заявка": zv, self.lbl(role): dv},
                     [("zayavka", "date"), (role, "date")],
                     f"{self.lbl(role)} датирована раньше заявки." if st == BAD else "", key=f"date:{role}")

    # 4, 5, 6, 12: позиции
    def match_items(self, role):
        """Пары (i заявки, j документа). Общие названия сопоставляются по ед. изм. и количеству."""
        z, d = self.docs["zayavka"], self.docs[role]
        zitems, ditems = z.get("items") or [], d.get("items") or []
        pairs, used, generic, folded, unread = [], set(), [], set(), []
        for j in range(len(ditems)):
            n = val(d, f"items[{j}].name")
            if n is None:
                unread.append(j)
                continue
            if is_generic(n):
                generic.append(j)
                continue
            best = None
            for i in range(len(zitems)):
                zn = val(z, f"items[{i}].name")
                if i in used or zn is None:
                    continue
                same, fold = compare_names(zn, n, key=item_key)
                if same and (best is None or (best[1] and not fold)):
                    best = (i, fold)
            if best:
                used.add(best[0])
                pairs.append((best[0], j))
                if best[1]:
                    folded.add(j)
        unmatched = []
        for j in generic:
            q, u = num(d, f"items[{j}].qty"), item_key(val(d, f"items[{j}].unit") or "")
            i = next((i for i in range(len(zitems)) if i not in used and num(z, f"items[{i}].qty") == q
                      and item_key(val(z, f"items[{i}].unit") or "") == u), None)
            if i is None:
                unmatched.append(j)
            else:
                used.add(i)
                pairs.append((i, j))
        matched_d = {j for _, j in pairs}
        unmatched += [j for j in range(len(ditems)) if j not in matched_d and j not in unmatched and j not in unread
                      and j not in generic]
        z_unread = [i for i in range(len(zitems)) if val(z, f"items[{i}].name") is None]
        missing = [i for i in range(len(zitems)) if i not in used and i not in z_unread]
        return sorted(pairs), generic, unmatched, missing, folded, bool(unread or z_unread)

    def rule4_12(self):
        z = self.docs["zayavka"]
        self.pairs = {}
        for role in ("transport", "schet"):
            d = self.docs[role]
            pairs, generic, unmatched, missing, folded, has_unread = self.match_items(role)
            self.pairs[role] = pairs
            for i in missing:
                zn = val(z, f"items[{i}].name")
                self.add(4, BAD, f"{self.lbl(role)}: нет позиции из заявки", {"Заявка": zn, self.lbl(role): "нет"},
                         [("zayavka", f"items[{i}].name")], key=f"items:{role}:missing:{i}")
            for j in unmatched:
                dn = val(d, f"items[{j}].name")
                self.add(4, BAD, f"{self.lbl(role)}: позиции нет в заявке", {"Заявка": "нет", self.lbl(role): dn},
                         [(role, f"items[{j}].name")], key=f"items:{role}:extra:{j}")
            if not missing and not unmatched and not has_unread:
                note = ("отличается буква в названии: строка " + ", ".join(str(j + 1) for j in sorted(folded))
                        if folded else "")
                self.add(4, OK, f"{self.lbl(role)}: состав позиций", {}, [], note, key=f"items:{role}")
            if not generic and d.get("items"):
                self.add(12, OK, f"{self.lbl(role)}: названия груза", {}, [], key=f"generic:{role}")
            for j in generic:
                dn = val(d, f"items[{j}].name")
                self.add(12, CHECK, f"{self.lbl(role)}: слишком общее название груза «{dn}»", {self.lbl(role): dn},
                         [(role, f"items[{j}].name")], "Укажите, что именно отгружено.", key=f"generic:{role}:{j}")
            for i, j in pairs:
                iname = val(z, f"items[{i}].name")
                # 5. количество
                zq, dq = num(z, f"items[{i}].qty"), num(d, f"items[{j}].qty")
                if zq is not None and dq is not None:
                    st = OK if dq == zq else BAD if dq > zq else CHECK
                    note = {BAD: "Больше, чем в заявке.", CHECK: "Меньше, чем в заявке: возможна частичная отгрузка."}
                    self.add(5, st, f"{self.lbl(role)}: количество «{iname}»",
                             {"Заявка": val(z, f"items[{i}].qty"), self.lbl(role): val(d, f"items[{j}].qty")},
                             [("zayavka", f"items[{i}].qty"), (role, f"items[{j}].qty")], note.get(st, ""),
                             key=f"qty:{role}:{j}")
                # 6. цена
                zp, dp = num(z, f"items[{i}].price"), num(d, f"items[{j}].price")
                if zp is not None and dp is not None:
                    st = OK if abs(zp - dp) < Decimal("0.01") else BAD
                    self.add(6, st, f"{self.lbl(role)}: цена «{iname}»",
                             {"Заявка": val(z, f"items[{i}].price"), self.lbl(role): val(d, f"items[{j}].price")},
                             [("zayavka", f"items[{i}].price"), (role, f"items[{j}].price")], key=f"price:{role}:{j}")

    # 7. сумма строки
    def rule7(self):
        for role in ROLES:
            d = self.docs[role]
            for j, _ in enumerate(d.get("items") or []):
                q, p, s = num(d, f"items[{j}].qty"), num(d, f"items[{j}].price"), num(d, f"items[{j}].sum")
                if None in (q, p, s):
                    continue
                st = OK if abs(q * p - s) <= TOL_MONEY else BAD
                name = val(d, f"items[{j}].name") or f"строка {j + 1}"
                self.add(7, st, f"{self.lbl(role)}: сумма строки «{name}»",
                         {"количество × цена": fmt_money(q * p), "в документе": val(d, f"items[{j}].sum")},
                         [(role, f"items[{j}].sum"), (role, f"items[{j}].qty"), (role, f"items[{j}].price")],
                         key=f"sum:{role}:{j}")

    # 8. итого и НДС
    def rule8(self):
        for role in ROLES:
            d = self.docs[role]
            items = d.get("items") or []
            total = num(d, "total")
            if total is not None and items:
                sums = [num(d, f"items[{j}].sum") for j in range(len(items))]
                if all(s is not None for s in sums):
                    st = OK if abs(sum(sums) - total) <= TOL_MONEY else BAD
                    self.add(8, st, f"{self.lbl(role)}: итого = сумме строк",
                             {"сумма строк": fmt_money(sum(sums)), "итого": val(d, "total")},
                             [(role, "total")], key=f"total:{role}")
            if role == "zayavka":
                continue
            tv = val(d, "total_vat")
            if total is None or tv is None or is_no_vat(tv):
                continue
            vat = S.norm_number(tv)
            if vat is None:
                self.add(8, CHECK, f"{self.lbl(role)}: НДС не удалось разобрать", {self.lbl(role): tv},
                         [(role, "total_vat")], key=f"vat:{role}")
                continue
            exp = vat_from_total(total)
            st = OK if abs(exp - vat) <= TOL_MONEY else BAD
            self.add(8, st, f"{self.lbl(role)}: НДС 16 % от итога",
                     {"16/116 от итого": fmt_money(exp), "в документе": tv}, [(role, "total_vat")],
                     key=f"vat:{role}")
            # НДС по строкам (накладная З-2)
            lv = [num(d, f"items[{j}].vat") for j in range(len(items))]
            if items and all(v is not None for v in lv):
                bad = []
                for j, v in enumerate(lv):
                    s = num(d, f"items[{j}].sum")
                    if s is not None and abs(vat_from_total(s) - v) > TOL_MONEY:
                        bad.append(j)
                for j in bad:
                    self.add(8, BAD, f"{self.lbl(role)}: НДС строки {j + 1}",
                             {"16/116 от суммы": fmt_money(vat_from_total(num(d, f"items[{j}].sum"))),
                              "в документе": val(d, f"items[{j}].vat")}, [(role, f"items[{j}].vat")],
                             key=f"linevat:{role}:{j}")
                if abs(sum(lv) - vat) > TOL_MONEY:
                    self.add(8, BAD, f"{self.lbl(role)}: НДС итого ≠ сумме НДС строк",
                             {"сумма НДС строк": fmt_money(sum(lv)), "НДС итого": tv}, [(role, "total_vat")],
                             key=f"vatsum:{role}")

    # 9. вес
    def rule9(self):
        if self.ttype != "ТТН":
            return
        zv, tv = val(self.docs["zayavka"], "weight_total"), val(self.docs["transport"], "weight_total")
        if status_of(self.docs["zayavka"], "weight_total") == ABSENT:
            self.add(9, CHECK, "В заявке нет веса: вес в ТТН сверить не с чем", {"ТТН": tv or "—"},
                     [("zayavka", "weight_total")], key="weight")
            return
        zw, tw = S.norm_weight_kg(zv), S.norm_weight_kg(tv)
        if zv and tv:
            if zw is None or tw is None:
                self.add(9, CHECK, "Вес не удалось разобрать", {"Заявка": zv, "ТТН": tv},
                         [("zayavka", "weight_total"), ("transport", "weight_total")], key="weight")
                return
            st = OK if abs(zw - tw) <= zw * TOL_WEIGHT else BAD
            self.add(9, st, "Вес брутто в ТТН и заявке", {"Заявка": zv, "ТТН": tv},
                     [("zayavka", "weight_total"), ("transport", "weight_total")],
                     f"Разница {fmt_money(tw - zw).replace(',00', '')} кг, допуск ±0,5 %." if st == BAD else "",
                     key="weight")

    # 10. прописью
    def rule10(self):
        for role in ("transport", "schet"):
            d = self.docs[role]
            w, total = val(d, "total_words"), num(d, "total")
            if w is not None and status_of(d, "total") == UNREAD:
                parent = next((f for f in self.f if f.key == f"unread:{role}:total"), None)
                dep = Finding(10, UNREAD, f"{self.lbl(role)}: сумма прописью не сверена — итог не прочитан",
                              {"прописью": w}, [(role, "total")], "Итог по прописи не восстанавливаем.", [],
                              f"words:{role}")
                if parent:
                    parent.dependents.append(dep)
                continue
            if w is None or total is None:
                continue
            amount = words_to_amount(w)
            if amount is None:
                self.add(10, CHECK, f"{self.lbl(role)}: сумму прописью не удалось разобрать",
                         {"прописью": w, "цифрами": val(d, "total")}, [(role, "total_words")], key=f"words:{role}")
                continue
            st = OK if abs(amount - total) < Decimal("0.01") else BAD
            self.add(10, st, f"{self.lbl(role)}: сумма прописью = цифрами",
                     {"прописью": w, "цифрами": val(d, "total")}, [(role, "total_words"), (role, "total")],
                     key=f"words:{role}")

    # 11. подпись
    def rule11(self):
        v = val(self.docs["transport"], "receiver_signature")
        if v is None:
            return
        st = OK if v.lower().startswith("есть") else CHECK
        self.add(11, st, f"{self.lbl('transport')}: подпись получателя", {self.lbl("transport"): v},
                 [("transport", "receiver_signature")], "Нет подписи получателя." if st == CHECK else "",
                 key="sign")

    # зависимые ошибки -> под главную причину
    def group(self):
        by_key = {f.key: f for f in self.f}
        bad = lambda k: k in by_key and by_key[k].status == BAD  # noqa: E731

        def attach(child_key, parent_key):
            c, p = by_key.get(child_key), by_key.get(parent_key)
            if c and p and c in self.f and c is not p:
                self.f.remove(c)
                p.dependents.append(c)

        for role in ROLES:
            d = self.docs[role]
            n = len(d.get("items") or [])
            # строка: неверная цена/количество -> сумма строки зависит от них
            for j in range(n):
                for cause in (f"price:{role}:{j}", f"qty:{role}:{j}"):
                    if bad(cause) and bad(f"sum:{role}:{j}"):
                        attach(f"sum:{role}:{j}", cause)
            # итого не равно сумме строк из-за неверной строки
            line_bad = [f"sum:{role}:{j}" for j in range(n) if f"sum:{role}:{j}" in by_key
                        and by_key[f"sum:{role}:{j}"].status == BAD]
            if line_bad and bad(f"total:{role}"):
                parent = by_key[line_bad[0]]
                top = next((f for f in self.f if parent in f.dependents), parent)
                c = by_key[f"total:{role}"]
                self.f.remove(c)
                top.dependents.append(c)
            # неверный итог -> НДС и прописью считаются от него
            if bad(f"total:{role}") or any(bad(k) for k in line_bad):
                cause = by_key[f"total:{role}"] if bad(f"total:{role}") else by_key[line_bad[0]]
                top = next((f for f in self.f if cause in f.dependents), cause)
                for k in (f"vat:{role}", f"words:{role}"):
                    if bad(k) and by_key[k] in self.f:
                        self.f.remove(by_key[k])
                        top.dependents.append(by_key[k])
            # неверная сумма НДС строки -> НДС итого
            for j in range(n):
                if bad(f"linevat:{role}:{j}") and bad(f"vatsum:{role}"):
                    attach(f"vatsum:{role}", f"linevat:{role}:{j}")
            if bad(f"vat:{role}") and bad(f"vatsum:{role}"):
                attach(f"vatsum:{role}", f"vat:{role}")

    def run(self):
        self.precheck()
        self.rule1()
        self.rule2()
        self.rule3()
        self.rule4_12()
        self.rule7()
        self.rule8()
        self.rule9()
        self.rule10()
        self.rule11()
        self.group()
        return self.f


def worst(statuses):
    statuses = [s for s in statuses if s]
    return min(statuses, key=PRIORITY.index) if statuses else ABSENT


def compare(docs: Dict[str, dict]) -> dict:
    """Главная функция. docs: {"zayavka": Document, "transport": Document, "schet": Document} (dict или pydantic)."""
    docs = {r: (d.model_dump() if hasattr(d, "model_dump") else d) for r, d in docs.items()}
    for r in ROLES:
        docs.setdefault(r, {})
    ch = Checker(docs)
    findings = ch.run()
    problems = [f for f in findings if f.status in PROBLEM]
    problems.sort(key=lambda f: (PRIORITY.index(f.status), f.rule))
    rules = {}
    for n in RULES:
        st = [f.status for f in findings if f.rule == n]
        st += [d.status for f in findings for d in f.dependents if d.rule == n]
        rules[n] = worst(st)
    if any(p.status == BAD for p in problems):
        verdict = VERDICT_BAD
    elif problems:
        verdict = VERDICT_CHECK
    else:
        verdict = VERDICT_OK
    return {
        "verdict": verdict,
        "transport_type": ch.ttype,
        "labels": ch.label,
        "problems": [p.to_dict() for p in problems],
        "checks": [f.to_dict() for f in findings],
        "rules": {n: rules[n] for n in sorted(rules)},
    }


def main():
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    docs = json.loads(open(sys.argv[1], encoding="utf-8").read())
    res = compare(docs)
    print(res["verdict"])
    for p in res["problems"]:
        vals = "; ".join(f"{k}: {v}" for k, v in p["values"].items())
        print(f"- [{p['status']}] правило {p['rule']}: {p['what']} ({vals}) {p['note']}")
        for d in p["dependents"]:
            print(f"    зависит: {d['what']} [{d['status']}]")


if __name__ == "__main__":
    main()
