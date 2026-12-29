"""Règles d'alerte du veilleur, sans réseau : on peut les tester et les rejouer sur le passé.

Quatre règles, écrites le 28/12/2026 après relecture de 41 jours d'alertes :
1. MARCHÉ OUVERT : une alerte de cours ne part que si le prix vient de bouger, pendant les heures de cotation du marché (`heures`).
   Plus de « -8 % aujourd'hui » un dimanche.
2. LA NUIT RIEN NE SONNE (`heures_alerte`, heure de Paris) : aucun ordre n'est possible, l'agent lit tout au passage du matin.
3. UNE SECOUSSE = UNE ALERTE : les indices d'un même `groupe` qui bougent dans le même sens ne font qu'une alerte par jour,
   puis une autre seulement si le mouvement a doublé depuis (1, 2, 4 fois le seuil). Chaque position est suivie à part.
   Un indice sans `groupe` ne sonne pas : l'agent le lit dans signaux.json à son passage suivant.
4. UN TITRE DE JOURNAL NE SONNE PLUS : une vraie mauvaise nouvelle fait bouger le prix, et le prix sonne. Seule exception, le cas
   où le prix ne peut plus parler : la cotation de l'entreprise est suspendue (`mots_graves`).

Rien n'est jeté : tout reste dans signaux.json et resume.md.

Le dépôt est PUBLIC : `message_public` ne dit rien, `texte_reveil` dit tout, et lui ne part qu'à l'agent.
"""
import hashlib
import re


def heure_permise(heure_paris, plage):
    """Vrai entre l'heure de début (comprise) et l'heure de fin (non comprise)."""
    debut, fin = plage
    return debut <= heure_paris < fin


def palier(jour_pct, seuil_pct, sigmas=None, seuil_sigma=None):
    """Combien de fois le seuil est franchi, en % ou en sigmas (le plus grand des deux). 0 = rien à signaler."""
    if jour_pct is None:
        return 0
    n = int(abs(jour_pct) // seuil_pct)
    if sigmas is not None and seuil_sigma:
        n = max(n, int(abs(sigmas) // seuil_sigma))
    return n


def fr(x, decimales=2):
    return f"{x:+.{decimales}f}".replace(".", ",").replace("-", "\u2212")


def detail(c):
    """Tout ce que l'agent doit savoir d'un cours : nom, symbole, jour, mois, prix, rareté."""
    mois = f", {fr(c['mois_pct'])} % sur un mois" if c.get("mois_pct") is not None else ""
    rare = f", un jour comme ça arrive environ 1 fois sur {c['rare']}" if c.get("rare") else ""
    return f"{c['nom']} ({c['symbole']}) {fr(c['jour_pct'])} % aujourd'hui{mois}, cours {c['prix']} {c['devise']}".rstrip() + rare


def identite(avant, apres):
    """Ce qui distingue une alerte d'une autre, d'après les paliers d'avant et d'après ce passage : le jour, qui, le sens, et combien de fois
    le seuil (1, puis 2 ou 3, puis 4 à 7). Pas le prix, qui change sans arrêt : si la mémoire d'un passage se perd, l'alerte reste la même."""
    return [f"{qui}:{n.bit_length()}" for qui, n in apres.items() if avant.get(qui) != n]


def cle_alerte(jour, genre, contenu):
    """32 caractères calculés à partir du jour et du contenu : l'espace privé ne sonne qu'une fois pour une même clé."""
    return hashlib.sha256("\n".join([jour, genre, *sorted(contenu)]).encode("utf-8")).hexdigest()[:32]


def message_public(agent_reveille):
    """(titre, texte) du message GitHub, visible par tout le monde, qui ne part que si l'espace privé n'a pas pris l'alerte. Il ne reçoit
    aucune donnée, donc il ne peut rien révéler : ni nom, ni symbole, ni chiffre, ni titre de journal, ni prénom. Contrôle : test_alertes."""
    if agent_reveille:
        return ("Ton agent finances regarde quelque chose",
                "Rien à faire tout de suite, il te répond sur sa page. Sans réponse dans l'heure, il est peut-être en panne : ouvre-la.")
    return ("Ton agent finances ne répond pas",
            "Quelque chose bouge et le veilleur n'a pas réussi à le réveiller. Ouvre sa page pour voir depuis quand il se tait.")


def texte_reveil(signaux, titres):
    """Message privé qui réveille l'agent : le seul endroit où part le détail. `titres` : actualités fortes sur ses positions."""
    lignes = ["RÉVEIL PAR LE VEILLEUR : quelque chose de gros bouge. Ce n'est pas une règle de vente ni d'achat, c'est un signal à analyser."]
    lignes += ["- " + s for s in signaux]
    if titres:
        lignes += ["Titres forts sur ses positions depuis 48 h :"] + [f"- {a['titre']} ({a['lien']})" for a in titres]
    lignes.append("Lis aussi signaux.json (il peut avoir 10 minutes de retard), analyse en profondeur, mets la page à jour et dis clairement s'il faut agir ou non, "
                  "et pourquoi. Ton utilisateur n'a reçu qu'un message sans aucun détail : commence ta réponse par ce qui a bougé et de combien, "
                  "même si c'est une fausse alerte.")
    return "\n".join(lignes)


def signaux_cours(cotations, etat, jour, permis):
    """Rend les phrases d'alerte de ce passage et met `etat` à jour (prix vus, paliers déjà signalés aujourd'hui).

    cotations : liste de {nom, prix, devise, jour_pct, mois_pct, seuil, position (bool), groupe (texte ou None), symbole, sigma, seuil_sigma, rare,
    cote (faux en dehors des heures de cotation : certaines sources corrigent un vieux prix des heures après la clôture)}
    permis : False la nuit. Un palier franchi la nuit n'est pas marqué comme signalé.
    """
    vus = etat.setdefault("prix_vus", {})
    paliers = {k: v for k, v in etat.get("paliers", {}).items() if k.startswith(jour)}
    seaux = {}
    for c in cotations:
        avant, vus[c["symbole"]] = vus.get(c["symbole"]), c["prix"]
        ouvert = avant is not None and c["prix"] != avant and c.get("cote", True)
        n = palier(c["jour_pct"], c["seuil"], c.get("sigma"), c.get("seuil_sigma"))
        qui = c["nom"] if c.get("position") else c.get("groupe")
        if not (permis and ouvert and n and qui):
            continue
        sens = "baisse" if c["jour_pct"] < 0 else "hausse"
        seaux.setdefault((bool(c.get("position")), qui, sens), []).append((n, c))
    phrases = []
    for (position, qui, sens), membres in sorted(seaux.items(), key=lambda kv: not kv[0][0]):   # les positions d'abord
        n = max(m[0] for m in membres)
        cle = f"{jour}:{qui}:{sens}"
        if n < 2 * paliers.get(cle, 0.5):
            continue
        aggrave = cle in paliers
        paliers[cle] = n
        details = " ; ".join(detail(c) for _, c in sorted(membres, key=lambda m: -abs(m[1]["jour_pct"])))
        phrases.append(("" if position else f"{qui} en {sens} : ") + details + "." + (" Le mouvement s'amplifie." if aggrave else ""))
    etat["paliers"] = paliers
    return phrases


def titre_grave(titre, entreprise, mots_graves):
    """Vrai si le titre nomme l'entreprise ET annonce que sa cotation est suspendue ou arrêtée."""
    return bool(mots_graves) and entreprise.lower() in titre.lower() and re.search(mots_graves, titre, re.I) is not None
