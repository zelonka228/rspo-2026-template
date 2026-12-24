"""Як репліка зливає свою версію з чужою. Крок 4 — ваш.

Версія — це dict:
    {"znach": <значення>, "ts": <час запису за годинником репліки>, "vuzol": "R1"}
Для журналу замірів `znach` — список записів {"id": "a1b2c3", "tekst": "...", "vuzol": "R1"}.

Перевірка: `python perevirka_zlyttia.py`.
"""


def lww(mia, chuzha):
    """останній запис виграє (LWW) — за часом репліки, при рівності — за іменем

    mia — версія цієї репліки (або None, якщо ключа ще немає), chuzha — версія сусіда.
    Повертає версію, яка лишиться на репліці.
    """
    if mia is None:
        return chuzha
    if chuzha is None:
        return mia
    return max(mia, chuzha, key=lambda v: (v["ts"], v["vuzol"]))

def obyednaty(mia, chuzha):
    """об'єднання множин записів за id; скаляри — LWW"""
    if mia is None or chuzha is None:
        return lww(mia, chuzha)
    if not (isinstance(mia["znach"], list) and isinstance(chuzha["znach"], list)):
        return lww(mia, chuzha)
    # id є незмінним; якщо суперечливий payload, детермінований вибір не залежить від порядку.
    import json
    records = {}
    for row in mia["znach"] + chuzha["znach"]:
        key = row["id"]
        old = records.get(key)
        if old is None or json.dumps(row, sort_keys=True) < json.dumps(old, sort_keys=True):
            records[key] = row
    removed = set(mia.get("vydaleni", [])) | set(chuzha.get("vydaleni", []))
    result = dict(lww(mia, chuzha))
    result["znach"] = [records[k] for k in sorted(records) if k not in removed]
    if removed:
        result["vydaleni"] = sorted(removed)
    return result
