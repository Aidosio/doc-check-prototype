#!/usr/bin/env python3
"""Сравнение результата extract.py с kits/answer_key.json по каждому полю.

    python eval_extract.py --estimate                 # только примерная цена, без вызовов API
    python eval_extract.py --models opus haiku        # прогон (нужен ANTHROPIC_API_KEY)
    python eval_extract.py --models haiku --kits C01  # отдельные комплекты

По умолчанию берёт комплекты для настройки промпта: C01 C03 C05 E02 U01 и все папки kits_phone/<ID>/
(фото распечатанных комплектов: kits_phone/C01/schet.jpg, kits_phone/C01/schet_2.jpg и т. п.).
Остальные комплекты оставлены для финального теста: без --final они не запускаются.

По умолчанию чтение через подписку Claude (Claude Code), локальный тест. Через API: --backend api.

Ответы модели кэшируются в results/<модель>/<источник>/<ID>/<документ>.json, повторный запуск не платит
второй раз (--force, чтобы перечитать). Отчёт: results/extract_eval.md.
"""
import argparse
import json
import math
import re
import time
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from PIL import Image

import schema as S

ROOT = Path(__file__).resolve().parent
TUNE_KITS = ["C01", "C03", "C05", "E02", "U01"]
DOC_NAMES = ["zayavka", "nakladnaya", "ttn", "schet"]
DOC_RU = {"zayavka": "заявка", "nakladnaya": "накладная", "ttn": "ТТН", "schet": "счёт"}
MODEL_IDS = {"opus": "claude-opus-5-5", "haiku": "claude-haiku-5-5"}

READ, ABSENT, UNREAD = S.STATUS_READ, S.STATUS_ABSENT, S.STATUS_UNREADABLE


# ------------------------------------------------------------------ ожидаемые значения из ключа
def exp_field(value, kind):
    return {"status": READ if value is not None else ABSENT, "value": value, "kind": kind}


def expected_doc(kit, doc):
    d = kit["documents"][doc]
    A = lambda kind="text": {"status": ABSENT, "value": None, "kind": kind}  # noqa: E731
    h = {f: A() for f in S.HEADER_FIELDS}
    h["number"] = exp_field(d["number"], "code")
    h["date"] = exp_field(d["date"], "date")
    sup = d.get("supplier") or d.get("shipper")
    buy = d.get("buyer") or d.get("consignee")
    h["supplier_name"] = exp_field(sup["name"], "party")
    h["supplier_bin"] = exp_field(sup["bin"], "bin")
    h["buyer_name"] = exp_field(buy["name"], "party")
    h["buyer_bin"] = exp_field(buy["bin"], "bin")
    if doc in ("ttn", "schet"):
        h["basis_number"] = exp_field(d["basis_number"], "code")
        h["basis_date"] = exp_field(d["basis_date"], "date")
    if doc == "ttn":
        h["carrier_name"] = exp_field(d["carrier"]["name"], "party")
        h["carrier_bin"] = exp_field(d["carrier"]["bin"], "bin")
    if doc in ("zayavka", "nakladnaya", "schet"):
        h["total"] = exp_field(d.get("total"), "money")
    if doc == "nakladnaya":
        h["total_vat"] = exp_field(d["total_vat"] if d["vat_mode"] == "с НДС" else "Без НДС", "vat")
        h["total_words"] = exp_field(d["total_words"], "words")
    if doc == "schet":
        h["total_vat"] = exp_field(d["vat"] if d["vat_mode"] == "с НДС" else "Без НДС", "vat")
        h["total_words"] = exp_field(d["total_words"], "words")
    if doc in ("zayavka", "ttn"):
        h["weight_total"] = exp_field(d["weight_kg"], "weight")
    if doc in ("nakladnaya", "ttn"):
        h["receiver_signature"] = exp_field("есть" if d["receiver_signed"] else "нет", "sign")
    for u in kit["unreadable"]:
        if u["doc"] == doc:
            h[u["field"]]["status"] = UNREAD
    items = []
    for it in d["items"]:
        e = {f: A() for f in S.ITEM_FIELDS}
        e["name"] = exp_field(it["name"], "item")
        e["unit"] = exp_field(it["unit"], "unit")
        e["qty"] = exp_field(it["qty"], "money")
        if doc in ("zayavka", "nakladnaya", "schet"):
            e["price"] = exp_field(it.get("price"), "money")
            e["sum"] = exp_field(it.get("sum"), "money")
        if doc == "nakladnaya":
            e["vat"] = exp_field(it["vat"] if d["vat_mode"] == "с НДС" else "Без НДС", "vat")
        if doc == "ttn":
            e["weight"] = exp_field(it["weight_kg"], "money")
        items.append(e)
    return h, items


# ------------------------------------------------------------------ сравнение значений
def same(kind, exp, got):
    if got is None:
        return False
    if kind == "money":
        return S.norm_number(got) == Decimal(str(exp))
    if kind == "vat":
        if str(exp).lower().startswith("без"):
            return "без ндс" in got.lower()
        return S.norm_number(got) == Decimal(str(exp))
    if kind == "date":
        d = S.norm_date(got)
        return d is not None and d.isoformat() == exp
    if kind == "bin":
        return S.norm_bin(got) == S.norm_bin(exp)
    if kind == "party":
        return S.norm_name(got) == S.norm_name(exp)
    if kind == "weight":
        return S.norm_weight_kg(got) == Decimal(str(exp))
    if kind == "code":
        return re.sub(r"\s", "", got) == re.sub(r"\s", "", exp)
    if kind == "sign":
        return got.strip().lower() == exp
    squash = lambda s: re.sub(r"[\s.,]+", " ", S.norm_text(s)).strip()  # noqa: E731
    return squash(got) == squash(exp)


def judge(e, g):
    """Вернуть категорию: верно / неверное значение / выдумано / пропущено / неверный статус."""
    gs = g["status"] if g else ABSENT
    gv = g["value"] if g else ""
    if e["status"] == READ:
        if gs != READ:
            return "пропущено"
        return "верно" if same(e["kind"], e["value"], gv) else "неверное значение"
    if gs == READ:
        return "выдумано"
    return "верно" if gs == e["status"] else "неверный статус"


def compare(kit, doc, result):
    h_exp, i_exp = expected_doc(kit, doc)
    got = result["document"]
    rows = []
    for f, e in h_exp.items():
        rows.append((f, e, got[f], judge(e, got[f])))
    gi = got["items"]
    for k, e_item in enumerate(i_exp):
        g_item = gi[k] if k < len(gi) else None
        for f, e in e_item.items():
            g = g_item[f] if g_item else None
            rows.append((f"items[{k}].{f}", e, g, judge(e, g)))
    for k in range(len(i_exp), len(gi)):
        rows.append((f"items[{k}]", {"status": ABSENT, "value": None}, {"status": READ, "value": gi[k]["name"]["value"]},
                     "выдумано"))
    return rows


# ------------------------------------------------------------------ комплекты
def collect_jobs(kits_arg, final):
    key = json.loads((ROOT / "kits/answer_key.json").read_text(encoding="utf-8"))
    by_id = {k["id"]: k for k in key["kits"]}
    ids = kits_arg or TUNE_KITS
    if not final:
        bad = [i for i in ids if i not in TUNE_KITS]
        if bad:
            raise SystemExit(f"{bad} оставлены для финального теста. Запускать только с --final.")
    jobs = []
    for kid in ids:
        kit = by_id[kid]
        jobs.append(("kits", kit, {d: [ROOT / "kits" / kid / f for f in files] for d, files in kit["files"].items()}))
    phone = ROOT / "kits_phone"
    if phone.exists() and not kits_arg:
        for kdir in sorted(p for p in phone.iterdir() if p.is_dir()):
            if kdir.name not in by_id:
                continue
            if not final and kdir.name not in TUNE_KITS:
                print(f"kits_phone/{kdir.name}: пропущен, оставлен для финального теста")
                continue
            files = {}
            for doc in DOC_NAMES:
                ps = sorted(p for p in kdir.iterdir() if p.stem.split("_")[0] == doc
                            and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".pdf"))
                if ps:
                    files[doc] = ps
            if files:
                jobs.append(("kits_phone", by_id[kdir.name], files))
    return jobs


# ------------------------------------------------------------------ оценка цены без API
def est_input_tokens(paths):
    total = 600 + 2500  # промпт + схема
    for p in paths:
        if p.suffix.lower() == ".pdf":
            pages = max(1, len(re.findall(rb"/Type\s*/Page[^s]", p.read_bytes())))
            total += pages * 2300  # картинка страницы + текст
        else:
            w, h = Image.open(p).size
            k = min(1.0, 1568 / max(w, h))
            total += math.ceil(w * k * h * k / 750)
    return total


def est_output_tokens(kit, doc, model):
    n_items = len(kit["documents"][doc]["items"])
    out = 15 * 45 + n_items * 8 * 40 + 150
    return out + (2500 if model == "claude-opus-5-5" else 1200)  # размышления


def estimate(jobs, models):
    from extract import PRICES
    print("Примерная цена (оценка, без вызовов API):")
    grand = Decimal(0)
    for m in models:
        mid = MODEL_IDS.get(m, m)
        pin, pout = PRICES[mid]
        tot_in = tot_out = 0
        for _, kit, files in jobs:
            for doc, paths in files.items():
                tot_in += est_input_tokens(paths)
                tot_out += est_output_tokens(kit, doc, mid)
        cost = (Decimal(tot_in) * pin + Decimal(tot_out) * pout) / 1_000_000
        grand += cost
        print(f"  {mid}: {len(jobs)} компл., ~{tot_in:,} вход / ~{tot_out:,} выход токенов ≈ ${cost:.2f}"
              f" (≈ ${cost / max(1, len(jobs)):.3f} на комплект)")
    print(f"  Итого за один прогон ≈ ${grand:.2f}")
    return grand


# ------------------------------------------------------------------ прогон
def run(jobs, models, force, effort, backend="api"):
    from extract import extract, extract_cli
    fn = extract_cli if backend == "cli" else extract
    out = defaultdict(list)
    for m in models:
        mid = MODEL_IDS.get(m, m)
        tag = mid if backend == "api" else f"{mid}@подписка"
        for src, kit, files in jobs:
            kit_rows, secs, cost = [], 0.0, 0.0
            for doc, paths in files.items():
                cache = ROOT / "results" / (mid if backend == "api" else f"{mid}-cli") / src / kit["id"] / f"{doc}.json"
                if cache.exists() and not force:
                    res = json.loads(cache.read_text(encoding="utf-8"))
                else:
                    try:
                        res = fn([str(p) for p in paths], mid, effort)
                    except Exception as e:  # noqa: BLE001
                        print(f"  {mid} {src}/{kit['id']}/{doc}: ошибка {e}")
                        continue
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    cache.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
                secs += res["seconds"]
                cost += res["cost_usd"] if backend == "api" else (res.get("api_equivalent_usd") or 0)
                for f, e, g, verdict in compare(kit, doc, res):
                    kit_rows.append({"doc": doc, "field": f, "expected": e, "got": g, "verdict": verdict})
            out[tag].append({"src": src, "kit": kit["id"], "rows": kit_rows, "seconds": secs, "cost": cost})
            print(f"  {tag} {src}/{kit['id']}: готово, {secs:.0f} с, ${cost:.3f}")
    return out


def fmt(v):
    if not v:
        return "—"
    s = v.get("value")
    st = v.get("status")
    if st != READ:
        return f"«{st}»"
    return f"{s}"


def report(out):
    lines = ["# Чтение наших комплектов (настройка промпта)", "",
             f"Дата: {time.strftime('%d.%m.%Y %H:%M')}. Сравнение по полям с kits/answer_key.json.", ""]
    for mid, kits in out.items():
        rows = [r for k in kits for r in k["rows"]]
        n = len(rows)
        cnt = defaultdict(int)
        for r in rows:
            cnt[r["verdict"]] += 1
        errors = n - cnt["верно"]
        lines += [f"## {mid}", "",
                  "| Комплект | Полей | Верно, % | Ошибки | Из них выдумано | Время, с | Цена, $ |",
                  "|---|---|---|---|---|---|---|"]
        for k in kits:
            kn = len(k["rows"])
            kc = sum(1 for r in k["rows"] if r["verdict"] == "верно")
            kv = sum(1 for r in k["rows"] if r["verdict"] == "выдумано")
            lines.append(f"| {k['src']}/{k['kit']} | {kn} | {100 * kc / max(1, kn):.1f} | {kn - kc} | {kv} |"
                         f" {k['seconds']:.0f} | {k['cost']:.3f} |")
        nk = max(1, len(kits))
        lines += [f"| **Всего** | {n} | **{100 * cnt['верно'] / max(1, n):.1f}** | {errors} | {cnt['выдумано']} |"
                  f" {sum(k['seconds'] for k in kits) / nk:.0f} на компл. | {sum(k['cost'] for k in kits) / nk:.3f} на компл. |",
                  "", "Ошибки по видам: " + ", ".join(f"{v} {cnt[v]}" for v in
                                                    ("неверное значение", "пропущено", "выдумано", "неверный статус")), "",
                  "Неверные поля (в документе → прочитала модель):", ""]
        for k in kits:
            for r in k["rows"]:
                if r["verdict"] != "верно":
                    e = r["expected"]
                    ev = f"«{e['status']}»" if e["status"] != READ else str(e["value"])
                    lines.append(f"- {k['src']}/{k['kit']} · {DOC_RU[r['doc']]} · `{r['field']}` · {r['verdict']}: "
                                 f"{ev} → {fmt(r['got'])}")
        lines.append("")
    txt = "\n".join(lines)
    (ROOT / "results").mkdir(exist_ok=True)
    (ROOT / "results" / "extract_eval.md").write_text(txt, encoding="utf-8")
    print(txt)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", default=["opus", "haiku"])
    ap.add_argument("--kits", nargs="*")
    ap.add_argument("--final", action="store_true", help="разрешить комплекты финального теста")
    ap.add_argument("--estimate", action="store_true", help="только оценка цены")
    ap.add_argument("--force", action="store_true", help="не брать ответы из кэша")
    ap.add_argument("--effort", default="medium")
    ap.add_argument("--backend", choices=["api", "cli"], default="cli",
                    help="cli = локальный тест через Claude Code и подписку (цена в отчёте — расчётная по API)")
    ap.add_argument("--report-only", action="store_true", help="пересчитать отчёт по кэшу без API")
    a = ap.parse_args()
    jobs = collect_jobs(a.kits, a.final)
    if a.estimate:
        estimate(jobs, a.models)
        return
    if a.report_only:
        import os
        os.environ.setdefault("ANTHROPIC_API_KEY", "")
    report(run(jobs, a.models, a.force, a.effort, a.backend))


if __name__ == "__main__":
    main()
