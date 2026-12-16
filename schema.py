"""Схема полей для чтения документов и нормализация значений.

Одна схема на все четыре документа (заявка, накладная З-2, ТТН, счёт на оплату): модель сама
определяет тип документа, а поля, которых нет в этой форме, помечает «нет в документе».
Так модели не нужно передавать имя файла.

Каждое поле: value (как напечатано), quote (цитата из документа), status.
Нормализация чисел, дат, БИН и веса делается здесь, обычным кодом, а не моделью.
"""
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import List, Literal, Optional

from pydantic import BaseModel, Field as PField

STATUS_READ = "прочитано"
STATUS_ABSENT = "нет в документе"
STATUS_UNREADABLE = "не удалось прочитать"
Status = Literal["прочитано", "нет в документе", "не удалось прочитать"]
DocType = Literal["заявка", "накладная З-2", "ТТН", "счёт на оплату", "другое"]


class Field(BaseModel):
    value: str = PField(description="Значение ровно как напечатано. Пусто, если статус не «прочитано».")
    quote: str = PField(description="Короткая цитата из документа, где стоит значение. Пусто, если статус не «прочитано».")
    status: Status


class Item(BaseModel):
    line_no: Field
    name: Field
    unit: Field
    qty: Field = PField(description="Количество. В З-2 — колонка «отпущено».")
    price: Field = PField(description="Цена за единицу")
    sum: Field = PField(description="Сумма строки (в З-2 — «Сумма с НДС»)")
    vat: Field = PField(description="НДС строки (только если есть такая колонка)")
    weight: Field = PField(description="Масса брутто строки (ТТН)")


class Document(BaseModel):
    doc_type: DocType
    number: Field = PField(description="Номер документа")
    date: Field = PField(description="Дата документа (в З-2 — «Дата составления»)")
    basis_number: Field = PField(description="Номер заявки-основания (в счёте строка «Договор:», в ТТН «Основание»)")
    basis_date: Field = PField(description="Дата заявки-основания")
    supplier_name: Field = PField(description="Поставщик / отправитель / грузоотправитель / бенефициар")
    supplier_bin: Field
    buyer_name: Field = PField(description="Покупатель / получатель / грузополучатель")
    buyer_bin: Field
    carrier_name: Field = PField(description="Перевозчик (ТТН)")
    carrier_bin: Field
    items: List[Item]
    total: Field = PField(description="Итоговая сумма документа (в счёте «Итого», в З-2 итог «Сумма с НДС»)")
    total_vat: Field = PField(description="НДС итого (в счёте «В том числе НДС»). Если напечатано «Без НДС» — так и пиши.")
    total_words: Field = PField(description="Сумма прописью (в счёте «Всего к оплате: …», в З-2 «на сумму (прописью)»)")
    weight_total: Field = PField(description="Общий вес брутто вместе с единицей, как напечатано")
    receiver_signature: Field = PField(
        description="Подпись получателя (З-2 «Запасы получил», ТТН «Груз получил»). value: «есть» или «нет».")


HEADER_FIELDS = ["number", "date", "basis_number", "basis_date", "supplier_name", "supplier_bin", "buyer_name",
                 "buyer_bin", "carrier_name", "carrier_bin", "total", "total_vat", "total_words", "weight_total",
                 "receiver_signature"]
ITEM_FIELDS = ["name", "unit", "qty", "price", "sum", "vat", "weight"]

# --------------------------------------------------------------- нормализация (обычный код)
MONTHS = {"январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5, "июн": 6, "июл": 7, "август": 8,
          "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12}


def norm_number(s: Optional[str]) -> Optional[Decimal]:
    """«1 250 000,00», «1 250 000.00», «1250000», «2 450,00 ₸» -> Decimal."""
    if s is None:
        return None
    t = re.sub(r"[^\d,.\-]", "", s.replace(" ", " "))
    if not t:
        return None
    if "," in t and "." in t:
        t = t.replace(",", "") if t.rfind(".") > t.rfind(",") else t.replace(".", "").replace(",", ".")
    elif "," in t:
        t = t.replace(",", ".")
    try:
        return Decimal(t)
    except InvalidOperation:
        return None


def norm_date(s: Optional[str]) -> Optional[date]:
    """«05.01.2027», «5 января 2027 г.» -> date."""
    if not s:
        return None
    m = re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", s)
    if m:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    m = re.search(r"(\d{1,2})\s+([а-яё]+)\s+(\d{4})", s.lower())
    if m:
        for stem, mon in sorted(MONTHS.items(), key=lambda kv: -len(kv[0])):
            if m.group(2).startswith(stem):
                return date(int(m.group(3)), mon, int(m.group(1)))
    return None


def norm_bin(s: Optional[str]) -> Optional[str]:
    if not s:
        return None
    d = re.sub(r"\D", "", s)
    return d or None


def norm_weight_kg(s: Optional[str]) -> Optional[Decimal]:
    """«20 т» -> 20000, «20 000 кг» / «20 000» -> 20000."""
    if not s:
        return None
    n = norm_number(s)
    if n is None:
        return None
    low = s.lower()
    if re.search(r"\d\s*т\b|\bтонн", low) and "кг" not in low:
        return n * 1000
    return n


def norm_name(s: Optional[str]) -> Optional[str]:
    """ТОО «Тест-Астық» = «Тест-Астық» ТОО = ТОО "Тест-Астық"."""
    if not s:
        return None
    words = re.findall(r"[\wәғқңөұүһі\-]+", s.lower())
    words = [w for w in words if w not in {"тоо", "ип", "ао"}]
    return " ".join(sorted(words))


# латинские буквы, которые на бумаге выглядят как кириллица: М400 и M400 на фото не различить
HOMOGLYPHS = str.maketrans("aceopxykmtbhABCEHKMOPTXY", "асеорхукмтвнАВСЕНКМОРТХУ")


def norm_text(s: Optional[str]) -> Optional[str]:
    if not s:
        return None
    return re.sub(r"\s+", " ", s.strip().translate(HOMOGLYPHS).lower().replace("ё", "е"))
