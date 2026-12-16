"""Чтение «идеальной модели» из kits/answer_key.json — для тестов сверки без нейросети.

Значения пишутся так, как они напечатаны в документах (1 100 000,00; 03.12.2026; «20 т»),
чтобы через сверку проходили и нормализация, и правила. Нечитаемые поля из ключа получают статус
«не удалось прочитать», поля, которых нет в форме, — «нет в документе».
"""
from datetime import date
from decimal import Decimal

import schema as S

DOC_TYPE = {"zayavka": "заявка", "nakladnaya": "накладная З-2", "ttn": "ТТН", "schet": "счёт на оплату"}


def F(value):
    if value is None:
        return {"value": "", "quote": "", "status": S.STATUS_ABSENT}
    return {"value": str(value), "quote": "", "status": S.STATUS_READ}


def money(v):
    if v is None:
        return None
    q = Decimal(str(v)).quantize(Decimal("0.01"))
    return f"{q:,.2f}".replace(",", " ").replace(".", ",")


def qty(v):
    return None if v is None else str(Decimal(str(v)).normalize()) if "." in str(v) else str(v)


def dt(v):
    return None if v is None else date.fromisoformat(v).strftime("%d.%m.%Y")


def weight(v, display="kg"):
    if v is None:
        return None
    w = Decimal(str(v))
    if display == "t":
        return f"{(w / 1000).normalize():f} т".replace(".", ",")
    return f"{int(w):,} кг".replace(",", " ")


def key_reading(kit, doc):
    d = kit["documents"][doc]
    sup = d.get("supplier") or d.get("shipper")
    buy = d.get("buyer") or d.get("consignee")
    r = {f: F(None) for f in S.HEADER_FIELDS}
    r["doc_type"] = DOC_TYPE[doc]
    r["number"] = F(d["number"])
    r["date"] = F(dt(d["date"]))
    r["supplier_name"], r["supplier_bin"] = F(sup["name"]), F(sup["bin"])
    r["buyer_name"], r["buyer_bin"] = F(buy["name"]), F(buy["bin"])
    if doc in ("ttn", "schet"):
        r["basis_number"] = F(d.get("basis_number"))
        r["basis_date"] = F(dt(d.get("basis_date")))
    if doc == "ttn":
        r["carrier_name"], r["carrier_bin"] = F(d["carrier"]["name"]), F(d["carrier"]["bin"])
    if doc in ("zayavka", "nakladnaya", "schet"):
        r["total"] = F(money(d.get("total")))
    if doc == "nakladnaya":
        r["total_vat"] = F(money(d["total_vat"]) if d["vat_mode"] == "с НДС" else "Без НДС")
        r["total_words"] = F(d["total_words"])
    if doc == "schet":
        r["total_vat"] = F(money(d["vat"]) if d["vat_mode"] == "с НДС" else "Без НДС")
        r["total_words"] = F(d["total_words"])
    if doc in ("zayavka", "ttn"):
        r["weight_total"] = F(weight(d.get("weight_kg"), d.get("weight_display", "kg")))
    if doc in ("nakladnaya", "ttn"):
        r["receiver_signature"] = F("есть" if d["receiver_signed"] else "нет")
    items = []
    for n, it in enumerate(d["items"], 1):
        e = {f: F(None) for f in S.ITEM_FIELDS}
        e["line_no"] = F(n)
        e["name"], e["unit"], e["qty"] = F(it["name"]), F(it["unit"]), F(qty(it["qty"]))
        if doc in ("zayavka", "nakladnaya", "schet"):
            e["price"] = F(money(it.get("price")))
            e["sum"] = F(money(it.get("sum")))
        if doc == "nakladnaya":
            e["vat"] = F(money(it["vat"]) if d["vat_mode"] == "с НДС" else "Без НДС")
        if doc == "ttn":
            e["weight"] = F(weight(it.get("weight_kg")))
        items.append(e)
    r["items"] = items
    for u in kit["unreadable"]:
        if u["doc"] == doc:
            r[u["field"]] = {"value": "", "quote": "", "status": S.STATUS_UNREADABLE}
    return r


def kit_readings(kit):
    """{"zayavka": ..., "transport": ..., "schet": ...} для compare.compare()."""
    return {"zayavka": key_reading(kit, "zayavka"), "transport": key_reading(kit, kit["transport_doc"]),
            "schet": key_reading(kit, "schet")}
