"""Veilleur 24h/24 d'un agent finances personnel.

Il ne décide RIEN. Toutes les 10 minutes (GitHub Actions, gratuit, sans IA) il ramasse
tout ce qui bouge et l'écrit dans signaux.json :
- ses positions et les grands indices du monde ;
- les plus fortes hausses, baisses et volumes du jour, les petites valeurs en croissance ;
- les gros titres économiques (France, monde, Chine, IA, IPO, rachats, résultats...).
L'agent Claude lit signaux.json à chacun de ses passages, analyse et décide.
Le veilleur réveille l'agent tout de suite seulement si quelque chose de gros bouge
(position ou marché), avec un nombre maximum de réveils par jour pour économiser les tokens.

Depuis le 28/11/2026 (probabilites.py) : chaque heure, un modèle HAR + Student-t (repris d'un bot Polymarket)
mesure le risque de chaque position et indice : mouvement du jour en sigmas, fourchettes à 80 %, probabilités
de -5/-10 % et +5/+10 % à 5 jours. Réveil aussi quand un mouvement dépasse `reveil_sigma_defaut` sigmas.
calibration.json garde chaque prévision et vérifie après coup si les fourchettes tiennent (idéal 80 %).
Contrôles : python -m unittest test_probabilites ; python backtest_probabilites.py (vrais cours, 78 % au 28/11).

Depuis le 28/12/2026 (alertes.py) : une alerte ne part que si un marché ouvert vient de bouger fort, jamais la nuit,
une seule fois par secousse. Les titres de journaux ne sonnent plus, sauf cotation suspendue : l'agent les lit
en tête de resume.md à son passage suivant. Seul l'agent reçoit le détail. Le téléphone sonne par l'espace privé de l'utilisateur
(secrets ALERTE_URL et ALERTE_JETON), qui ne reçoit aucun texte et choisit sa phrase. S'il ne répond pas, un message GitHub
public et neutre le remplace.
Contrôle : python -m unittest test_alertes (sous Windows : python -m pip install tzdata avant).
"""
import json
import math
import os
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import alertes as al
import probabilites as pb

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))
STATE_PATH = os.path.join(HERE, "state.json")
SIGNALS_PATH = os.path.join(HERE, "signaux.json")
CALIB_PATH = os.path.join(HERE, "calibration.json")
PROBAS = {"actif": True, "rafraichir_min": 60, "seuils_pct": [5, 10], **CONFIG.get("probas", {})}
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}
YAHOO_UA = {"User-Agent": "Mozilla/5.0"}  # Yahoo renvoie 429 à l'en-tête Chrome complet (vérifié le 28/11/2026)

ALERTE_URL = os.environ.get("ALERTE_URL", "").strip()
ALERTE_JETON = os.environ.get("ALERTE_JETON", "").strip()
ALERTE_DELAI = 8   # secondes
ROUTINE_URL = os.environ.get("ROUTINE_FIRE_URL", "")
ROUTINE_TOKEN = os.environ.get("ROUTINE_TOKEN", "")
PAGE = CONFIG["page_url"]
NOW = datetime.now(timezone.utc)
TODAY = NOW.strftime("%Y-%m-%d")


def load(path, default):
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return default


def get(url, timeout=20, headers=None):
    req = urllib.request.Request(url, headers=headers or UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


TV_COLS = ["name", "description", "close", "change", "Perf.1M", "currency", "volume", "relative_volume_10d_calc",
           "market_cap_basic", "price_earnings_ttm", "exchange", "sector"]


def tv_post(screener, payload):
    req = urllib.request.Request(f"https://scanner.tradingview.com/{screener}/scan", data=json.dumps(payload).encode(),
                                 headers={**UA, "Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read()).get("data", [])


def tv_row(d):
    v = dict(zip(TV_COLS, d["d"]))
    return {"symbole": d["s"], "nom": v["description"] or v["name"], "prix": v["close"], "devise": v["currency"] or "",
            "jour_pct": round(v["change"], 2) if v["change"] is not None else None,
            "mois_pct": round(v["Perf.1M"], 2) if v["Perf.1M"] is not None else None,
            "volume": v["volume"], "volume_relatif": round(v["relative_volume_10d_calc"], 2) if v["relative_volume_10d_calc"] else None,
            "capitalisation": v["market_cap_basic"], "per": round(v["price_earnings_ttm"], 1) if v["price_earnings_ttm"] else None,
            "bourse": v["exchange"], "secteur": v["sector"]}


def tv_quote(symbol):
    for scr in ("global", "america", "cfd", "forex", "crypto"):
        try:
            rows = tv_post(scr, {"symbols": {"tickers": [symbol]}, "columns": TV_COLS})
        except Exception:
            continue
        if rows:
            return tv_row(rows[0])
    return None


def tv_screen(market, sort_by, order, extra_filter=None, n=10):
    flt = [{"left": "market_cap_basic", "operation": "greater", "right": 2e8},
           {"left": "volume", "operation": "greater", "right": 1e5}] + (extra_filter or [])
    rows = tv_post(market, {"filter": flt, "columns": TV_COLS, "sort": {"sortBy": sort_by, "sortOrder": order},
                            "range": [0, n], "options": {"lang": "fr"}})
    return [tv_row(r) for r in rows]


def quote(symbol):
    if ":" in symbol:
        return tv_quote(symbol)
    return yahoo_quote(symbol)


def yahoo_quote(symbol):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?interval=1d&range=1mo"
    res = json.loads(get(url, headers=YAHOO_UA))["chart"]["result"][0]
    meta = res["meta"]
    closes = [c for c in (res.get("indicators", {}).get("quote", [{}])[0].get("close") or []) if c]
    price, prev = meta.get("regularMarketPrice"), meta.get("chartPreviousClose") or meta.get("previousClose")
    if price is None:
        return None
    day = (price - closes[-2]) / closes[-2] * 100 if len(closes) >= 2 else ((price - prev) / prev * 100 if prev else None)
    month = (price - closes[0]) / closes[0] * 100 if closes else None
    return {"prix": round(price, 4), "devise": meta.get("currency", ""), "jour_pct": round(day, 2) if day is not None else None,
            "mois_pct": round(month, 2) if month is not None else None}


def yahoo_barres(symbol, rng="2y"):
    """Barres quotidiennes TERMINÉES (la séance en cours est retirée). Rend (barres, jours de cotation par an)."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?interval=1d&range={rng}"
    res = json.loads(get(url, headers=YAHOO_UA))["chart"]["result"][0]
    meta, q = res["meta"], res["indicators"]["quote"][0]
    decal = meta.get("gmtoffset") or 0
    par_date = {}
    for i, t in enumerate(res.get("timestamp") or []):
        c = q["close"][i]
        if c is None:
            continue
        d = datetime.fromtimestamp(t + decal, timezone.utc)
        par_date[d.strftime("%Y-%m-%d")] = {"date": d.strftime("%Y-%m-%d"), "o": q["open"][i], "h": q["high"][i], "l": q["low"][i], "c": c, "wd": d.weekday()}
    barres = [par_date[k] for k in sorted(par_date)]
    seance = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
    if barres and seance.get("start") and seance.get("end") and seance["start"] <= NOW.timestamp() < seance["end"] + 900:
        barres = barres[:-1]
    jours_an = 365 if any(b["wd"] >= 5 for b in barres[-60:]) else 252
    return barres, jours_an


def calculer_probas(state, sig):
    """Toutes les heures : apprend le modèle HAR + Student-t sur l'historique de chaque symbole, met à jour le
    journal de calibration et garde les mesures dans state["probas"] (les alertes en sigmas les utilisent à chaque passage)."""
    if not PROBAS["actif"]:
        return state.get("probas", {})
    dernier = state.get("probas_maj", "")
    if dernier and NOW - datetime.fromisoformat(dernier) < timedelta(minutes=PROBAS["rafraichir_min"]):
        return state.get("probas", {})
    items = [it for it in CONFIG["positions"] + CONFIG["indices"] if it.get("yahoo")]
    series, jours_an = {}, {}
    for it in items:
        try:
            barres, jours_an[it["symbole"]] = yahoo_barres(it["yahoo"])
            series[it["symbole"]] = pb.series_rv(barres)
        except Exception as e:
            sig["erreurs"].append(f"historique {it['yahoo']}: {e}")
    if not series:
        return state.get("probas", {})
    modeles = pb.apprendre(series)
    journal = load(CALIB_PATH, [])
    pb.verifier(journal, series)
    probas = {}
    for it in items:
        s = it["symbole"]
        if s not in series:
            continue
        a = pb.analyser(s, series[s], modeles.get(s), seuils_pct=PROBAS["seuils_pct"], jours_an=jours_an[s])
        if a:
            probas[s] = {"nom": it["nom"], "base": series[s][-1][3], "base_date": series[s][-1][0], **a}
            pb.enregistrer_prevision(journal, s, series[s], modeles.get(s))
    json.dump(journal, open(CALIB_PATH, "w", encoding="utf-8"), ensure_ascii=False)
    state["probas"], state["probas_maj"], state["calibration"] = probas, NOW.isoformat(), pb.bilan(journal)
    return probas


def sigma_du_jour(pr, jour_pct):
    """Mouvement du jour en sigmas du modèle, et sa rareté (1 jour sur N)."""
    if not pr or jour_pct is None or jour_pct <= -100:
        return None, None
    z = math.log(1 + jour_pct / 100) / (pr["sigma_jour_pct"] / 100)
    return round(z, 2), pb.rarete(z, pr["degres_liberte"])


def screener(scr_id, count=15):
    url = f"https://query1.finance.yahoo.com/v1/finance/screener/predefined/saved?scrIds={scr_id}&count={count}&lang=fr-FR&region=FR"
    data = json.loads(get(url))
    out = []
    for q in data["finance"]["result"][0]["quotes"]:
        out.append({
            "symbole": q.get("symbol"), "nom": q.get("shortName") or q.get("longName"),
            "prix": q.get("regularMarketPrice"), "jour_pct": round(q.get("regularMarketChangePercent") or 0, 2),
            "volume": q.get("regularMarketVolume"), "volume_moyen_3m": q.get("averageDailyVolume3Month"),
            "capitalisation": q.get("marketCap"), "per": q.get("trailingPE"), "bourse": q.get("fullExchangeName"),
        })
    return out


def headlines(query, lang):
    hl, gl = ("fr", "FR") if lang == "fr" else ("en-US", "US")
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode({"q": query + " when:1d", "hl": hl, "gl": gl, "ceid": f"{gl}:{hl.split('-')[0]}"})
    root = ET.fromstring(get(url))
    return [{"titre": i.findtext("title", ""), "lien": i.findtext("link", ""), "date": i.findtext("pubDate", ""), "id": i.findtext("guid", "")}
            for i in root.iter("item")][:20]


def cle_titre(titre):
    """Titre sans la source finale, la casse ni la ponctuation : le même article republié avec un autre lien a la même clé."""
    return " ".join(re.findall(r"\w+", re.sub(r"\s+-\s+[^-]+$", "", titre).lower()))


class SansDetour(urllib.request.HTTPRedirectHandler):
    """Une redirection emporterait le jeton ailleurs : on n'en suit aucune."""

    def redirect_request(self, *_):
        return None


def notify(genre, cle):
    """Fait sonner le téléphone par l'espace privé. Il ne part que le genre (« alerte » ou « panne ») et la clé, jamais un nom ni un chiffre.
    Vrai si l'espace a pris l'alerte en charge, même s'il choisit de ne pas sonner (déjà dit, heures calmes)."""
    if not (ALERTE_URL and ALERTE_JETON):
        print("[espace privé non configuré]")
        return False
    if not ALERTE_URL.startswith(("https://", "http://127.0.0.1:")):   # 127.0.0.1 : le faux serveur des tests
        raise ValueError("adresse non chiffrée")
    req = urllib.request.Request(ALERTE_URL, data=json.dumps({"genre": genre, "cle": cle}).encode("utf-8"), method="POST",
                                 headers={"Authorization": f"Bearer {ALERTE_JETON}", "Content-Type": "application/json", "User-Agent": "veilleur"})
    with urllib.request.build_opener(SansDetour).open(req, timeout=ALERTE_DELAI) as r:
        reponse = json.loads(r.read(10_000))
        return r.status == 200 and isinstance(reponse, dict) and reponse.get("ok") is True


def github_alert(title, body):
    """Message PUBLIC (n'y mettre que al.message_public). Attribué au propriétaire du dépôt : sans ça, GitHub ne le prévient pas."""
    repo, tok = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    if not (repo and tok):
        return
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/issues", method="POST",
                                 data=json.dumps({"title": title, "body": f"{body}\n\n{PAGE}", "assignees": [repo.split("/")[0]]}).encode("utf-8"),
                                 headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"})
    urllib.request.urlopen(req, timeout=20).read()


def wake_agent(text):
    if not (ROUTINE_URL and ROUTINE_TOKEN):
        print("[routine non configurée]")
        return False
    req = urllib.request.Request(ROUTINE_URL, data=json.dumps({"text": text}).encode("utf-8"), method="POST", headers={
        "Authorization": f"Bearer {ROUTINE_TOKEN}", "anthropic-beta": "experimental-cc-routine-2026-04-01",
        "anthropic-version": "2023-06-01", "Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=30).read()
    return True


def nature(e):
    """Ce qui a raté, sans le texte de l'erreur : il peut contenir une adresse ou un jeton, et signaux.json est public."""
    raison = getattr(e, "reason", None)
    return f"HTTP {e.code}" if hasattr(e, "code") else type(raison if isinstance(raison, Exception) else e).__name__


def prevenir(reveille, contenu, sig):
    """Prévient l'utilisateur : son espace privé d'abord, le message public neutre seulement si l'espace n'a pas pris l'alerte en charge."""
    genre = "alerte" if reveille else "panne"
    try:
        if notify(genre, al.cle_alerte(TODAY, genre, contenu)):
            return
        sig["erreurs"].append("espace privé: pas configuré ou refusé")
    except Exception as e:
        sig["erreurs"].append(f"espace privé: {nature(e)}")
    try:
        github_alert(*al.message_public(reveille))
    except Exception as e:
        sig["erreurs"].append(f"message GitHub: {nature(e)}")


def lignes_probas(sig):
    """Section du résumé pour l'agent : risque mesuré par le modèle HAR + Student-t, et sa fiabilité."""
    pr_all = sig.get("probabilites") or {}
    if not pr_all:
        return []
    seuils = PROBAS["seuils_pct"]
    lines = ["", "PROBABILITÉS (modèle HAR + Student-t repris du bot Polymarket « Quant Volatility Stack », recalculé chaque heure ; "
                 "ce sont des mesures de risque, pas des conseils) :"]
    lines.append("(fourchettes à 80 % depuis la dernière clôture ; P = probabilité à 5 jours ; « commun » = trop peu d'historique, modèle appris sur les autres marchés)")
    for s, pr in pr_all.items():
        regime = f", {pr['regime']} x{pr['vol_vs_mediane_an']}" if pr.get("regime") else ""
        f1, f5 = pr["fourchette80_1j"], pr["fourchette80_5j"]
        p5 = " ".join(f"-{p}%:{pr[f'proba_baisse_{p}pct_5j']}% +{p}%:{pr[f'proba_hausse_{p}pct_5j']}%" for p in seuils)
        commun = f", commun {pr['jours_historique']} j" if pr["modele"] == "commun" else ""
        lines.append(f"- {s} : sigma {pr['sigma_jour_pct']} %/j, vol an {pr['vol_annuelle_pct']} %{regime}{commun} ; "
                     f"{pr['base']:.5g} le {pr['base_date'][5:]} -> 1 j [{f1[0]:.5g} ; {f1[1]:.5g}], 5 j [{f5[0]:.5g} ; {f5[1]:.5g}] ; P {p5}")
    cal = sig.get("calibration") or {}
    if cal.get("verifiees_1j"):
        lines.append(f"FIABILITÉ DU MODÈLE : ses fourchettes à 80 % ont été justes {cal['couverture_1j_pct']} % du temps à 1 jour "
                     f"({cal['verifiees_1j']} vérifiées)" + (f", {cal['couverture_5j_pct']} % à 5 jours ({cal['verifiees_5j']} vérifiées)" if cal.get("verifiees_5j") else "")
                     + ". Proche de 80 % = fiable ; nettement en dessous = il sous-estime le risque.")
    else:
        lines.append("FIABILITÉ DU MODÈLE : journal de calibration en cours de remplissage (premières vérifications demain).")
    lines.append("MÉTHODE : cite ces mesures telles quelles et n'invente jamais une probabilité à toi (ta consigne : confiance faible, moyen ou élevé). "
                 "Si ton avis s'écarte du modèle, explique l'écart avec des faits ; sans fait, pas d'avis tranché.")
    return lines


def digest(sig, paris):
    """Résumé de tout ce que le veilleur a ramassé, envoyé à l'agent (moins de 60 Ko)."""
    moment = {7: "PASSAGE DU MATIN (avant l'ouverture de Trade Republic à 7h30)", 15: "PASSAGE DE L'APRÈS-MIDI (avant l'ouverture de Wall Street à 15h30)",
              23: "PASSAGE DU SOIR (après la clôture américaine) avec bilan du jour"}.get(paris.hour, "PASSAGE")
    lines = [f"{moment}. Voici tout ce que le veilleur a ramassé (données brutes, à toi d'analyser et de décider).", "", "POSITIONS ET INDICES :"]
    for p in sig["positions"] + sig["indices"]:
        extra = f", soit {p['sigma']:+.1f} sigmas (1 jour sur {p['rarete_1_jour_sur']})" if p.get("sigma") is not None else ""
        lines.append(f"- {p['nom']} ({p['symbole']}) : {p['prix']} {p['devise']}, jour {p['jour_pct']} %{extra}, mois {p['mois_pct']} %")
    a_lire = [a for a in sig["actualites"] if a.get("a_lire")][:12]
    if a_lire:
        lines.append("\nÀ LIRE EN PREMIER (titres forts sur tes positions, depuis 48 h ; ils n'ont pas fait sonner le téléphone) :")
        lines += [f"- {a['titre']} ({a['lien']})" for a in a_lire]
    lines += lignes_probas(sig)
    for scr, items in sig["mouvements"].items():
        lines.append(f"\nÉCRAN {scr} :")
        for q in items[:10]:
            lines.append(f"- {q['nom']} ({q['symbole']}, secteur {q.get('secteur')}) jour {q['jour_pct']} %, mois {q.get('mois_pct')} %, prix {q['prix']} {q.get('devise','')}, capi {q['capitalisation']}, PER {q['per']}, volume x{q.get('volume_relatif')} la normale")
    lines.append("\nACTUALITÉS (dernières 48 h) :")
    for a in sig["actualites"][:150]:
        lines.append(f"- [{a['sujet']}] {a['titre']}")
    if sig["erreurs"]:
        lines.append(f"\nSources indisponibles ce passage : {len(sig['erreurs'])} (exemple : {sig['erreurs'][0][:150]})")
    text = "\n".join(lines)
    return text[:60000]


def main():
    state = load(STATE_PATH, {"seen": [], "wakes": {}})
    sig = {"mis_a_jour": NOW.isoformat(), "positions": [], "indices": [], "mouvements": {}, "actualites": [], "erreurs": []}
    urgent = []

    # 0. Probabilités (HAR + Student-t), recalculées au plus une fois par heure
    try:
        probas = calculer_probas(state, sig)
    except Exception as e:
        sig["erreurs"].append(f"probabilités: {e}")
        probas = state.get("probas", {})
    sig["probabilites"], sig["calibration"] = probas, state.get("calibration", {})

    # 1. Positions et indices. Réveil si le mouvement dépasse le seuil en % OU s'il est rare pour ce marché
    #    (en sigmas du modèle : -3 % sur un indice calme peut être plus anormal que -8 % sur une action agitée).
    #    Règles dans alertes.py : marché ouvert, pas la nuit, une secousse = une alerte
    state["wakes"] = {d: n for d, n in state["wakes"].items() if d == TODAY}
    heure = NOW.astimezone(ZoneInfo("Europe/Paris")).hour
    permis = al.heure_permise(heure, CONFIG.get("heures_alerte", [7, 23])) and state["wakes"].get(TODAY, 0) < CONFIG["reveils_max_par_jour"]
    cotations = []
    for grp, key in (("positions", "positions"), ("indices", "indices")):
        for it in CONFIG[grp]:
            try:
                q = quote(it["symbole"])
            except Exception as e:
                sig["erreurs"].append(f"{it['symbole']}: {e}")
                continue
            if not q:
                continue
            z, rare = sigma_du_jour(probas.get(it["symbole"]), q["jour_pct"])
            sig[key].append({"nom": it["nom"], "symbole": it["symbole"], **q, "sigma": z, "rarete_1_jour_sur": rare})
            cotations.append({"nom": re.sub(r"\s*\(.*?\)", "", it["nom"]), "symbole": it["symbole"], "prix": q["prix"], "devise": q["devise"],
                              "jour_pct": q["jour_pct"], "mois_pct": q.get("mois_pct"), "seuil": it["reveil_pct"], "position": grp == "positions", "groupe": it.get("groupe"),
                              "sigma": z, "seuil_sigma": it.get("reveil_sigma", CONFIG.get("reveil_sigma_defaut")), "rare": rare,
                              "cote": al.heure_permise(heure, it.get("heures", [0, 24]))})
    avant = dict(state.get("paliers", {}))
    urgent += al.signaux_cours(cotations, state, TODAY, permis)
    contenu = al.identite(avant, state["paliers"])

    # 2. Ce qui bouge sur tout le marché, dans plusieurs pays
    for ec in CONFIG["ecrans_marche"]:
        try:
            sig["mouvements"][ec["nom"]] = tv_screen(ec["marche"], ec["tri"], ec["ordre"], ec.get("filtre"))
        except Exception as e:
            sig["erreurs"].append(f"écran {ec['nom']}: {e}")

    # 3. Actualités (nouvelles depuis le dernier passage, gardées 48 h dans signaux.json)
    seen = set(state["seen"])
    cutoff = (NOW - timedelta(hours=48)).isoformat()
    previous = [a for a in load(SIGNALS_PATH, {}).get("actualites", []) if a.get("vu_le", "") >= cutoff]
    fresh = []
    # Titres déjà signalés (gardés 14 jours) : un même article ne réveille l'agent qu'une seule fois
    limite = (NOW - timedelta(days=14)).strftime("%Y-%m-%d")
    titres = {k: d for k, d in state.get("titres_alertes", {}).items() if d >= limite}
    for a in previous:
        if re.search(CONFIG["mots_urgents"], a["titre"], re.I):
            titres.setdefault(cle_titre(a["titre"]), TODAY)
    for rq in CONFIG["actualites"]:
        try:
            items = headlines(rq["requete"], rq.get("langue", "fr"))
        except Exception as e:
            sig["erreurs"].append(f"actu {rq['sujet']}: {e}")
            continue
        for h in items:
            hid = h["id"] or h["lien"]
            if hid in seen:
                continue
            seen.add(hid)
            state["seen"].append(hid)
            item = {"sujet": rq["sujet"], "titre": h["titre"], "lien": h["lien"], "date": h["date"], "vu_le": NOW.isoformat()}
            fresh.append(item)
            entreprise = re.sub(r"\s*\(.*?\)$", "", rq["sujet"])
            cle = cle_titre(h["titre"])
            if not rq.get("position") or cle in titres or entreprise.lower() not in h["titre"].lower():
                continue
            grave = al.titre_grave(h["titre"], entreprise, CONFIG.get("mots_graves"))
            if grave or re.search(CONFIG["mots_urgents"], h["titre"], re.I):
                titres[cle] = TODAY
                item["a_lire"] = True   # en tête de resume.md, lu par l'agent à son passage suivant
            if grave:
                state.setdefault("titres_graves", []).append(f"Titre grave sur {entreprise} : {h['titre']} ({h['lien']})")
    sig["actualites"] = (fresh + previous)[:400]
    state["seen"] = state["seen"][-3000:]
    state["titres_alertes"] = titres

    # Premier passage : on mémorise sans réveiller
    if not state.get("initialise"):
        state["initialise"] = True
        state["titres_graves"] = []
    if permis and state.get("titres_graves"):   # un titre grave arrivé la nuit attend le matin, il n'est pas perdu
        urgent += state["titres_graves"]
        contenu += state["titres_graves"]
        state["titres_graves"] = []

    # 4. Réveil de l'agent si quelque chose de gros bouge (plafonné par jour). Le détail ne part qu'à lui ; ensuite le téléphone sonne
    if urgent:
        state["wakes"][TODAY] = state["wakes"].get(TODAY, 0) + 1
        try:
            reveille = wake_agent(al.texte_reveil(urgent, [a for a in sig["actualites"] if a.get("a_lire")][:5]))
        except Exception as e:
            sig["erreurs"].append(f"réveil agent: {nature(e)}")
            reveille = False
        prevenir(reveille, contenu, sig)

    # 5. Rendez-vous d'analyse : 7h, 15h et 23h (heure de Paris), le veilleur envoie à l'agent tout ce qu'il a ramassé
    paris = NOW.astimezone(ZoneInfo("Europe/Paris"))
    slot = f"{paris:%Y-%m-%d}-{paris.hour}"
    if paris.hour in CONFIG["rendez_vous_heures"] and state.get("dernier_rdv") != slot:
        state["dernier_rdv"] = slot
        try:
            wake_agent(digest(sig, paris))
        except Exception as e:
            sig["erreurs"].append(f"rendez-vous agent: {nature(e)}")

    state["flags"] = {}   # remplacé par state["paliers"] (alertes.py) ; gardé vide pour pouvoir revenir à l'ancienne version
    if not os.path.exists(CALIB_PATH):   # le workflow enregistre ce fichier : s'il manque, plus rien n'est mémorisé
        json.dump([], open(CALIB_PATH, "w", encoding="utf-8"))
    json.dump(state, open(STATE_PATH, "w", encoding="utf-8"), ensure_ascii=False)
    json.dump(sig, open(SIGNALS_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    open(os.path.join(HERE, "resume.md"), "w", encoding="utf-8").write(digest(sig, NOW.astimezone(ZoneInfo("Europe/Paris"))))
    print(f"{len(sig['positions'])} positions, {len(sig['indices'])} indices, {sum(len(v) for v in sig['mouvements'].values())} mouvements, {len(fresh)} nouvelles actus, {len(urgent)} signaux forts, {len(sig['erreurs'])} erreurs")


if __name__ == "__main__":
    main()
