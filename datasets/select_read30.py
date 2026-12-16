#!/usr/bin/env python3
"""Отбор 30 документов из drew-ipp для теста чтения и арифметики.
10 обычных PDF, 10 фото, 5 сканов, 5 с несходящимися итогами. Seed фиксирован."""
import json, random, sys
from pathlib import Path

SEED = 20261216
here = Path(__file__).resolve().parent
manifest = json.loads((here / "drew-ipp/corpus/v1/manifest.json").read_text(encoding="utf-8"))
docs = manifest["documents"]
rng = random.Random(SEED)

inconsistent = [d for d in docs if "inconsistent" in d["tags"]]
bad_ids = {d["doc_id"] for d in inconsistent}

# сканы: по одному на каждый тип скана, средняя тяжесть
scans = sorted([d for d in docs if d["category"] == "scan" and d["severity"] == "moderate"], key=lambda d: d["doc_id"])

# фото: 10 разных проблем из 15, тяжесть по кругу mild/moderate/severe
photos_all = [d for d in docs if d["category"] == "photo"]
kinds = sorted({d["degradations"][0]["kind"] for d in photos_all})
chosen_kinds = sorted(rng.sample(kinds, 10))
sev = ["mild", "moderate", "severe"]
photos = []
for i, k in enumerate(chosen_kinds):
    photos.append(next(d for d in photos_all if d["degradations"][0]["kind"] == k and d["severity"] == sev[i % 3]))

# обычные PDF: без несходящихся итогов, по возможности из разных категорий
pdfs_all = [d for d in docs if d["render"] == "pdf" and d["doc_id"] not in bad_ids]
by_cat = {}
for d in sorted(pdfs_all, key=lambda d: d["doc_id"]):
    by_cat.setdefault(d["category"], []).append(d)
cats = sorted(by_cat)
pdfs = []
while len(pdfs) < 10:
    for c in cats:
        pool = [d for d in by_cat[c] if d not in pdfs]
        if pool and len(pdfs) < 10:
            pdfs.append(rng.choice(pool))

assert len(pdfs) == 10 and len(photos) == 10 and len(scans) == 5 and len(inconsistent) == 5

def row(d, group):
    return {"group": group, "doc_id": d["doc_id"], "file": "drew-ipp/corpus/v1/" + d["file"],
            "answer": f"drew-ipp/corpus/v1/answers/{d['doc_id']}.json", "category": d["category"],
            "severity": d["severity"], "tags": d["tags"], "description": d["description"]}

out = {"source": "drew-ipp/invoice-extraction-benchmark (CC-BY-4.0, InvoiceParser Pro)", "seed": SEED,
       "purpose": "тест чтения и арифметики, не сверки",
       "documents": [row(d, "pdf") for d in pdfs] + [row(d, "photo") for d in photos]
                    + [row(d, "scan") for d in scans] + [row(d, "inconsistent_totals") for d in inconsistent]}
for r in out["documents"]:
    assert (here / r["file"]).exists() and (here / r["answer"]).exists(), r["doc_id"]
(here / "selection_read30.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
for r in out["documents"]:
    print(f'{r["group"]:20} {r["doc_id"]:40} {r["category"]:10} {r["severity"]}')
