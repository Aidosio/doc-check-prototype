#!/usr/bin/env python3
"""Сравнить два чтения одного комплекта поле за полем (значение и статус).

    python diff_readings.py results/claude-haiku-5-5-cli/kits/C01 results/claude-haiku-5-5/kits/C01

Нужно для шага 0 дня 4: тот же промпт через API и через подписку должен дать то же чтение.
"""
import json
import sys
from pathlib import Path

import schema as S


def flat(doc):
    out = {"doc_type": doc.get("doc_type")}
    for f in S.HEADER_FIELDS:
        v = doc.get(f) or {}
        out[f] = (v.get("status"), (v.get("value") or "").strip())
    for i, it in enumerate(doc.get("items") or []):
        for f in S.ITEM_FIELDS:
            v = it.get(f) or {}
            out[f"items[{i}].{f}"] = (v.get("status"), (v.get("value") or "").strip())
    return out


def main(a, b):
    a, b = Path(a), Path(b)
    diffs, total = 0, 0
    for fa in sorted(a.glob("*.json")):
        fb = b / fa.name
        if not fb.exists():
            print(f"{fa.name}: нет во втором чтении")
            diffs += 1
            continue
        ra, rb = json.loads(fa.read_text(encoding="utf-8")), json.loads(fb.read_text(encoding="utf-8"))
        da, db = flat(ra["document"]), flat(rb["document"])
        for k in sorted(set(da) | set(db)):
            total += 1
            if da.get(k) != db.get(k):
                diffs += 1
                print(f"{fa.stem} · {k}: {da.get(k)} → {db.get(k)}")
        print(f"{fa.stem}: {ra.get('seconds')} с / {rb.get('seconds')} с; "
              f"${ra.get('cost_usd') or ra.get('api_equivalent_usd') or 0:.4f} / ${rb.get('cost_usd') or rb.get('api_equivalent_usd') or 0:.4f}")
    print(f"\nПолей: {total}, отличий: {diffs}.")
    return 1 if diffs else 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
