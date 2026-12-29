"""Contrôle honnête du moteur sur les vrais cours : apprend sur les 60 premiers % de l'historique,
puis compte combien de clôtures tombent dans les fourchettes à 80 % sur le reste (jamais vu par le modèle).
Lancer : python backtest_probabilites.py   (idéal : environ 80 % partout)."""
import json
import os
import sys

import probabilites as pb
import veilleur

cfg = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"), encoding="utf-8"))
items = [it for it in cfg["positions"] + cfg["indices"] if it.get("yahoo")]
series = {}
for it in items:
    try:
        series[it["yahoo"]] = pb.series_rv(veilleur.yahoo_barres(it["yahoo"])[0])
    except Exception as e:
        print("!", it["yahoo"], e)
appr = {s: v[: int(len(v) * 0.6)] for s, v in series.items()}
modeles = pb.apprendre(appr)
tot1 = ok1 = tot5 = ok5 = 0
print(f"{'symbole':12} {'modèle':7} {'nu':>5} {'jours test':>10} {'80% à 1 j':>10} {'80% à 5 j':>10}")
for s, serie in series.items():
    m = modeles.get(s)
    if not m:
        continue
    rvs = [v for _, v, _, _ in serie]
    debut = max(len(appr[s]), pb.MOIS)
    a1 = b1 = a5 = b5 = 0
    for t in range(debut, len(serie) - 1):
        lo, hi = pb.fourchette(serie[t][3], m.variance(rvs, 1, t), m.nu)
        a1 += lo <= serie[t + 1][3] <= hi
        b1 += 1
        if t + 5 < len(serie):
            lo, hi = pb.fourchette(serie[t][3], m.variance(rvs, 5, t) * 5, m.nu)
            a5 += lo <= serie[t + 5][3] <= hi
            b5 += 1
    tot1 += b1; ok1 += a1; tot5 += b5; ok5 += a5
    if b1:
        print(f"{s:12} {m.source:7} {m.nu:5.1f} {b1:10} {100*a1/b1:9.1f}% {100*a5/max(1,b5):9.1f}%")
print(f"{'TOTAL':12} {'':7} {'':5} {tot1:10} {100*ok1/max(1,tot1):9.1f}% {100*ok5/max(1,tot5):9.1f}%")
sys.exit(0 if tot1 and 74 <= 100 * ok1 / tot1 <= 86 else 1)
