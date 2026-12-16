#!/usr/bin/env python3
"""Весь путь на комплектах: чтение (Claude Haiku 5.5) -> сверка (compare.py) -> итог и отчёт.

По умолчанию только комплекты настройки C01, C03, C05, E02, U01. Остальные — финальный тест (--final).
Чтение кэшируется там же, где у eval_extract.py: results/<модель>[-cli]/kits/<ID>/<документ>.json,
повторный запуск не платит второй раз (--force, чтобы перечитать).

    python run_path.py                       # локальный тест через подписку Claude Code (по умолчанию)
    python run_path.py --backend api         # через API (ключ из ANTHROPIC_API_KEY)
    python run_path.py --source key          # без нейросети: чтение из answer_key.json (проверка сверки и экрана)

Отчёты: results/sverka/<ID>.html, сводка: results/2_sverka_put.md (папка results/ не в git: каждый прогон
пересобирает их заново, рабочая копия остаётся чистой)
"""
import argparse
import json
import sys
from pathlib import Path

import compare as C
from key_readings import key_reading
from report_html import html_report

ROOT = Path(__file__).resolve().parent
TUNE = ["C01", "C03", "C05", "E02", "U01"]
EXPECTED = {"clean": C.VERDICT_OK, "error": C.VERDICT_BAD, "unreadable": C.VERDICT_CHECK}


def read_kit(kit, backend, model, force, source):
    """Вернуть {роль: Document dict}, секунды, цену, папку с чтением."""
    docs, secs, cost = {}, 0.0, 0.0
    tag = "key" if source == "key" else (model if backend == "api" else f"{model}-cli")
    folder = ROOT / "results" / tag / "kits" / kit["id"]
    for role, doc in (("zayavka", "zayavka"), ("transport", kit["transport_doc"]), ("schet", "schet")):
        cache = folder / f"{doc}.json"
        if source == "key":
            res = {"document": key_reading(kit, doc), "seconds": 0, "cost_usd": 0, "source": "answer_key"}
        elif cache.exists() and not force:
            res = json.loads(cache.read_text(encoding="utf-8"))
        else:
            from extract import extract, extract_cli
            fn = extract_cli if backend == "cli" else extract
            paths = [str(ROOT / "kits" / kit["id"] / n) for n in kit["files"][doc]]
            res = fn(paths, model)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        docs[role] = res["document"]
        secs += res.get("seconds") or 0
        cost += res.get("cost_usd") or res.get("api_equivalent_usd") or 0
    return docs, secs, cost, folder


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kits", nargs="*", default=TUNE)
    ap.add_argument("--final", action="store_true", help="разрешить комплекты финального теста")
    ap.add_argument("--backend", choices=["api", "cli"], default="cli")
    ap.add_argument("--model", default="claude-haiku-5-5")
    ap.add_argument("--source", choices=["model", "key"], default="model")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    extra = [k for k in args.kits if k not in TUNE]
    if extra and not args.final and args.source == "model":
        sys.exit(f"{extra} — комплекты финального теста. Запуск через нейросеть только с --final.")
    key = json.loads((ROOT / "kits" / "answer_key.json").read_text(encoding="utf-8"))
    kits = {k["id"]: k for k in key["kits"]}
    out_dir = ROOT / "results" / "sverka"
    out_dir.mkdir(parents=True, exist_ok=True)
    lines = ["# Весь путь: чтение → сверка", "",
             f"Чтение: {'ключ ответов (без нейросети)' if args.source == 'key' else args.model + ' / ' + args.backend}", "",
             "| Комплект | Ожидается | Итог | Главные причины | Проверьте / не прочитано | Время, с | Цена, $ | Верно |",
             "|---|---|---|---|---|---|---|---|"]
    ok_all = True
    for kid in args.kits:
        kit = kits[kid]
        docs, secs, cost, folder = read_kit(kit, args.backend, args.model, args.force, args.source)
        res = C.compare(docs)
        exp = EXPECTED[kit["kind"]]
        bad = [p for p in res["problems"] if p["status"] == C.BAD]
        other = [p for p in res["problems"] if p["status"] != C.BAD]
        good = res["verdict"] == exp
        if kit["kind"] == "error":
            good &= len(bad) == 1 and bad[0]["rule"] == kit["main_error"]["rule"]
        ok_all &= good
        (out_dir / f"{kid}.html").write_text(html_report(res, docs, {"чтение": [str(folder.relative_to(ROOT))]}),
                                             encoding="utf-8")
        lines.append(f"| {kid} | {exp} | {res['verdict']} | {'; '.join(p['what'] for p in bad) or '—'} | "
                     f"{'; '.join(p['what'] for p in other) or '—'} | {secs:.0f} | {cost:.3f} | "
                     f"{'да' if good else 'НЕТ'} |")
        print(f"{kid}: {res['verdict']} (ожидается {exp}) {'OK' if good else 'НЕ ТАК'}")
        for p in res["problems"]:
            print(f"   [{p['status']}] {p['what']} — " + "; ".join(f"{k}: {v}" for k, v in p["values"].items()))
    (ROOT / "results" / "2_sverka_put.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\nСводка: results/2_sverka_put.md, отчёты: results/sverka/")
    sys.exit(0 if ok_all else 1)


if __name__ == "__main__":
    main()
