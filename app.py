"""Один экран проверки: три файла -> чтение (Claude Haiku 5.5) -> сверка (compare.py) -> решение человека.

Запуск только на своём компьютере:
    streamlit run app.py
Адрес localhost задан в .streamlit/config.toml: из сети сервис не виден. Если всё же нужно открыть
доступ другим, сначала задайте пароль: переменная окружения APP_PASSWORD.

Ключ API берётся только из ANTHROPIC_API_KEY.

По умолчанию чтение идёт через подписку Claude Code (локальный тест, ключ не нужен).
Через API (для клиентов): streamlit run app.py -- --backend api

Для проверки экрана без нейросети можно подставить готовое чтение (JSON в формате кэша eval_extract.py):
    streamlit run app.py -- --readings results/claude-haiku-5-5/kits/C01
"""
import argparse
import hashlib
import hmac
import html
import json
import os
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

import compare as C
import schema as S
from report_html import STATUS_COLOR, VERDICT_COLOR, csv_report, field_rows, html_report

MODEL = "claude-haiku-5-5"
ROOT = Path(__file__).resolve().parent
SLOTS = [("zayavka", "Заявка"), ("transport", "Накладная или ТТН"), ("schet", "Счёт на оплату")]
TYPES = ["pdf", "jpg", "jpeg", "png"]

st.set_page_config(page_title="Проверка документов", layout="wide")

DOC_RU = {"заявка": "заявка", "накладная З-2": "накладная (З-2)", "ТТН": "ТТН", "счёт на оплату": "счёт на оплату",
          "другое": "непонятный документ"}
SLOT_NEED = {"zayavka": "заявку", "transport": "накладную или ТТН", "schet": "счёт на оплату"}
EXAMPLES = {
    "Всё в порядке": "C01",
    "Отгружено лишнее": "E02",
    "В счёте другая цена": "E05",
    "Пятно на счёте": "U01",
}

# что делать человеку: простыми словами, по правилу и статусу
ACTION = {
    (0, C.CHECK): "Загрузите в это поле нужный документ.",
    (1, C.BAD): "БИН отличается или записан с ошибкой. Сверьте с реквизитами контрагента; документ с неверным БИН "
                "переоформляет тот, кто его выписал.",
    (1, C.CHECK): "Название написано по-разному, а БИН тот же. Обычно это опечатка: покажите бухгалтеру.",
    (2, C.BAD): "В документе указан номер или дата другой заявки. Попросите поставщика исправить основание.",
    (3, C.BAD): "Документ датирован раньше заявки. Уточните дату у того, кто его оформлял.",
    (4, C.BAD): "Список товаров отличается от заявки. Проверьте, все ли позиции отгружены и выставлены в счёте.",
    (5, C.BAD): "Отгружено больше, чем заказано. Согласуйте с покупателем или исправьте документ.",
    (5, C.CHECK): "Отгружено меньше, чем заказано. Если это частичная отгрузка, всё в порядке: нажмите «Подтвердить».",
    (6, C.BAD): "Цена отличается от цены в заявке. Уточните, какая цена согласована, и исправьте документ.",
    (7, C.BAD): "Сумма строки не равна «количество × цена». Документ нужно пересчитать.",
    (8, C.BAD): "Итог или НДС посчитаны неверно. Документ нужно пересчитать.",
    (9, C.BAD): "Вес в ТТН отличается от заявки больше чем на 0,5 %. Уточните на складе фактический вес.",
    (10, C.BAD): "Сумма прописью не совпадает с цифрами. Документ нужно исправить.",
    (11, C.CHECK): "Нет подписи получателя. Попросите получателя расписаться.",
    (12, C.CHECK): "Название товара слишком общее, например «Товар». Попросите указать конкретное название.",
}
UNREAD_ACTION = ("Нейросеть не смогла прочитать это место. Посмотрите на бумагу и впишите значение ниже: "
                 "сверка пересчитается сама.")
MISSING_ACTION = "Нейросеть не нашла это поле. Если на бумаге оно есть, впишите его ниже."


def action_for(p):
    if p["status"] == C.UNREAD:
        return UNREAD_ACTION
    if "Обязательное поле не найдено" in p["note"]:
        return MISSING_ACTION
    return ACTION.get((p["rule"], p["status"]), "Покажите это место бухгалтеру.")


def field_label(path):
    m = re.fullmatch(r"items\[(\d+)\]\.(\w+)", path)
    if m:
        return f"строка {int(m.group(1)) + 1}, {C.FIELD_LABEL.get(m.group(2), m.group(2))}"
    return C.FIELD_LABEL.get(path, path)


def cli_args():
    ap = argparse.ArgumentParser()
    ap.add_argument("--readings", help="папка с готовым чтением: zayavka.json, nakladnaya.json|ttn.json, schet.json")
    ap.add_argument("--backend", choices=["api", "cli"], default="cli",
                    help="cli = локальный тест через подписку Claude Code (не для клиентов)")
    return ap.parse_known_args(sys.argv[1:])[0]


# ------------------------------------------------------------------ пароль
def password_gate():
    pw = os.environ.get("APP_PASSWORD")
    if not pw or st.session_state.get("auth"):
        return
    st.title("Проверка документов")
    typed = st.text_input("Пароль", type="password")
    if typed and hmac.compare_digest(typed, pw):
        st.session_state.auth = True
        st.rerun()
    elif typed:
        st.error("Неверный пароль.")
    st.stop()


# ------------------------------------------------------------------ чтение
def load_readings(folder):
    folder = Path(folder)
    out, files = {}, {}
    for role, names in (("zayavka", ["zayavka"]), ("transport", ["nakladnaya", "ttn"]), ("schet", ["schet"])):
        for n in names:
            p = folder / f"{n}.json"
            if p.exists():
                data = json.loads(p.read_text(encoding="utf-8"))
                out[role] = data.get("document", data)
                files[role] = [p.name]
                break
    return out, files


def read_files(items, backend):
    """items: [(имя, байты)] одного документа. Кэш по содержимому, чтобы не платить дважды."""
    from extract import extract, extract_cli

    h = hashlib.sha256(b"".join(b for _, b in items)).hexdigest()
    cache = st.session_state.setdefault("read_cache", {})
    if h in cache:
        return cache[h]
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for i, (name, data) in enumerate(items, 1):
            # имя файла модели не передаём: в запрос уходит только содержимое
            p = Path(tmp) / f"doc_{i}{Path(name).suffix.lower()}"
            p.write_bytes(data)
            paths.append(str(p))
        res = (extract_cli if backend == "cli" else extract)(paths, MODEL)
    cache[h] = res
    return res


def run_reading(slots, backend):
    """slots: {роль: [(имя, байты)]}. Читает три документа и кладёт результат в session_state."""
    ss = st.session_state
    if backend == "api" and not os.environ.get("ANTHROPIC_API_KEY"):
        st.error("Нет ключа: задайте переменную окружения ANTHROPIC_API_KEY и перезапустите.")
        st.stop()
    # один и тот же файл в двух полях — сразу говорим, не тратим чтение
    digest = {r: hashlib.sha256(b"".join(b for _, b in items)).hexdigest() for r, items in slots.items()}
    names = dict(SLOTS)
    for i, (r1, _) in enumerate(SLOTS):
        for r2, _ in SLOTS[i + 1:]:
            if digest[r1] == digest[r2]:
                st.error(f"В поля «{names[r1]}» и «{names[r2]}» загружен один и тот же файл. "
                         f"Нужны три разных документа: заявка, накладная (или ТТН) и счёт.")
                st.stop()
    docs, cost, secs = {}, 0.0, 0.0
    with st.spinner("Нейросеть читает документы, это до минуты…"):
        for role, label in SLOTS:
            try:
                res = read_files(slots[role], backend)
            except Exception as ex:  # noqa: BLE001
                st.error(f"{label}: не удалось прочитать файл ({ex}).")
                st.stop()
            docs[role] = res["document"]
            cost += res.get("cost_usd") or res.get("api_equivalent_usd") or 0
            secs += res["seconds"]
    ss.docs = docs
    ss.files = {r: [n for n, _ in slots[r]] for r, _ in SLOTS}
    ss.edited, ss.confirmed = set(), None
    ss.source = f"{MODEL} ({'подписка' if backend == 'cli' else 'API'}), {secs:.0f} с, ${cost:.3f}"


# ------------------------------------------------------------------ тот ли документ в каждом поле
def slot_check():
    """Вернуть (ok, сообщения, перестановка). Перестановка — {новая роль: старая роль}, если файлы
    просто перепутаны местами и их можно разложить автоматически."""
    ss = st.session_state
    found = {r: C.slot_type(r, ss.docs[r]) for r, _ in SLOTS}
    wrong = [r for r in found if found[r] not in C.SLOT_TYPES[r]]
    if not wrong:
        return True, [], None
    msgs = [f"В поле «{dict(SLOTS)[r]}» загружен документ, похожий на «{DOC_RU.get(found[r], found[r])}». "
            f"Нужна {SLOT_NEED[r]}." for r in wrong]
    perm = {}
    for target, _ in SLOTS:
        src = [r for r in found if found[r] in C.SLOT_TYPES[target] and r not in perm.values()]
        if len(src) != 1:
            return False, msgs, None
        perm[target] = src[0]
    return False, msgs, perm


def apply_perm(perm):
    ss = st.session_state
    ss.docs = {t: ss.docs[s] for t, s in perm.items()}
    ss.files = {t: ss.files.get(s, []) for t, s in perm.items()}
    ss.edited = {(next(t for t, s in perm.items() if s == r), p) for r, p in ss.edited}


# ------------------------------------------------------------------ правка поля
def set_field(role, path, value):
    doc = st.session_state.docs[role]
    f = C._field(doc, path)
    if f is None:
        return
    f["value"] = value.strip()
    f["status"] = S.STATUS_READ if value.strip() else S.STATUS_ABSENT
    f["quote"] = "исправлено вручную"
    st.session_state.edited.add((role, path))
    st.session_state.confirmed = None


CSS = """
<style>
.block-container {max-width: 1040px; padding-top: 2rem;}
h1, h2, h3, h4 {letter-spacing: -0.01em;}
.app-head {display:flex; align-items:flex-end; justify-content:space-between; margin-bottom: 4px;}
.app-title {font-size: 28px; font-weight: 700; color:#101828; line-height:1.2;}
.app-sub {color:#475467; font-size:15px; margin-top:4px;}
.tag-proto {font-size:12px; color:#475467; border:1px solid #D0D5DD; border-radius:999px; padding:2px 10px;
  background:#fff; white-space:nowrap;}
.steps {display:flex; gap:8px; margin:18px 0 6px;}
.step {flex:1; display:flex; gap:10px; align-items:center; background:#fff; border:1px solid #E4E7EC;
  border-radius:10px; padding:10px 14px; color:#475467; font-size:14px;}
.step b {color:#101828;}
.step .n {width:26px; height:26px; border-radius:50%; background:#EEF2FF; color:#2457D6; font-weight:700;
  display:flex; align-items:center; justify-content:center; flex:none;}
.step.done .n {background:#ECFDF3; color:#067647;}
.step.now {border-color:#2457D6; box-shadow:0 0 0 3px #EEF2FF;}
.slot-title {font-weight:600; color:#101828; font-size:15px; margin-bottom:2px;}
.slot-hint {color:#667085; font-size:13px; margin-bottom:6px;}
[data-testid="stFileUploaderDropzoneInstructions"] span {display:none;}
.verdict {background:#fff; border:1px solid #E4E7EC; border-left:8px solid var(--c); border-radius:12px;
  padding:18px 22px; display:flex; gap:18px; align-items:center; margin:14px 0 6px;}
.verdict .icon {width:48px; height:48px; border-radius:50%; background:var(--c); color:#fff; font-size:26px;
  font-weight:700; display:flex; align-items:center; justify-content:center; flex:none;}
.verdict .t {font-size:24px; font-weight:700; color:var(--c); line-height:1.2;}
.verdict .s {color:#344054; font-size:15px; margin-top:2px;}
.chips {display:flex; gap:8px; margin-top:8px; flex-wrap:wrap;}
.chip {font-size:13px; border-radius:999px; padding:2px 10px; background:var(--bg); color:var(--fg);}
.meta {color:#667085; font-size:12.5px; margin:0 0 14px 2px;}
.sec {font-size:17px; font-weight:700; color:#101828; margin:22px 0 8px;}
.card {background:#fff; border:1px solid #E4E7EC; border-radius:12px; padding:16px 18px 6px; margin-bottom:4px;}
.card .top {display:flex; gap:10px; align-items:center;}
.badge {font-size:12px; font-weight:600; border-radius:6px; padding:2px 8px; color:#fff; background:var(--c);
  white-space:nowrap;}
.card .what {font-weight:600; font-size:16px; color:#101828;}
.vals {display:grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap:8px; margin:12px 0;}
.val {border:1px solid #E4E7EC; border-radius:8px; padding:8px 12px; background:#FCFCFD;}
.val .k {font-size:12px; color:#667085;}
.val .v {font-size:16px; font-weight:600; color:#101828; word-break:break-word;}
.val.odd {border-color:var(--c); background:var(--bg);}
.todo {background:#F2F4F7; border-radius:8px; padding:10px 12px; font-size:14.5px; color:#101828; margin-bottom:8px;}
.todo b {color:#101828;}
.small {color:#667085; font-size:12.5px; margin:4px 0 10px;}
.note-row {background:#fff; border:1px solid #E4E7EC; border-radius:10px; padding:10px 14px; font-size:14px;
  color:#344054; margin-bottom:6px;}
.slotcheck {display:grid; grid-template-columns:repeat(3,1fr); gap:10px; margin:10px 0;}
.slotcheck .c {background:#fff; border:1px solid #E4E7EC; border-radius:10px; padding:12px 14px; font-size:14px;}
.slotcheck .c.bad {border-color:#B54708; background:#FFFAEB;}
.slotcheck .c .h {font-size:12px; color:#667085;}
</style>
"""

STATUS_BG = {"не совпало": "#FEF3F2", "проверьте": "#FFFAEB", "не удалось прочитать": "#F4F3FF",
             "совпало": "#ECFDF3", "нет в документе": "#F2F4F7"}
VERDICT_ICON = {"Можно отправлять": "✓", "Проверьте": "!", "Есть ошибки": "✕"}
E = html.escape


def badge(status):
    return f"<span class='badge' style='--c:{STATUS_COLOR[status]}'>{E(status)}</span>"


def steps_html(stage):
    names = [("Загрузите", "3 документа"), ("Проверка", "до минуты"), ("Решение", "подтвердите или исправьте")]
    out = []
    for i, (t, sub) in enumerate(names, 1):
        cls = "done" if i < stage else "now" if i == stage else ""
        mark = "✓" if i < stage else str(i)
        out.append(f"<div class='step {cls}'><div class='n'>{mark}</div><div><b>{t}</b><br>{sub}</div></div>")
    return "<div class='steps'>" + "".join(out) + "</div>"


def odd_keys(values):
    """Какие значения выделить: те, что отличаются от большинства (или от заявки)."""
    if len(values) < 2:
        return set(values)
    base = values.get("Заявка")
    if base is not None:
        return {k for k, v in values.items() if k != "Заявка" and v != base}
    return set(list(values)[1:])


def show_problem(n, p, labels):
    c, bg = STATUS_COLOR[p["status"]], STATUS_BG[p["status"]]
    odd = odd_keys(p["values"]) if p["status"] == C.BAD else set()
    vals = "".join(f"<div class='val{' odd' if k in odd else ''}'><div class='k'>{E(k)}</div>"
                   f"<div class='v'>{E(v)}</div></div>" for k, v in p["values"].items())
    deps = ""
    if p["dependents"]:
        deps = "<div class='small'>Из-за этого же не сходится: " + "; ".join(E(d["what"]) for d in p["dependents"]) \
               + "</div>"
    note = ""
    if p["note"] and "Обязательное поле" not in p["note"] and "Сверка по этому полю" not in p["note"] \
            and p["rule"] not in (5, 11, 12):
        note = f"<div class='small'>{E(p['note'])}</div>"
    st.markdown(f"<div class='card' style='--c:{c};--bg:{bg}'><div class='top'>{badge(p['status'])}"
                f"<span class='what'>{E(p['what'])}</span></div>"
                f"{'<div class=vals>' + vals + '</div>' if vals else '<div style=height:10px></div>'}"
                f"<div class='todo'><b>Что сделать:</b> {E(action_for(p))}</div>{note}{deps}"
                f"<div class='small'>Правило {p['rule']}: {E(p['rule_name'])}</div></div>",
                unsafe_allow_html=True)
    editable = [tuple(f) for f in p["fields"]]
    if editable:
        title = ("Впишите значение с бумаги" if p["status"] == C.UNREAD
                 else "Нейросеть прочитала не так? Впишите, как на бумаге")
        with st.expander(title):
            st.caption("Это исправляет только то, что прочитала нейросеть. Сам документ не меняется: "
                       "если ошибка в бумаге, её исправляет тот, кто выписал документ.")
            with st.form(f"fix_{n}"):
                new = {}
                for role, path in editable:
                    cur = C._field(st.session_state.docs[role], path) or {}
                    new[(role, path)] = st.text_input(f"{labels[role]}: {field_label(path)}", cur.get("value", ""),
                                                      key=f"in_{n}_{role}_{path}")
                if st.form_submit_button("Сохранить и проверить заново"):
                    for (role, path), v in new.items():
                        cur = C._field(st.session_state.docs[role], path) or {}
                        if v != cur.get("value", "") or cur.get("status") != S.STATUS_READ:
                            set_field(role, path, v)
                    st.rerun()


def verdict_html(v, sub, chips):
    c = VERDICT_COLOR[v]
    ch = "".join(f"<span class='chip' style='--bg:{STATUS_BG[s]};--fg:{STATUS_COLOR[s]}'>{E(t)}</span>"
                 for s, t in chips)
    return (f"<div class='verdict' style='--c:{c}'><div class='icon'>{VERDICT_ICON[v]}</div><div>"
            f"<div class='t'>{E(v)}</div><div class='s'>{E(sub)}</div>"
            f"{'<div class=chips>' + ch + '</div>' if ch else ''}</div></div>")


HOW_TO = """
**Что делает сервис.** Сверяет три документа одной поставки: заявку, накладную (или ТТН) и счёт.
Нейросеть читает документы, обычный код сравнивает номера, БИН, количество, цены и суммы. Решение за вами.

**Как читать результат:**
- **Можно отправлять**: всё прочитано и совпало.
- **Проверьте**: ошибок нет, но есть места, которые должен посмотреть человек (нет подписи, не прочиталась цифра).
- **Есть ошибки**: документы расходятся, отправлять нельзя. У каждой ошибки написано, что сделать.

Если нейросеть прочитала цифру не так, откройте «Впишите, как на бумаге» под проблемой: проверка пересчитается.
"""


def main():
    password_gate()
    args = cli_args()
    ss = st.session_state
    ss.setdefault("edited", set())
    ss.setdefault("confirmed", None)
    st.markdown(CSS, unsafe_allow_html=True)

    if args.readings and "docs" not in ss:
        ss.docs, ss.files = load_readings(args.readings)
        ss.source = f"готовое чтение из {args.readings}"

    stage = 1 if "docs" not in ss else 3
    st.markdown("<div class='app-head'><div><div class='app-title'>Проверка документов перед отправкой</div>"
                "<div class='app-sub'>Заявка, накладная и счёт: совпадают ли номера, БИН, количество, цены и суммы."
                "</div></div><span class='tag-proto'>Прототип · ОБРАЗЕЦ</span></div>" + steps_html(stage),
                unsafe_allow_html=True)

    with st.expander("Как пользоваться и как читать результат"):
        st.markdown(HOW_TO)

    # ---------------- шаг 1: загрузка
    cols = st.columns(3)
    uploads = {}
    hints = {"zayavka": "Что заказал покупатель", "transport": "Что отгрузили (З-2 или ТТН)",
             "schet": "Что выставили к оплате"}
    for col, (role, label) in zip(cols, SLOTS):
        with col:
            st.markdown(f"<div class='slot-title'>{label}</div><div class='slot-hint'>{hints[role]}. "
                        f"PDF, скан или фото</div>", unsafe_allow_html=True)
            uploads[role] = st.file_uploader(label, type=TYPES, accept_multiple_files=True, key=f"up_{role}",
                                             label_visibility="collapsed")
    ready = all(uploads[r] for r, _ in SLOTS)
    b1, b2 = st.columns([1, 3])
    with b1:
        go = st.button("Проверить документы", type="primary", disabled=not ready, width="stretch")
    with b2:
        if not ready:
            missing = [lab for r, lab in SLOTS if not uploads[r]]
            st.markdown(f"<div class='small' style='margin-top:10px'>Осталось загрузить: {', '.join(missing)}</div>",
                        unsafe_allow_html=True)
    if go:
        run_reading({r: [(f.name, f.getvalue()) for f in uploads[r]] for r, _ in SLOTS}, args.backend)
        st.rerun()

    if "docs" not in ss:
        st.markdown("<div class='sec'>Нет документов под рукой? Попробуйте пример</div>", unsafe_allow_html=True)
        ex_cols = st.columns(len(EXAMPLES))
        for col, (title, kid) in zip(ex_cols, EXAMPLES.items()):
            with col:
                if st.button(title, key=f"ex_{kid}", width="stretch"):
                    key = json.loads((ROOT / "kits" / "answer_key.json").read_text(encoding="utf-8"))
                    kit = next(k for k in key["kits"] if k["id"] == kid)
                    slots = {}
                    for role, doc in (("zayavka", "zayavka"), ("transport", kit["transport_doc"]), ("schet", "schet")):
                        slots[role] = [(n, (ROOT / "kits" / kid / n).read_bytes()) for n in kit["files"][doc]]
                    run_reading(slots, args.backend)
                    ss.source += f" · пример «{title}»"
                    st.rerun()
        st.markdown("<div class='small'>Примеры — вымышленные документы с пометкой «ОБРАЗЕЦ».</div>",
                    unsafe_allow_html=True)
        return

    # ---------------- тот ли документ в каждом поле
    ok, msgs, perm = slot_check()
    if not ok:
        st.markdown(verdict_html("Проверьте", "Документы не на своих местах. Сверку не делаю, пока файлы не разложены "
                                              "правильно.", []).replace(">Проверьте<", ">Документы перепутаны<"),
                    unsafe_allow_html=True)
        found = {r: C.slot_type(r, ss.docs[r]) for r, _ in SLOTS}
        cells = []
        for r, lab in SLOTS:
            good = found[r] in C.SLOT_TYPES[r]
            cells.append(f"<div class='c{'' if good else ' bad'}'><div class='h'>Поле «{lab}»</div>"
                         f"{'✓' if good else '✕'} {E(DOC_RU.get(found[r], found[r]))}"
                         f"{'' if good else '<br><span class=small>нужна ' + SLOT_NEED[r] + '</span>'}</div>")
        st.markdown("<div class='slotcheck'>" + "".join(cells) + "</div>", unsafe_allow_html=True)
        if perm:
            if st.button("Разложить по местам автоматически", type="primary"):
                apply_perm(perm)
                st.rerun()
        else:
            st.info("Загрузите недостающие документы и нажмите «Проверить документы» ещё раз.")
        return

    # ---------------- шаг 3: результат
    res = C.compare(ss.docs)
    labels = res["labels"]
    v = res["verdict"]
    bad = [p for p in res["problems"] if p["status"] == C.BAD]
    other = [p for p in res["problems"] if p["status"] != C.BAD]
    unread = [p for p in other if p["status"] == C.UNREAD]
    sub = {"Можно отправлять": "Все обязательные поля прочитаны и совпали. Нажмите «Подтвердить».",
           "Проверьте": "Ошибок не найдено, но несколько мест должен посмотреть человек.",
           "Есть ошибки": "Документы расходятся. Отправлять нельзя, пока ошибки не исправлены."}[v]
    chips = []
    if bad:
        chips.append((C.BAD, f"ошибок: {len(bad)}"))
    if other:
        chips.append((C.CHECK, f"посмотреть: {len(other)}"))
    if unread:
        chips.append((C.UNREAD, f"не прочитано: {len(unread)}"))
    n_ok = sum(1 for c in res["checks"] if c["status"] == C.OK)
    chips.append((C.OK, f"совпало проверок: {n_ok}"))
    st.markdown(verdict_html(v, sub, chips), unsafe_allow_html=True)
    st.markdown("<div class='meta'>" + E(" · ".join(f"{labels[r]}: {', '.join(ss.files.get(r, []))}" for r, _ in SLOTS)
                                         + f" · чтение: {ss.get('source', '')}") + "</div>", unsafe_allow_html=True)

    n = 0
    if bad:
        st.markdown("<div class='sec'>Ошибки</div>", unsafe_allow_html=True)
        for p in bad:
            show_problem(n, p, labels)
            n += 1
    if other:
        st.markdown("<div class='sec'>Посмотрите сами</div>", unsafe_allow_html=True)
        for p in other:
            show_problem(n, p, labels)
            n += 1

    notes = [c for c in res["checks"] if c["status"] == C.OK and c["note"]]
    if notes:
        st.markdown("<div class='sec'>Совпало, но с пометкой</div>", unsafe_allow_html=True)
        for c in notes:
            st.markdown(f"<div class='note-row'>{badge(C.OK)} &nbsp;<b>{E(c['what'])}</b>: {E(c['note'])}<br>"
                        f"<span class='small'>{E('; '.join(f'{k}: {val}' for k, val in c['values'].items()))}</span>"
                        f"</div>", unsafe_allow_html=True)

    st.markdown("<div class='sec'>Решение</div>", unsafe_allow_html=True)
    c1, c2, c3, _ = st.columns([1.2, 1, 1, 1.6])
    with c1:
        if st.button("Подтвердить проверку", type="primary", width="stretch"):
            ss.confirmed = f"{datetime.now().strftime('%d.%m.%Y %H:%M')}, итог «{v}»"
    report = html_report(res, ss.docs, ss.files, ss.edited, ss.confirmed)
    with c2:
        st.download_button("Скачать отчёт", report.encode("utf-8"), "otchet_proverki.html", "text/html",
                           width="stretch")
    with c3:
        if st.button("Новая проверка", width="stretch"):
            for k in ("docs", "files", "source", "confirmed"):
                ss.pop(k, None)
            ss.edited = set()
            st.rerun()
    if ss.confirmed:
        st.success(f"Подтверждено: {ss.confirmed}. Если что-то исправить, подтверждение сбросится.")

    with st.expander("Все поля и проверки (для бухгалтера)"):
        rows = field_rows(ss.docs, labels, ss.edited)
        df = pd.DataFrame(rows, columns=["Документ", "Поле", "Значение", "Статус чтения", "Исправлено"])
        roles = {lab: r for r, lab in labels.items()}
        edited_df = st.data_editor(df, disabled=["Документ", "Поле", "Статус чтения", "Исправлено"],
                                   hide_index=True, width="stretch", key="grid")
        changed = edited_df["Значение"] != df["Значение"]
        if changed.any():
            for _, row in edited_df[changed].iterrows():
                set_field(roles[row["Документ"]], row["Поле"], str(row["Значение"]))
            del ss["grid"]
            st.rerun()
        checks = [(x["rule"], x["what"], x["status"], "; ".join(f"{k}: {val}" for k, val in x["values"].items()),
                   x["note"]) for c in res["checks"] for x in [c] + c["dependents"]]
        st.dataframe(pd.DataFrame(checks, columns=["Правило", "Проверка", "Статус", "Значения", "Пометка"]),
                     hide_index=True, width="stretch")
        st.download_button("Скачать CSV", csv_report(res).encode("utf-8-sig"), "proverki.csv", "text/csv")


main()
