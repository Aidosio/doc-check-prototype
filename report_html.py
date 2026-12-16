"""Отчёт о проверке комплекта: HTML (для скачивания) и CSV (все проверки)."""
import csv
import html
import io
from datetime import datetime

import schema as S

STATUS_COLOR = {"не совпало": "#b42318", "проверьте": "#b54708", "не удалось прочитать": "#6941c6",
                "совпало": "#067647", "нет в документе": "#475467"}
VERDICT_COLOR = {"Можно отправлять": "#067647", "Проверьте": "#b54708", "Есть ошибки": "#b42318"}
ROLE_ORDER = ["zayavka", "transport", "schet"]


def e(s):
    return html.escape("" if s is None else str(s))


def field_rows(docs, labels, edited=frozenset()):
    """Все поля трёх документов: (документ, поле, значение, статус, исправлено)."""
    rows = []
    for role in ROLE_ORDER:
        d = docs.get(role) or {}
        for f in S.HEADER_FIELDS:
            v = d.get(f) or {}
            rows.append((labels[role], f, v.get("value", ""), v.get("status", ""), (role, f) in edited))
        for i, it in enumerate(d.get("items") or []):
            for f in S.ITEM_FIELDS:
                v = it.get(f) or {}
                if v.get("status") == S.STATUS_ABSENT:
                    continue
                p = f"items[{i}].{f}"
                rows.append((labels[role], p, v.get("value", ""), v.get("status", ""), (role, p) in edited))
    return rows


def html_report(result, docs, files=None, edited=frozenset(), confirmed=None):
    now = datetime.now().strftime("%d.%m.%Y %H:%M")
    v = result["verdict"]
    out = [f"""<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8"><title>Отчёт о проверке</title>
<style>body{{font-family:system-ui,Arial,sans-serif;max-width:960px;margin:24px auto;color:#101828;padding:0 16px}}
.verdict{{padding:16px 20px;border-radius:8px;color:#fff;font-size:22px;font-weight:600}}
table{{border-collapse:collapse;width:100%;margin:8px 0 16px}}td,th{{border:1px solid #d0d5dd;padding:6px 8px;
text-align:left;vertical-align:top;font-size:14px}}th{{background:#f2f4f7}}.st{{font-weight:600}}
.muted{{color:#475467;font-size:13px}}</style></head><body>
<p class="muted">ОБРАЗЕЦ · прототип · отчёт сформирован {now}</p>
<div class="verdict" style="background:{VERDICT_COLOR[v]}">{e(v)}</div>"""]
    if confirmed:
        out.append(f"<p><b>Подтверждено человеком:</b> {e(confirmed)}</p>")
    else:
        out.append("<p><b>Не подтверждено человеком.</b></p>")
    if files:
        out.append("<p class='muted'>Файлы: " + "; ".join(f"{e(k)}: {e(', '.join(x))}" for k, x in files.items())
                   + "</p>")
    out.append("<h2>Проблемы</h2>")
    if not result["problems"]:
        out.append("<p>Проблем нет.</p>")
    for p in result["problems"]:
        out.append(_problem_html(p))
    out.append("<h2>Все проверки</h2><table><tr><th>Правило</th><th>Проверка</th><th>Статус</th>"
               "<th>Значения</th><th>Пометка</th></tr>")
    for c in result["checks"]:
        for x in [c] + c["dependents"]:
            vals = "<br>".join(f"{e(k)}: {e(val)}" for k, val in x["values"].items())
            out.append(f"<tr><td>{x['rule']}</td><td>{e(x['what'])}</td><td class='st' "
                       f"style='color:{STATUS_COLOR[x['status']]}'>{e(x['status'])}</td><td>{vals}</td>"
                       f"<td>{e(x['note'])}</td></tr>")
    out.append("</table><h2>Прочитанные поля</h2><table><tr><th>Документ</th><th>Поле</th><th>Значение</th>"
               "<th>Статус чтения</th></tr>")
    for doc, f, val, st, ed in field_rows(docs, result["labels"], edited):
        mark = " <span class='muted'>(исправлено вручную)</span>" if ed else ""
        out.append(f"<tr><td>{e(doc)}</td><td>{e(f)}</td><td>{e(val)}{mark}</td><td>{e(st)}</td></tr>")
    out.append("</table></body></html>")
    return "\n".join(out)


def _problem_html(p):
    vals = "".join(f"<tr><td>{e(k)}</td><td>{e(v)}</td></tr>" for k, v in p["values"].items())
    deps = ""
    if p["dependents"]:
        deps = "<p class='muted'>Следствия этой причины: " + "; ".join(
            f"{e(d['what'])} ({e(d['status'])})" for d in p["dependents"]) + "</p>"
    return (f"<h3 style='color:{STATUS_COLOR[p['status']]}'>{e(p['status'])}: {e(p['what'])}</h3>"
            f"<p class='muted'>Правило {p['rule']}. {e(p['rule_name'])}. {e(p['note'])}</p>"
            f"<table>{vals}</table>{deps}")


def csv_report(result):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["правило", "проверка", "статус", "значения", "пометка", "главная причина"])
    for c in result["checks"]:
        for x, main in [(c, "")] + [(d, c["what"]) for d in c["dependents"]]:
            w.writerow([x["rule"], x["what"], x["status"], " | ".join(f"{k}: {v}" for k, v in x["values"].items()),
                        x["note"], main])
    return buf.getvalue()
