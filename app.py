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
import json
import os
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
SLOTS = [("zayavka", "Заявка"), ("transport", "Накладная или ТТН"), ("schet", "Счёт на оплату")]
TYPES = ["pdf", "jpg", "jpeg", "png"]

st.set_page_config(page_title="Проверка документов", layout="wide")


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


def read_slot(uploaded, backend="api"):
    """Прочитать файлы одного документа. Кэш по содержимому, чтобы не платить дважды."""
    from extract import extract, extract_cli

    h = hashlib.sha256(b"".join(f.getvalue() for f in uploaded)).hexdigest()
    cache = st.session_state.setdefault("read_cache", {})
    if h in cache:
        return cache[h]
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for i, f in enumerate(uploaded, 1):
            # имя файла модели не передаём: в запрос уходит только содержимое
            p = Path(tmp) / f"doc_{i}{Path(f.name).suffix.lower()}"
            p.write_bytes(f.getvalue())
            paths.append(str(p))
        res = (extract_cli if backend == "cli" else extract)(paths, MODEL)
    cache[h] = res
    return res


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


def badge(status):
    return (f"<span style='background:{STATUS_COLOR[status]};color:#fff;border-radius:4px;padding:1px 8px;"
            f"font-size:13px'>{status}</span>")


def show_problem(n, p, labels):
    with st.container(border=True):
        st.markdown(f"{badge(p['status'])} &nbsp; **{p['what']}**", unsafe_allow_html=True)
        if p["values"]:
            st.table(pd.DataFrame({"Где": list(p["values"].keys()), "Значение": list(p["values"].values())})
                     .set_index("Где"))
        st.caption(f"Правило {p['rule']}. {p['rule_name']}. {p['note']}")
        if p["dependents"]:
            st.caption("Следствия этой причины: " + "; ".join(d["what"] for d in p["dependents"]))
        editable = [tuple(f) for f in p["fields"]]
        if editable:
            with st.expander("Исправить значение"):
                with st.form(f"fix_{n}"):
                    new = {}
                    for role, path in editable:
                        cur = C._field(st.session_state.docs[role], path) or {}
                        new[(role, path)] = st.text_input(f"{labels[role]}: {path}", cur.get("value", ""),
                                                          key=f"in_{n}_{role}_{path}")
                    if st.form_submit_button("Сохранить и пересчитать"):
                        for (role, path), v in new.items():
                            cur = C._field(st.session_state.docs[role], path) or {}
                            if v != cur.get("value", "") or cur.get("status") != S.STATUS_READ:
                                set_field(role, path, v)
                        st.rerun()


def main():
    password_gate()
    args = cli_args()
    ss = st.session_state
    ss.setdefault("edited", set())
    ss.setdefault("confirmed", None)

    st.markdown("### Проверка документов перед отправкой")
    st.caption("Прототип. Нейросеть читает документы, сверку делает обычный код, решение за вами.")

    if args.readings and "docs" not in ss:
        ss.docs, ss.files = load_readings(args.readings)
        ss.source = f"готовое чтение из {args.readings}"

    cols = st.columns(3)
    uploads = {}
    for col, (role, label) in zip(cols, SLOTS):
        with col:
            uploads[role] = st.file_uploader(label, type=TYPES, accept_multiple_files=True, key=f"up_{role}",
                                             help="PDF, скан или фото. Несколько страниц — несколько файлов.")
    ready = all(uploads[r] for r, _ in SLOTS)
    if st.button("Проверить", type="primary", disabled=not ready):
        if args.backend == "api" and not os.environ.get("ANTHROPIC_API_KEY"):
            st.error("Нет ключа: задайте переменную окружения ANTHROPIC_API_KEY и перезапустите.")
            st.stop()
        docs, cost, secs = {}, 0.0, 0.0
        with st.spinner("Читаю документы…"):
            for role, label in SLOTS:
                try:
                    res = read_slot(uploads[role], args.backend)
                except Exception as ex:  # noqa: BLE001
                    st.error(f"{label}: не удалось прочитать файл ({ex}).")
                    st.stop()
                docs[role] = res["document"]
                cost += res.get("cost_usd") or res.get("api_equivalent_usd") or 0
                secs += res["seconds"]
        ss.docs = docs
        ss.files = {r: [f.name for f in uploads[r]] for r, _ in SLOTS}
        ss.edited, ss.confirmed = set(), None
        ss.source = f"{MODEL} ({'подписка' if args.backend == 'cli' else 'API'}), {secs:.0f} с, ${cost:.3f}"

    if "docs" not in ss:
        st.info("Загрузите три документа и нажмите «Проверить».")
        return

    res = C.compare(ss.docs)
    labels = res["labels"]
    v = res["verdict"]
    n_bad = sum(p["status"] == C.BAD for p in res["problems"])
    n_other = len(res["problems"]) - n_bad
    sub = {"Можно отправлять": "Все обязательные поля прочитаны и совпали.",
           "Проверьте": f"Ошибок не найдено. Посмотреть человеку: {n_other}.",
           "Есть ошибки": f"Ошибок: {n_bad}. Ещё посмотреть: {n_other}."}[v]
    st.markdown(f"<div style='background:{VERDICT_COLOR[v]};color:#fff;border-radius:8px;padding:14px 20px'>"
                f"<div style='font-size:26px;font-weight:700'>{v}</div><div>{sub}</div></div>",
                unsafe_allow_html=True)
    st.caption("Файлы: " + " · ".join(f"{labels[r]}: {', '.join(ss.files.get(r, []))}" for r, _ in SLOTS)
               + f" · чтение: {ss.get('source', '')}")

    if res["problems"]:
        st.markdown("#### Что не так")
        for n, p in enumerate(res["problems"]):
            show_problem(n, p, labels)

    notes = [c for c in res["checks"] if c["status"] == C.OK and c["note"]]
    if notes:
        st.markdown("#### Пометки")
        for c in notes:
            st.markdown(f"{badge(C.OK)} &nbsp; {c['what']}: {c['note']} — "
                        + "; ".join(f"{k}: {val}" for k, val in c["values"].items()), unsafe_allow_html=True)

    with st.expander("Все поля и проверки"):
        rows = field_rows(ss.docs, labels, ss.edited)
        df = pd.DataFrame(rows, columns=["Документ", "Поле", "Значение", "Статус чтения", "Исправлено"])
        roles = {lab: r for r, lab in labels.items()}
        edited_df = st.data_editor(df, disabled=["Документ", "Поле", "Статус чтения", "Исправлено"],
                                   hide_index=True, use_container_width=True, key="grid")
        changed = edited_df["Значение"] != df["Значение"]
        if changed.any():
            for _, row in edited_df[changed].iterrows():
                set_field(roles[row["Документ"]], row["Поле"], str(row["Значение"]))
            del ss["grid"]
            st.rerun()
        checks = [(x["rule"], x["what"], x["status"], "; ".join(f"{k}: {val}" for k, val in x["values"].items()),
                   x["note"]) for c in res["checks"] for x in [c] + c["dependents"]]
        st.dataframe(pd.DataFrame(checks, columns=["Правило", "Проверка", "Статус", "Значения", "Пометка"]),
                     hide_index=True, use_container_width=True)

    c1, c2, c3, _ = st.columns([1, 1, 1, 3])
    with c1:
        if st.button("Подтвердить", type="primary"):
            ss.confirmed = f"{datetime.now().strftime('%d.%m.%Y %H:%M')}, итог «{v}»"
    report = html_report(res, ss.docs, ss.files, ss.edited, ss.confirmed)
    with c2:
        st.download_button("Скачать отчёт", report.encode("utf-8"), "otchet_proverki.html", "text/html")
    with c3:
        st.download_button("Скачать CSV", csv_report(res).encode("utf-8-sig"), "proverki.csv", "text/csv")
    if ss.confirmed:
        st.success(f"Подтверждено: {ss.confirmed}. Правки после подтверждения сбросят его.")


main()
