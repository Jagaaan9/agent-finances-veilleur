"""Moteur de probabilités du veilleur, sans IA et sans numpy (tourne tel quel sur GitHub Actions).

Repris du « Quant Volatility Stack » vu sur X le 26/11/2026 (bot Polymarket sur le bitcoin) :
1. HAR (Corsi 2009) : la volatilité de demain se prévoit avec celle d'hier, de la semaine et du mois.
   ln(v_futur) = b0 + b1 ln(RV_jour) + b5 ln(RV_semaine) + b22 ln(RV_mois)
   (le bot utilise 1, 5 et 15 minutes ; ici ce sont 1, 5 et 22 jours de bourse, l'horizon de l'agent).
2. Student-t : les marchés ont des queues plus épaisses qu'une loi normale. Avec la variance prévue on en tire
   P(cours < K à l'horizon) = T_nu[(ln(K/S) - mu) / s].
Le bot compare cette probabilité au prix du contrat. Ici, pas de contrat : on s'en sert pour
- mesurer un mouvement en « sigmas » (un -4 % sur le Nasdaq calme est rare, sur une action agitée c'est banal) ;
- donner des fourchettes à 80 % et des probabilités de baisse ou de hausse ;
- tenir un journal de calibration (les fourchettes à 80 % contiennent-elles vraiment 80 % des cours ?).
Rien ici n'est un conseil ni un ordre : ce sont des mesures que l'agent Claude interprète.
"""
from __future__ import annotations

import math

JOUR, SEMAINE, MOIS = 1, 5, 22
VAR_MIN = 1e-10


# ---------------------------------------------------------------- variance réalisée (une valeur par jour)

def variance_jour(o, h, l, c, c_veille):
    """Garman-Klass + saut de nuit (ouverture contre clôture de la veille). Repli : rendement clôture à clôture."""
    try:
        if c_veille and c and c > 0 and c_veille > 0 and o and h and l and min(o, h, l) > 0 and h > l:
            saut = math.log(o / c_veille)
            hl, co = math.log(h / l), math.log(c / o)
            v = saut * saut + 0.5 * hl * hl - (2 * math.log(2) - 1) * co * co
            if v > 0:
                return v
        if c_veille and c and c > 0 and c_veille > 0:
            r = math.log(c / c_veille)
            return max(r * r, VAR_MIN)
    except (TypeError, ValueError, ZeroDivisionError):
        pass
    return None


def series_rv(barres):
    """barres = [{date, o, h, l, c}] triées. Rend [(date, rv, rendement_log, clôture)] (le premier jour sert de veille)."""
    out = []
    for prev, b in zip(barres, barres[1:]):
        v = variance_jour(b["o"], b["h"], b["l"], b["c"], prev["c"])
        if v is None:
            continue
        out.append((b["date"], v, math.log(b["c"] / prev["c"]), b["c"]))
    return out


# ---------------------------------------------------------------- HAR

def _composantes(rvs, t):
    """Les trois entrées du HAR au jour t : jour, moyenne 5 jours, moyenne 22 jours (sur ce qui existe)."""
    d = rvs[t]
    w = rvs[max(0, t - SEMAINE + 1): t + 1]
    m = rvs[max(0, t - MOIS + 1): t + 1]
    return [1.0, math.log(max(d, VAR_MIN)), math.log(max(sum(w) / len(w), VAR_MIN)), math.log(max(sum(m) / len(m), VAR_MIN))]


def _resoudre(a, b):
    """Système linéaire n x n par Gauss avec pivot (n = 4 ici)."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-12:
            raise ValueError("système singulier")
        m[col], m[piv] = m[piv], m[col]
        for r in range(n):
            if r != col:
                f = m[r][col] / m[col][col]
                for k in range(col, n + 1):
                    m[r][k] -= f * m[col][k]
    return [m[i][n] / m[i][i] for i in range(n)]


def echantillon(rvs, h):
    """Couples (X, y) pour apprendre à prévoir la variance moyenne des h jours suivants."""
    xs, ys = [], []
    for t in range(MOIS - 1, len(rvs) - h):
        fut = rvs[t + 1: t + 1 + h]
        xs.append(_composantes(rvs, t))
        ys.append(math.log(max(sum(fut) / h, VAR_MIN)))
    return xs, ys


def ajuster(xs, ys, ridge=1e-6):
    """Moindres carrés (avec un soupçon de ridge). Rend (coefficients, variance des résidus)."""
    if len(ys) < 30:
        raise ValueError("pas assez de jours")
    k = len(xs[0])
    xtx = [[sum(x[i] * x[j] for x in xs) + (ridge if i == j and i else 0) for j in range(k)] for i in range(k)]
    xty = [sum(x[i] * y for x, y in zip(xs, ys)) for i in range(k)]
    beta = _resoudre(xtx, xty)
    res = [y - sum(bi * xi for bi, xi in zip(beta, x)) for x, y in zip(xs, ys)]
    return beta, sum(r * r for r in res) / max(1, len(res) - k)


def prevoir(beta, s2, rvs, t=None):
    """Variance journalière moyenne prévue pour les jours qui suivent t (correction de biais du log incluse)."""
    t = len(rvs) - 1 if t is None else t
    x = _composantes(rvs, t)
    return math.exp(sum(b * xi for b, xi in zip(beta, x)) + s2 / 2)


# ---------------------------------------------------------------- loi de Student

def _betacf(a, b, x):
    """Fraction continue de la bêta incomplète (Numerical Recipes)."""
    qab, qap, qam = a + b, a + 1, a - 1
    c, d = 1.0, 1 - qab * x / qap
    d = 1 / (d if abs(d) > 1e-30 else 1e-30)
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1 + aa * d
        d = 1 / (d if abs(d) > 1e-30 else 1e-30)
        c = 1 + aa / c if abs(c) > 1e-30 else 1 + aa / 1e-30
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1 + aa * d
        d = 1 / (d if abs(d) > 1e-30 else 1e-30)
        c = 1 + aa / c if abs(c) > 1e-30 else 1 + aa / 1e-30
        de = d * c
        h *= de
        if abs(de - 1) < 1e-12:
            break
    return h


def _beta_inc(a, b, x):
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    lbt = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1 - x)
    if x < (a + 1) / (a + b + 2):
        return math.exp(lbt) * _betacf(a, b, x) / a
    return 1 - math.exp(lbt) * _betacf(b, a, 1 - x) / b


def student_cdf(t, nu):
    x = nu / (nu + t * t)
    p = 0.5 * _beta_inc(nu / 2, 0.5, x)
    return 1 - p if t > 0 else p


def student_quantile(p, nu):
    lo, hi = -60.0, 60.0
    for _ in range(100):
        mid = (lo + hi) / 2
        if student_cdf(mid, nu) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def degres_liberte(z):
    """nu tiré de l'excès de kurtosis des rendements standardisés (nu = 4 + 6/k), borné entre 3 et 30."""
    if len(z) < 40:
        return None
    n = len(z)
    m = sum(z) / n
    v = sum((x - m) ** 2 for x in z) / n
    if v <= 0:
        return None
    k = sum((x - m) ** 4 for x in z) / n / (v * v) - 3
    return 30.0 if k <= 0.2 else min(30.0, max(3.0, 4 + 6 / k))


def proba_sous(prix, seuil, var_horizon, nu, mu=0.0):
    """P(cours < seuil à l'horizon). L'échelle s est réglée pour que la variance de la Student vaille var_horizon."""
    s = math.sqrt(var_horizon * (nu - 2) / nu)
    return student_cdf((math.log(seuil / prix) - mu) / s, nu)


def fourchette(prix, var_horizon, nu, niveau=0.8):
    s = math.sqrt(var_horizon * (nu - 2) / nu)
    q = student_quantile(0.5 + niveau / 2, nu)
    return prix * math.exp(-q * s), prix * math.exp(q * s)


def rarete(z, nu):
    """Un mouvement de z sigmas arrive environ 1 jour sur N (bilatéral)."""
    sd = math.sqrt(nu / (nu - 2))
    p = 2 * (1 - student_cdf(abs(z) * sd, nu))
    return round(1 / p) if p > 0 else None


# ---------------------------------------------------------------- modèle complet

class Modele:
    """Un HAR par horizon (1 et 5 jours). Ajusté sur le symbole s'il a assez d'historique, sinon modèle commun."""

    def __init__(self, h_coefs, nu, source):
        self.h_coefs, self.nu, self.source = h_coefs, nu, source
        self.echelle = {h: 1.0 for h in h_coefs}

    @classmethod
    def ajuster_sur(cls, liste_series, horizons=(1, 5), source="propre"):
        """liste_series = [series_rv(...)]. Le HAR apprend sur la variance haut/bas, puis l'échelle est recalée
        sur les vrais rendements (sinon les fourchettes sont trop larges ou trop étroites selon la source)."""
        liste_rvs = [[v for _, v, _, _ in s] for s in liste_series]
        h_coefs = {}
        for h in horizons:
            xs, ys = [], []
            for rvs in liste_rvs:
                a, b = echantillon(rvs, h)
                xs += a
                ys += b
            h_coefs[h] = ajuster(xs, ys)
        m = cls(h_coefs, None, source)
        for h in horizons:
            ratios = []
            for s, rvs in zip(liste_series, liste_rvs):
                rets = [r for _, _, r, _ in s]
                for t in range(MOIS - 1, len(rvs) - h):
                    ratios.append(sum(rets[t + 1: t + 1 + h]) ** 2 / (m.variance(rvs, h, t) * h))
            if len(ratios) >= 30:
                m.echelle[h] = min(4.0, max(0.25, sum(ratios) / len(ratios)))
        return m

    def variance(self, rvs, h, t=None):
        """Variance journalière moyenne prévue sur les h jours qui suivent t."""
        beta, s2 = self.h_coefs[h]
        return prevoir(beta, s2, rvs, t) * self.echelle[h]


def apprendre(historiques, min_jours=150):
    """historiques = {symbole: series_rv(...)}. Rend {symbole: Modele} + le modèle commun (clé None)."""
    longs = {s: h for s, h in historiques.items() if len(h) >= min_jours}
    modeles = {}
    commun = None
    if longs:
        commun = Modele.ajuster_sur(list(longs.values()), source="commun")
        commun.nu = _nu_de(commun, list(longs.values())) or 5.0
    for s, h in historiques.items():
        if s in longs:
            try:
                m = Modele.ajuster_sur([h])
                m.nu = _nu_de(m, [h]) or (commun.nu if commun else 5.0)
                modeles[s] = m
                continue
            except ValueError:
                pass
        if commun:
            modeles[s] = commun
    modeles[None] = commun
    return modeles


def _nu_de(modele, series):
    z = []
    for h in series:
        rvs = [v for _, v, _, _ in h]
        rets = [r for _, _, r, _ in h]
        for t in range(MOIS - 1, len(rvs) - 1):
            z.append(rets[t + 1] / math.sqrt(modele.variance(rvs, 1, t)))
    return degres_liberte(z)


def analyser(symbole, serie, modele, prix_actuel=None, jour_pct=None, seuils_pct=(5, 10), jours_an=252):
    """Toutes les mesures d'un symbole. serie = series_rv(barres) (jours terminés uniquement)."""
    if not modele or len(serie) < 3:
        return None
    rvs = [v for _, v, _, _ in serie]
    nu = modele.nu or 5.0
    prix = prix_actuel or serie[-1][3]
    v1 = modele.variance(rvs, 1)
    v5 = modele.variance(rvs, 5) * 5
    sig1 = math.sqrt(v1)
    out = {
        "modele": modele.source, "jours_historique": len(serie), "degres_liberte": round(nu, 1),
        "sigma_jour_pct": round(sig1 * 100, 2),
        "vol_annuelle_pct": round(math.sqrt(v1 * jours_an) * 100, 1),
        "fourchette80_1j": [round(x, 4) for x in fourchette(prix, v1, nu)],
        "fourchette80_5j": [round(x, 4) for x in fourchette(prix, v5, nu)],
    }
    for p in seuils_pct:
        out[f"proba_baisse_{p}pct_5j"] = round(proba_sous(prix, prix * (1 - p / 100), v5, nu) * 100, 1)
        out[f"proba_hausse_{p}pct_5j"] = round((1 - proba_sous(prix, prix * (1 + p / 100), v5, nu)) * 100, 1)
    if len(rvs) >= 60:
        hist = sorted(math.sqrt(v) for v in rvs[-250:])
        med = hist[len(hist) // 2]
        ratio = sig1 / med if med else 1
        out["regime"] = "calme" if ratio < 0.8 else ("agité" if ratio > 1.4 else "normal")
        out["vol_vs_mediane_an"] = round(ratio, 2)
    if jour_pct is not None:
        z = math.log(1 + jour_pct / 100) / sig1
        out["mouvement_du_jour_sigma"] = round(z, 2)
        out["rarete_1_jour_sur"] = rarete(z, nu)
    return out


# ---------------------------------------------------------------- journal de calibration

def enregistrer_prevision(journal, symbole, serie, modele, max_lignes=4000):
    """Une prévision par symbole et par jour terminé : fourchettes à 80 % pour J+1 et J+5 (en jours de cotation)."""
    if not modele or len(serie) < 3:
        return False
    date, _, _, prix = serie[-1]
    cle = f"{symbole}|{date}"
    if any(l["cle"] == cle for l in journal[-400:]):
        return False
    rvs = [v for _, v, _, _ in serie]
    nu = modele.nu or 5.0
    journal.append({"cle": cle, "symbole": symbole, "date": date, "prix": prix,
                    "f1": [round(x, 6) for x in fourchette(prix, modele.variance(rvs, 1), nu)],
                    "f5": [round(x, 6) for x in fourchette(prix, modele.variance(rvs, 5) * 5, nu)]})
    del journal[:-max_lignes]
    return True


def verifier(journal, series):
    """Compare les prévisions passées aux clôtures réelles. series = {symbole: series_rv}. Modifie le journal."""
    for l in journal:
        serie = series.get(l["symbole"])
        if not serie:
            continue
        dates = [d for d, _, _, _ in serie]
        if l["date"] not in dates:
            continue
        i = dates.index(l["date"])
        for h, k in ((1, "f1"), (5, "f5")):
            ok = f"ok{h}"
            if ok in l or i + h >= len(serie):
                continue
            c = serie[i + h][3]
            l[ok] = l[k][0] <= c <= l[k][1]


def bilan(journal, derniers=500):
    """Part des clôtures tombées dans la fourchette à 80 % (idéal : 80 %)."""
    out = {}
    for h in (1, 5):
        res = [l[f"ok{h}"] for l in journal if f"ok{h}" in l][-derniers:]
        if res:
            out[f"couverture_{h}j_pct"] = round(100 * sum(res) / len(res), 1)
            out[f"verifiees_{h}j"] = len(res)
    return out
