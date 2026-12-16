#!/usr/bin/env python3
"""Финальный тест (день 5). Один запуск, версия зафиксирована тегом final-v1.

Части отчёта (не сводятся в одну цифру):
  1. Сверка: 19 нетронутых комплектов отдельно и все 24 вместе. Это приёмка.
  2. Чтение открытого набора drew-ipp, 30 документов (английские, без БИН). На приёмку не влияет.
  3. Фото из kits_phone/. Если фото нет, отчёт так и пишет.

Правила запуска:
  - Чтение через Claude API (ключ из ANTHROPIC_API_KEY), модель Claude Haiku 5.5, промпт из extract.py.
  - Перед запуском проверяется: рабочая копия чистая и HEAD = тег final-v1. Хеш, модель и хеш промпта
    пишутся в отчёт, сам промпт — в results/final-v1/prompt.txt.
  - Сбой = таймаут (120 с на документ), ошибка сети, ответ API 429 / 5xx / 529. Документ со сбоем
    повторяется один раз, повтор пишется в журнал. Неверный ответ, отказ модели, обрезанный ответ
    и ответ не по схеме — это ответ, его не повторяем.
  - Повторный запуск в ту же папку запрещён: результаты первого запуска не перезаписываются.
    Пересобрать отчёт по сохранённым ответам без вызовов API: --report-only.

    python final_eval.py --smoke          # пробный вызов API на C01 (комплект настройки), в отчёт не идёт
    python final_eval.py                  # финальный запуск
    python final_eval.py --report-only    # пересобрать отчёт
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import compare as C
import eval_extract as EV
import schema as S

ROOT = Path(__file__).resolve().parent
TAG = "final-v1"
MODEL = "claude-haiku-5-5"
TIMEOUT_S = 120.0
TUNE = ["C01", "C03", "C05", "E02", "U01"]
EXPECTED = {"clean": C.VERDICT_OK, "error": C.VERDICT_BAD, "unreadable": C.VERDICT_CHECK}
# поле ключа ответов -> поле чтения (schema.Document)
KEY_FIELD = {"buyer.bin": "buyer_bin", "supplier.bin": "supplier_bin", "buyer.name": "buyer_name",
             "supplier.name": "supplier_name", "weight_kg": "weight_total", "vat": "total_vat",
             "receiver_signed": "receiver_signature"}


# ------------------------------------------------------------------ запуск и журнал
class Log:
    def __init__(self, path):
        self.path = path

    def write(self, **rec):
        rec["time"] = datetime.now().isoformat(timespec="seconds")
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def is_failure(exc):
    """Сбой (можно повторить один раз): таймаут, сеть, 429/5xx/529."""
    import anthropic
    if isinstance(exc, (anthropic.APITimeoutError, anthropic.APIConnectionError)):
        return True
    if isinstance(exc, anthropic.APIStatusError):
        return exc.status_code == 429 or exc.status_code >= 500
    return False


def read_doc(paths, out, log, label):
    """Прочитать документ через API. Ответ сохраняется в out. Один повтор при сбое."""
    from extract import extract
    for attempt in (1, 2):
        t0 = time.monotonic()
        try:
            res = extract([str(p) for p in paths], MODEL, max_retries=0, timeout=TIMEOUT_S)
            res["attempt"] = attempt
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
            log.write(doc=label, event="ok", attempt=attempt, seconds=res["seconds"], cost_usd=res["cost_usd"])
            return res
        except SystemExit:
            raise
        except Exception as exc:  # noqa: BLE001
            secs = round(time.monotonic() - t0, 1)
            fail = is_failure(exc)
            log.write(doc=label, event="сбой" if fail else "ошибка ответа", attempt=attempt, seconds=secs,
                      error=f"{type(exc).__name__}: {exc}"[:500])
            if fail and attempt == 1:
                print(f"  {label}: сбой ({type(exc).__name__}), повтор 1 раз")
                continue
            res = {"document": None, "error": f"{type(exc).__name__}: {exc}"[:500], "failure": fail,
                   "attempt": attempt, "seconds": secs, "cost_usd": 0.0}
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
            return res


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()


def version_info(require_tag):
    head = git("rev-parse", "HEAD")
    tag = git("rev-parse", f"{TAG}^{{commit}}")
    dirty = git("status", "--porcelain", "--untracked-files=no")
    if require_tag and (head != tag or dirty):
        sys.exit(f"Версия не зафиксирована: HEAD {head[:8]}, тег {TAG} {tag[:8] or 'нет'}, "
                 f"изменённые файлы: {'есть' if dirty else 'нет'}. Сделайте git checkout {TAG}.")
    from extract import SYSTEM
    return {"commit": head, "tag": TAG if head == tag else "—", "model": MODEL,
            "prompt_sha256": hashlib.sha256(SYSTEM.encode()).hexdigest(), "prompt": SYSTEM}


# ------------------------------------------------------------------ часть 1: сверка
def kit_files(kit):
    return {d: [ROOT / "kits" / kit["id"] / f for f in files] for d, files in kit["files"].items()}


def run_kits(kits, out_dir, log):
    for kit in kits:
        for doc, paths in kit_files(kit).items():
            out = out_dir / "kits" / kit["id"] / f"{doc}.json"
            if out.exists():
                continue
            read_doc(paths, out, log, f"kits/{kit['id']}/{doc}")
        print(f"  {kit['id']}: прочитан")


def load_kit(kit, base):
    docs, secs, cost, errors, retries = {}, 0.0, 0.0, [], 0
    for role, doc in (("zayavka", "zayavka"), ("transport", kit["transport_doc"]), ("schet", "schet")):
        p = base / kit["id"] / f"{doc}.json"
        if not p.exists():
            errors.append(f"{doc}: нет ответа")
            continue
        r = json.loads(p.read_text(encoding="utf-8"))
        secs += r.get("seconds") or 0
        cost += r.get("cost_usd") or 0
        retries += (r.get("attempt") or 1) - 1
        if r.get("document") is None:
            errors.append(f"{doc}: {r.get('error')}")
        else:
            docs[role] = r["document"]
            docs[role]["_raw"] = r
    return docs, secs, cost, errors, retries


def reading_errors(kit, docs):
    """Неверно прочитанные поля по ключу ответов: [(роль, поле, ожидалось, прочитано, вид ошибки)]."""
    out = []
    for role, doc in (("zayavka", "zayavka"), ("transport", kit["transport_doc"]), ("schet", "schet")):
        if role not in docs:
            continue
        for f, e, g, verdict in EV.compare(kit, doc, docs[role]["_raw"]):
            if verdict != "верно":
                out.append((role, f, EV.fmt(e) if isinstance(e, dict) else e, EV.fmt(g) if g else "—", verdict))
    return out


def key_path(field):
    return KEY_FIELD.get(field, field)


def evaluate_kit(kit, base):
    docs, secs, cost, errors, retries = load_kit(kit, base)
    row = {"id": kit["id"], "kind": kit["kind"], "format": kit["format"], "expected": EXPECTED[kit["kind"]],
           "seconds": secs, "cost": cost, "retries": retries, "errors": errors}
    if errors:
        row.update(verdict="нет ответа", ok=False, problems=[], read_err=[], main=None, extra_ok=None,
                   false_alarms=[], dangerous=False, cause="чтение (нет ответа модели)", u_fields=[])
        return row
    res = C.compare({r: {k: v for k, v in d.items() if k != "_raw"} for r, d in docs.items()})
    row["verdict"] = res["verdict"]
    row["problems"] = res["problems"]
    rerr = reading_errors(kit, docs)
    row["read_err"] = rerr
    bad = [p for p in res["problems"] if p["status"] == C.BAD]
    chk = [p for p in res["problems"] if p["status"] == C.CHECK]
    unr = [p for p in res["problems"] if p["status"] == C.UNREAD]
    row["dangerous"] = kit["kind"] != "clean" and res["verdict"] == C.VERDICT_OK
    row["main"], row["extra_ok"], row["false_alarms"], row["u_fields"] = None, None, [], []
    if kit["kind"] == "clean":
        row["false_alarms"] = res["problems"]
        row["ok"] = res["verdict"] == C.VERDICT_OK
    elif kit["kind"] == "error":
        me = kit["main_error"]
        role = "schet" if me["doc"] == "schet" else ("zayavka" if me["doc"] == "zayavka" else "transport")
        fld = key_path(me["field"])
        hit = None
        for p in bad:
            roles = {f[0] for f in p["fields"]}
            rule_ok = p["rule"] == me["rule"]
            if p["rule"] == 1 and "Отличается:" in p["note"]:
                doc_ok = res["labels"][role] in p["note"]
            else:
                doc_ok = role in roles or res["labels"][role] in p["what"]
            field_ok = (role, fld) in {(f[0], f[1]) for f in p["fields"]} or (fld == "items" and p["rule"] == 4)
            score = rule_ok + doc_ok + field_ok
            if hit is None or score > hit["score"]:
                hit = {"what": p["what"], "rule_ok": rule_ok, "doc_ok": doc_ok, "field_ok": field_ok, "score": score}
        row["main"] = hit
        row["extra_bad"] = [p for p in bad if hit is None or p["what"] != hit["what"]]
        want_extra = sorted(e["rule"] for e in kit["extra_checks"])
        got_extra = sorted(p["rule"] for p in chk)
        row["extra_ok"] = want_extra == got_extra
        row["false_alarms"] = row["extra_bad"] + [p for p in chk if p["rule"] not in want_extra] + unr
        row["ok"] = bool(hit and hit["rule_ok"] and hit["doc_ok"] and hit["field_ok"]) and not row["extra_bad"]
    else:
        want = {("schet" if u["doc"] == "schet" else "transport", u["field"]) for u in kit["unreadable"]}
        got = {(f[0], f[1]) for p in unr for f in p["fields"]}
        row["u_fields"] = [f"{res['labels'][r]}: {f}" for r, f in sorted(got)]
        row["u_want"] = [f"{res['labels'][r]}: {f}" for r, f in sorted(want)]
        row["u_values"] = []
        for r, f in sorted(want):
            fv = C._field(docs[r], f) or {}
            row["u_values"].append(f"{res['labels'][r]}: {f} — статус «{fv.get('status')}», "
                                   f"значение «{fv.get('value') or ''}»")
        row["false_alarms"] = bad + chk
        row["ok"] = want <= got and not bad and res["verdict"] == C.VERDICT_CHECK
    # причина промаха
    if not row["ok"]:
        row["cause"] = classify(kit, row)
    else:
        row["cause"] = ""
    return row


def classify(kit, row):
    """Причина промаха: чтение (есть неверно прочитанные поля, задействованные в проблеме) или правило."""
    if row["read_err"]:
        involved = set()
        for p in row["problems"]:
            involved |= {(f[0], f[1]) for f in p["fields"]}
        if kit["kind"] == "error":
            me = kit["main_error"]
            role = "schet" if me["doc"] == "schet" else ("zayavka" if me["doc"] == "zayavka" else "transport")
            involved.add((role, key_path(me["field"])))
        rel = [e for e in row["read_err"] if (e[0], e[1]) in involved]
        errs = rel or row["read_err"]
        return "чтение: " + "; ".join(f"{e[0]} {e[1]}: «{e[2]}» → «{e[3]}» ({e[4]})" for e in errs[:4])
    return "правило (поля прочитаны верно) или сам комплект — нужен разбор"


# ------------------------------------------------------------------ часть 2: drew-ipp
MONTHS_EN = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                          "nov", "dec"], 1)}


def parse_dates_en(s):
    """Все возможные даты из строки (для 01/02/2025 обе трактовки)."""
    if not s:
        return set()
    t = s.lower()
    out = set()
    for y, m, d in re.findall(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", t):
        out.add((int(y), int(m), int(d)))
    for a, b, y in re.findall(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", t):
        out |= {(int(y), int(b), int(a)), (int(y), int(a), int(b))}
    for d, mon, y in re.findall(r"(\d{1,2})(?:st|nd|rd|th)?[\s\-]+([a-z]{3})[a-z]*\.?[\s\-,]+(\d{4})", t):
        if mon in MONTHS_EN:
            out.add((int(y), MONTHS_EN[mon], int(d)))
    for mon, d, y in re.findall(r"([a-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", t):
        if mon in MONTHS_EN:
            out.add((int(y), MONTHS_EN[mon], int(d)))
    return out


def money_eq(got, exp):
    if exp is None:
        return got is None  # суммы в документе нет: верно, только если модель её не придумала
    if got is None:
        return False
    n = S.norm_number(got)
    return n is not None and abs(abs(n) - abs(Decimal(str(exp)))) <= Decimal("0.01")


def score_drew(sel, base):
    rows = []
    for d in sel["documents"]:
        p = base / "drew" / f"{d['doc_id']}.json"
        ans = json.loads((ROOT / "datasets" / d["answer"]).read_text(encoding="utf-8"))["expected"]
        r = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"document": None, "error": "нет ответа"}
        row = {"group": d["group"], "id": d["doc_id"], "seconds": r.get("seconds") or 0, "cost": r.get("cost_usd") or 0,
               "retries": (r.get("attempt") or 1) - 1, "fields": {}, "error": r.get("error")}
        doc = r.get("document")
        if doc is None:
            rows.append(row)
            continue
        v = lambda f: doc[f]["value"] if doc[f]["status"] == S.STATUS_READ else None  # noqa: E731
        F = row["fields"]
        F["поставщик"] = (bool(v("supplier_name")) and ans["vendor_name"].lower().split()[0] in v("supplier_name").lower(),
                          ans["vendor_name"], v("supplier_name"))
        F["номер"] = (re.sub(r"\s", "", v("number") or "") == re.sub(r"\s", "", ans.get("invoice_number") or ""),
                      ans["invoice_number"], v("number"))
        y, m, dd = map(int, ans["invoice_date"].split("-")) if ans.get("invoice_date") else (0, 0, 0)
        F["дата"] = ((y, m, dd) in parse_dates_en(v("date")), ans.get("invoice_date"), v("date"))
        F["итого"] = (money_eq(v("total"), ans["total"]), ans["total"], v("total"))
        if ans.get("tax") is not None:
            F["налог"] = (money_eq(v("total_vat"), ans["tax"]), ans["tax"], v("total_vat"))
        exp_lines = [ln["amount"] for ln in ans.get("lines") or []]
        got_lines = [it["sum"]["value"] for it in doc["items"] if it["sum"]["status"] == S.STATUS_READ]
        used, hit = set(), 0
        for ln in ans.get("lines") or []:
            for k, g in enumerate(got_lines):
                if k not in used and any(money_eq(g, a) for a in [ln["amount"]] + (ln.get("alt_amounts") or [])):
                    used.add(k)
                    hit += 1
                    break
        row["lines"] = (hit, len(exp_lines), len(got_lines))
        # арифметика: сумма строк + налог против итога (проверка обычным кодом по прочитанным значениям)
        tot, tax = S.norm_number(v("total") or ""), S.norm_number(v("total_vat") or "") or Decimal(0)
        sums = [S.norm_number(g) for g in got_lines]
        if tot is not None and sums and all(s is not None for s in sums):
            gap = abs(abs(tot) - (abs(sum(sums)) + abs(tax)))
            row["flag"] = gap > Decimal("1")
        else:
            row["flag"] = None
        row["should_flag"] = bool(ans.get("should_flag"))
        rows.append(row)
    return rows


# ------------------------------------------------------------------ часть 3: kits_phone
def phone_jobs(by_id):
    phone = ROOT / "kits_phone"
    if not phone.exists():
        return []
    jobs = []
    for kdir in sorted(p for p in phone.iterdir() if p.is_dir() and p.name in by_id):
        for doc in EV.DOC_NAMES:
            ps = sorted(p for p in kdir.iterdir() if p.stem.split("_")[0] == doc
                        and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".pdf"))
            if ps:
                jobs.append((by_id[kdir.name], doc, ps))
    return jobs


# ------------------------------------------------------------------ отчёт
def pct(a, b):
    return f"{100 * a / b:.0f} %" if b else "—"


def kit_section(title, rows):
    L = [f"### {title}", ""]
    n_err = [r for r in rows if r["kind"] == "error"]
    n_clean = [r for r in rows if r["kind"] == "clean"]
    n_u = [r for r in rows if r["kind"] == "unreadable"]
    found = [r for r in n_err if r.get("main") and r["main"]["rule_ok"] and r["main"]["doc_ok"] and r["main"]["field_ok"]]
    fa_clean = sum(len(r["false_alarms"]) for r in n_clean)
    fa_clean_kits = sum(1 for r in n_clean if r["false_alarms"])
    danger = [r for r in rows if r.get("dangerous")]
    u_ok = [r for r in n_u if r["ok"]]
    slow = [r for r in rows if r["seconds"] >= 120]
    L += ["| Критерий приёмки | Результат | Пройден |", "|---|---|---|",
          f"| Ошибки найдены с верным документом и полем (≥ 90 %) | {len(found)} из {len(n_err)} | "
          f"{'да' if n_err and len(found) >= 0.9 * len(n_err) else '—' if not n_err else 'нет'} |",
          f"| Ложные тревоги на чистых (≤ 2 на 12, пропорционально) | {fa_clean} в {fa_clean_kits} из {len(n_clean)} компл. | "
          f"{'да' if fa_clean <= 2 * len(n_clean) / 12 else 'нет'} |",
          f"| Нечитаемое поле помечено | {len(u_ok)} из {len(n_u)} | {'да' if len(u_ok) == len(n_u) else 'нет'} |",
          f"| Опасные пропуски («Можно отправлять» при ошибке или нечитаемом поле) | {len(danger)} | "
          f"{'да' if not danger else 'нет'} |",
          f"| Каждый комплект < 2 мин | медленных: {len(slow)} | {'да' if not slow else 'нет'} |", ""]
    return L


def kit_table(rows):
    L = ["| Комплект | Вид | Формат | Ожидается | Итог | Главная причина: правило / документ / поле | Лишнее | "
         "Время, с | Цена, $ | Повторов | Верно |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if r["kind"] == "error" and r.get("main"):
            m = r["main"]
            mc = f"{'✓' if m['rule_ok'] else '✗'} / {'✓' if m['doc_ok'] else '✗'} / {'✓' if m['field_ok'] else '✗'} — {m['what']}"
        elif r["kind"] == "error":
            mc = "не найдена"
        elif r["kind"] == "unreadable":
            mc = "помечено: " + (", ".join(r["u_fields"]) or "ничего")
        else:
            mc = "—"
        extra = "; ".join(f"[{p['status']}] {p['what']}" for p in r["false_alarms"]) or "—"
        L.append(f"| {r['id']} | {r['kind']} | {r['format']} | {r['expected']} | {r['verdict']} | {mc} | {extra} | "
                 f"{r['seconds']:.0f} | {r['cost']:.4f} | {r['retries']} | {'да' if r['ok'] else '**НЕТ**'} |")
    return L


def build_report(ver, rows_final, rows_all, drew, phone, log_path, out):
    L = [f"# Финальный тест {TAG}", "",
         f"Дата: {datetime.now().strftime('%d.%m.%Y %H:%M')}. Коммит: `{ver['commit']}` (тег {ver['tag']}). "
         f"Модель: {ver['model']}, через API. Промпт: SHA-256 `{ver['prompt_sha256'][:16]}…`, текст в prompt.txt.",
         "Сбой = таймаут 120 с, ошибка сети, ответ API 429/5xx/529; повтор один раз, записан в журнале "
         f"({log_path.name}). Неверные ответы не повторялись.", "",
         "## Часть 1. Сверка комплектов (приёмка)", ""]
    L += kit_section("19 нетронутых комплектов", rows_final)
    L += kit_table(rows_final) + [""]
    L += kit_section("Все 24 комплекта (19 нетронутых + 5 настроечных)", rows_all)
    L += ["Настроечные C01, C03, C05, E02, U01 читались в этом же запуске, но промпт подбирался на них, поэтому "
          "цифра по 24 оптимистичнее, чем по 19.", ""]
    L += kit_table([r for r in rows_all if r["id"] in TUNE]) + [""]
    L += ["### Промахи и их причины", ""]
    misses = [r for r in rows_all if not r["ok"]]
    if not misses:
        L.append("Промахов нет.")
    for r in misses:
        L.append(f"- **{r['id']}** ({r['kind']}, {r['format']}): итог «{r['verdict']}», ожидалось «{r['expected']}». "
                 f"Причина: {r['cause']}.")
    L += ["", "### Ошибки чтения по комплектам (поля, прочитанные неверно)", ""]
    any_err = False
    for r in rows_all:
        for e in r["read_err"]:
            any_err = True
            L.append(f"- {r['id']} · {e[0]} · {e[1]}: «{e[2]}» → «{e[3]}» ({e[4]})")
    if not any_err:
        L.append("Неверно прочитанных полей нет.")
    u02 = next((r for r in rows_all if r["id"] == "U02"), None)
    if u02:
        L += ["", "### U02", "", f"- Должно быть помечено: {', '.join(u02.get('u_want', []))}",
              f"- Помечено «не удалось прочитать»: {', '.join(u02['u_fields']) or 'ничего'}"]
        L += [f"- {x}" for x in u02.get("u_values", [])]
    # часть 2
    L += ["", "## Часть 2. Чтение открытого набора drew-ipp (на приёмку не влияет)", "",
          "Документы английские, БИН нет. Наша схема рассчитана на казахстанские документы: срок оплаты, "
          "валюта и промежуточный итог в ней не читаются и не оцениваются. Поставщик засчитан, если первое "
          "слово названия совпало. «Несходящийся итог» — грубая проверка обычным кодом: сумма строк + налог "
          "против итога (±1). Скидки, доставка и две валюты дают на ней ложный сигнал даже при идеальном чтении: "
          "на эталонных ответах она ловит 4 из 5 и даёт ложный сигнал на 2 из 24.", ""]
    if not drew:
        L.append("Не запускалась.")
    else:
        fields = ["поставщик", "номер", "дата", "итого", "налог"]
        L += ["| Группа | Док. | " + " | ".join(fields) + " | Строки (найдено/всего) | Несходящийся итог пойман | "
              "Ложный сигнал на сходящемся |", "|---|---|" + "---|" * len(fields) + "---|---|---|"]
        for g in ["pdf", "photo", "scan", "inconsistent_totals", "все"]:
            grp = [r for r in drew if g == "все" or r["group"] == g]
            if not grp:
                continue
            cells = []
            for f in fields:
                have = [r["fields"][f][0] for r in grp if f in r["fields"]]
                cells.append(f"{sum(have)}/{len(have)}")
            lh = sum(r.get("lines", (0, 0, 0))[0] for r in grp)
            lt = sum(r.get("lines", (0, 0, 0))[1] for r in grp)
            fl = [r for r in grp if r.get("should_flag")]
            caught = sum(1 for r in fl if r.get("flag"))
            nf = [r for r in grp if not r.get("should_flag") and r.get("flag") is not None]
            false_fl = sum(1 for r in nf if r["flag"])
            L.append(f"| {g} | {len(grp)} | " + " | ".join(cells) + f" | {lh}/{lt} | {caught}/{len(fl)} | "
                     f"{false_fl}/{len(nf)} |")
        L += ["", "Неверные поля:", ""]
        for r in drew:
            if r.get("error"):
                L.append(f"- {r['id']}: нет ответа ({r['error']})")
            for f, (ok, e, g) in r["fields"].items():
                if not ok:
                    L.append(f"- {r['group']} · {r['id']} · {f}: «{e}» → «{g}»")
        L += ["", f"Время на документ в среднем {sum(r['seconds'] for r in drew) / len(drew):.0f} с, "
                  f"цена всего ${sum(r['cost'] for r in drew):.3f}."]
    # часть 3
    L += ["", "## Часть 3. Фото с телефона (kits_phone/)", ""]
    if phone is None:
        L.append("Фото нет: папки kits_phone/ нет или в ней нет снимков.")
    else:
        L += ["| Комплект | Документ | Полей | Верно | Ошибки | Время, с |", "|---|---|---|---|---|---|"]
        for p in phone:
            L.append(f"| {p['id']} | {p['doc']} | {p['n']} | {pct(p['ok'], p['n'])} | "
                     f"{'; '.join(p['errs'][:5]) or '—'} | {p['seconds']:.0f} |")
    L += ["", "## Список исправлений на потом (в этот запуск не вносились)", "", "- (заполняется после разбора)"]
    out.write_text("\n".join(L) + "\n", encoding="utf-8")


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--smoke", action="store_true", help="пробный вызов API на C01, в отчёт не идёт")
    ap.add_argument("--report-only", action="store_true")
    ap.add_argument("--source", choices=["api", "key"], default="api",
                    help="key = прогон отчёта на ключе ответов без нейросети (проверка самого скрипта)")
    args = ap.parse_args()
    key = json.loads((ROOT / "kits" / "answer_key.json").read_text(encoding="utf-8"))
    by_id = {k["id"]: k for k in key["kits"]}
    sel = json.loads((ROOT / "datasets" / "selection_read30.json").read_text(encoding="utf-8"))

    if args.smoke:
        out_dir = ROOT / "results" / "smoke"
        log = Log(out_dir / "journal.jsonl")
        out_dir.mkdir(parents=True, exist_ok=True)
        for doc, paths in kit_files(by_id["C01"]).items():
            r = read_doc(paths, out_dir / "C01" / f"{doc}.json", log, f"smoke/C01/{doc}")
            print(f"  {doc}: {'ok' if r.get('document') else r.get('error')}, {r['seconds']} с, ${r['cost_usd']:.4f}")
        return

    if args.source == "key":
        out_dir = ROOT / "results" / "final-dryrun-key"
        ver = version_info(False)
        ver["model"] = "ключ ответов (без нейросети) — проверка скрипта"
        (out_dir / "kits").mkdir(parents=True, exist_ok=True)
        from key_readings import key_reading
        for kit in key["kits"]:
            for doc in kit["files"]:
                p = out_dir / "kits" / kit["id"] / f"{doc}.json"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps({"document": key_reading(kit, doc), "seconds": 0, "cost_usd": 0, "attempt": 1},
                                        ensure_ascii=False), encoding="utf-8")
        log = Log(out_dir / "journal.jsonl")
    else:
        out_dir = ROOT / "results" / TAG / MODEL
        ver = version_info(True)
        log = Log(out_dir / "journal.jsonl")
        if not args.report_only:
            if (out_dir / "started.json").exists():
                sys.exit(f"Финальный запуск уже был ({out_dir}). Пересобрать отчёт: --report-only.")
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "prompt.txt").write_text(ver["prompt"], encoding="utf-8")
            (out_dir / "started.json").write_text(json.dumps({k: v for k, v in ver.items() if k != "prompt"} |
                                                             {"started": datetime.now().isoformat()}, indent=1),
                                                  encoding="utf-8")
            final_ids = [k for k in by_id if k not in TUNE]
            print(f"Часть 1: 19 нетронутых комплектов, затем 5 настроечных ({MODEL}, API)")
            run_kits([by_id[k] for k in final_ids] + [by_id[k] for k in TUNE], out_dir, log)
            print("Часть 2: drew-ipp, 30 документов")
            for d in sel["documents"]:
                out = out_dir / "drew" / f"{d['doc_id']}.json"
                if not out.exists():
                    read_doc([ROOT / "datasets" / d["file"]], out, log, f"drew/{d['doc_id']}")
            print("Часть 3: kits_phone")
            for kit, doc, paths in phone_jobs(by_id):
                out = out_dir / "kits_phone" / kit["id"] / f"{doc}.json"
                if not out.exists():
                    read_doc(paths, out, log, f"kits_phone/{kit['id']}/{doc}")

    rows_all = [evaluate_kit(by_id[k], out_dir / "kits") for k in by_id]
    rows_final = [r for r in rows_all if r["id"] not in TUNE]
    drew = score_drew(sel, out_dir) if (out_dir / "drew").exists() else []
    phone = None
    pj = phone_jobs(by_id)
    if pj:
        phone = []
        for kit, doc, _ in pj:
            p = out_dir / "kits_phone" / kit["id"] / f"{doc}.json"
            if not p.exists():
                continue
            r = json.loads(p.read_text(encoding="utf-8"))
            if r.get("document") is None:
                phone.append({"id": kit["id"], "doc": doc, "n": 0, "ok": 0, "errs": [r.get("error", "")],
                              "seconds": r["seconds"]})
                continue
            rows = EV.compare(kit, doc, r)
            phone.append({"id": kit["id"], "doc": doc, "n": len(rows), "ok": sum(x[3] == "верно" for x in rows),
                          "errs": [f"{x[0]}: {EV.fmt(x[1])} → {EV.fmt(x[2]) if x[2] else '—'}" for x in rows
                                   if x[3] != "верно"], "seconds": r["seconds"]})
    report = out_dir / "otchet_final.md"
    build_report(ver, rows_final, rows_all, drew, phone, log.path, report)
    print(f"\nОтчёт: {report.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
