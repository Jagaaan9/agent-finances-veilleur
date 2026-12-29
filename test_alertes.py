"""Contrôles des règles d'alerte (alertes.py) et de ce qui part vraiment (veilleur.py). Lancer : python -m unittest test_alertes
Sous Windows, une fois avant : python -m pip install tzdata (l'heure de Paris n'est pas fournie avec Python)."""
import contextlib
import http.server
import io
import json
import os
import re
import shutil
import tempfile
import threading
import unittest
from datetime import datetime
from unittest import mock

import alertes as al

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))


def court(nom):
    return re.sub(r"\s*\(.*?\)", "", nom)


def action(prix, jour, **k):
    return {"nom": "Société X", "symbole": "X", "prix": prix, "devise": "USD", "jour_pct": jour, "seuil": 5, "position": True, "groupe": None, **k}


def indice(nom, prix, jour, groupe="Bourses A", seuil=2):
    return {"nom": nom, "symbole": nom, "prix": prix, "devise": "", "jour_pct": jour, "seuil": seuil, "position": False, "groupe": groupe}


class ReglesAlerte(unittest.TestCase):
    def test_marche_ferme_ne_sonne_pas(self):
        etat = {}
        al.signaux_cours([action(100, -8.5)], etat, "J1", True)                       # premier passage : on mémorise
        self.assertEqual(al.signaux_cours([action(100, -8.5)], etat, "J1", True), [])  # prix figé
        self.assertEqual(al.signaux_cours([action(100, -8.5)], etat, "J2", True), [])  # le lendemain, toujours figé

    def test_mouvement_en_direct_sonne_une_seule_fois_par_palier(self):
        etat = {}
        al.signaux_cours([action(100, -1)], etat, "J1", True)
        self.assertEqual(len(al.signaux_cours([action(94, -6)], etat, "J1", True)), 1)
        self.assertEqual(al.signaux_cours([action(93.9, -6.1)], etat, "J1", True), [])
        self.assertEqual(al.signaux_cours([action(96, -4)], etat, "J1", True), [])
        self.assertEqual(al.signaux_cours([action(94, -6)], etat, "J1", True), [])     # retour au même palier
        suite = al.signaux_cours([action(89, -11)], etat, "J1", True)
        self.assertEqual(len(suite), 1)
        self.assertIn("s'amplifie", suite[0])
        self.assertEqual(al.signaux_cours([action(84, -16)], etat, "J1", True), [])    # pas encore le double de -10 %
        self.assertEqual(len(al.signaux_cours([action(79, -21)], etat, "J1", True)), 1)

    def test_vieux_prix_corrige_hors_des_heures_de_cotation(self):
        etat = {}
        al.signaux_cours([{**indice("I1", 100, 3), "cote": False}], etat, "J1", True)
        self.assertEqual(al.signaux_cours([{**indice("I1", 95, -5), "cote": False}], etat, "J1", True), [])

    def test_hausse_et_baisse_sont_separees_et_le_lendemain_repart_de_zero(self):
        etat = {}
        al.signaux_cours([action(100, 0)], etat, "J1", True)
        self.assertEqual(len(al.signaux_cours([action(94, -6)], etat, "J1", True)), 1)
        self.assertEqual(len(al.signaux_cours([action(106, 6)], etat, "J1", True)), 1)
        self.assertEqual(len(al.signaux_cours([action(99, -6)], etat, "J2", True)), 1)

    def test_la_nuit_rien_ne_sonne_et_rien_n_est_oublie(self):
        self.assertFalse(al.heure_permise(6, [7, 23]))
        self.assertTrue(al.heure_permise(7, [7, 23]))
        self.assertTrue(al.heure_permise(22, [7, 23]))
        self.assertFalse(al.heure_permise(23, [7, 23]))
        etat = {}
        al.signaux_cours([indice("I1", 100, -1)], etat, "J1", False)
        self.assertEqual(al.signaux_cours([indice("I1", 95, -5)], etat, "J1", False), [])
        self.assertEqual(len(al.signaux_cours([indice("I1", 94.9, -5.1)], etat, "J1", True)), 1)   # encore ouvert au matin

    def test_une_secousse_une_alerte(self):
        etat = {}
        al.signaux_cours([indice("I1", 100, 0), indice("I2", 100, 0)], etat, "J1", True)
        un = al.signaux_cours([indice("I1", 97.9, -2.1), indice("I2", 97.8, -2.2)], etat, "J1", True)
        self.assertEqual(len(un), 1)
        self.assertIn("I1", un[0]); self.assertIn("I2", un[0])
        self.assertEqual(al.signaux_cours([indice("I1", 97.5, -2.5), indice("I2", 97.0, -3.0)], etat, "J1", True), [])
        self.assertEqual(len(al.signaux_cours([indice("I1", 95.9, -4.1), indice("I2", 97.0, -3.0)], etat, "J1", True)), 1)

    def test_un_indice_sans_groupe_ne_sonne_pas(self):
        etat = {}
        al.signaux_cours([indice("Or", 100, 0, groupe=None)], etat, "J1", True)
        self.assertEqual(al.signaux_cours([indice("Or", 90, -10, groupe=None)], etat, "J1", True), [])

    def test_rarete_en_sigmas(self):
        self.assertEqual(al.palier(-1.6, 2, sigmas=-3.2, seuil_sigma=3), 1)
        self.assertEqual(al.palier(-1.6, 2, sigmas=-2.9, seuil_sigma=3), 0)
        self.assertEqual(al.palier(None, 2), 0)
        etat = {}
        al.signaux_cours([action(100, 0)], etat, "J1", True)
        self.assertIn("1 fois sur 40", al.signaux_cours([action(94, -6, rare=40)], etat, "J1", True)[0])

    def test_cle(self):
        cle = al.cle_alerte("J1", "alerte", ["x", "y"])
        self.assertRegex(cle, r"^[0-9a-f]{32}$")
        self.assertEqual(cle, al.cle_alerte("J1", "alerte", ["y", "x"]))
        for autre in (("J2", "alerte", ["x", "y"]), ("J1", "panne", ["x", "y"]), ("J1", "alerte", ["x"])):
            self.assertNotEqual(cle, al.cle_alerte(*autre))
        self.assertEqual(al.identite({"J1:X:baisse": 1}, {"J1:X:baisse": 1}), [])                                # rien de neuf à ce passage
        self.assertEqual(al.identite({}, {"J1:X:baisse": 2}), al.identite({}, {"J1:X:baisse": 3}))
        self.assertTrue(all(n.bit_length() != m.bit_length() for n in range(1, 40) for m in range(2 * n, 120)))   # un mouvement doublé a toujours sa clé

    def test_titres(self):
        mots = CONFIG["mots_graves"]
        for t in ("Cotation suspendue pour Société X", "La cotation de Société X est suspendue : suspension de cotation demandée", "Trading halt on Société X shares", "Nasdaq to delist Société X"):
            self.assertTrue(al.titre_grave(t, "Société X", mots), t)
        for t in ("Société X bondit de 11 %", "Société X stock drops 4% overnight", "Cotation suspendue pour une autre entreprise", "Société X suspend un chantier",
                  "Société X IPO puts spotlight on stake a bankrupt fund sold", "Weekly: Société X IPO, and a rise in fraud cases"):
            self.assertFalse(al.titre_grave(t, "Société X", mots), t)

    def test_config(self):
        self.assertEqual(CONFIG["heures_alerte"], [7, 23])
        self.assertTrue(all(i.get("reveil_pct") for i in CONFIG["positions"] + CONFIG["indices"]))
        re.compile(CONFIG["mots_graves"])
        groupes = {i.get("groupe") for i in CONFIG["indices"]}
        self.assertTrue({"Bourses occidentales", "Bourses d'Asie"} <= groupes)


class Passage(unittest.TestCase):
    """Base : fait tourner veilleur.main() de bout en bout, sans réseau et sans rien envoyer."""

    def setUp(self):
        import veilleur as v
        self.v, self.dossier, self.envois, self.journal = v, tempfile.mkdtemp(), [], []
        self.vraies = {k: getattr(v, k) for k in ("notify", "github_alert", "wake_agent")}
        self.cours = {it["symbole"]: (100.0, 0.0) for it in CONFIG["positions"] + CONFIG["indices"]}
        self.titres = []
        faux = {
            "HERE": self.dossier, "STATE_PATH": os.path.join(self.dossier, "state.json"), "SIGNALS_PATH": os.path.join(self.dossier, "signaux.json"),
            "CALIB_PATH": os.path.join(self.dossier, "calibration.json"), "calculer_probas": lambda etat, sig: {}, "tv_screen": lambda *a: [],
            "quote": lambda s: {"prix": self.cours[s][0], "devise": "USD", "jour_pct": self.cours[s][1], "mois_pct": 1.0},
            "headlines": lambda requete, langue: [{"titre": t, "lien": "https://exemple.fr/" + str(i), "date": "", "id": t} for i, t in enumerate(self.titres)],
            "notify": lambda genre, cle: self.envois.append(("téléphone", genre, cle)) or True,
            "github_alert": lambda titre, corps: self.envois.append(("github", titre, corps)), "wake_agent": lambda texte: self.envois.append(("agent", "", texte)) or True}
        self.patchs = [mock.patch.object(v, k, f) for k, f in faux.items()]
        for p in self.patchs:
            p.start()

    def tearDown(self):
        for p in reversed(self.patchs):   # dans l'ordre inverse, sinon un test laisse ses fausses fonctions au suivant
            p.stop()
        shutil.rmtree(self.dossier, ignore_errors=True)

    def fichier(self, nom):
        with open(os.path.join(self.dossier, nom), encoding="utf-8") as f:
            return f.read()

    def passage(self, quand):
        maintenant = datetime.fromisoformat(quand)
        ecran = io.StringIO()
        with mock.patch.object(self.v, "NOW", maintenant), mock.patch.object(self.v, "TODAY", maintenant.strftime("%Y-%m-%d")), contextlib.redirect_stdout(ecran), contextlib.redirect_stderr(ecran):
            self.envois.clear()
            self.v.main()
        self.journal.append(ecran.getvalue())
        return list(self.envois)


class PassageComplet(Passage):
    def test_une_vraie_chute_sonne_et_le_dimanche_se_tait(self):
        pos = CONFIG["positions"][0]["symbole"]
        self.assertEqual(self.passage("2026-12-18T15:00:00+00:00"), [])          # vendredi 16 h à Paris, premier passage
        self.cours[pos] = (91.0, -9.0)
        envois = self.passage("2026-12-18T15:10:00+00:00")
        self.assertEqual([e[0] for e in envois], ["agent", "téléphone"])
        self.assertEqual(envois[1][1], "alerte")
        self.assertIn("\u22129,00 %", envois[0][2])
        self.assertEqual(self.passage("2026-12-18T15:20:00+00:00"), [])          # même palier
        self.assertEqual(self.passage("2026-12-19T00:00:00+00:00"), [])          # samedi 1 h du matin
        self.assertEqual(self.passage("2026-12-20T12:00:00+00:00"), [])          # dimanche

    def test_un_titre_fort_ne_sonne_pas_mais_arrive_en_tete_du_resume(self):
        self.passage("2026-12-17T10:00:00+00:00")
        nom = court(CONFIG["positions"][0]["nom"])
        self.titres = [f"{nom} chute après une enquête - Journal", "Une autre entreprise chute - Journal"]
        self.assertEqual(self.passage("2026-12-17T10:10:00+00:00"), [])
        resume = self.fichier("resume.md")
        debut = resume[:resume.index("ACTUALITÉS")]
        self.assertIn("À LIRE EN PREMIER", debut)
        self.assertIn(f"{nom} chute après une enquête", debut)
        self.assertNotIn("Une autre entreprise", debut)

    def test_cotation_suspendue_la_nuit_attend_le_matin(self):
        self.passage("2026-12-17T10:00:00+00:00")
        nom = court(CONFIG["positions"][0]["nom"])
        self.titres = [f"Trading halt on {nom} shares - Journal"]
        self.assertEqual(self.passage("2026-12-18T02:00:00+00:00"), [])          # 3 h du matin
        self.assertEqual(len([e for e in self.passage("2026-12-18T06:00:00+00:00") if e[0] == "téléphone"]), 1)       # 7 h
        self.assertEqual(self.passage("2026-12-18T06:10:00+00:00"), [])

    def test_quatre_alertes_par_jour_au_plus(self):
        self.passage("2026-12-18T14:30:00+00:00")
        n = 0
        for i, (prix, pct) in enumerate([(94, -6), (89, -11), (79, -21), (106, 6), (111, 11), (121, 21)]):
            self.cours[CONFIG["positions"][0]["symbole"]] = (float(prix), float(pct))
            n += any(e[0] == "téléphone" for e in self.passage(f"2026-12-18T{15 + i}:00:00+00:00"))
        self.assertEqual(n, 4)

    def test_le_fichier_de_calibration_existe_toujours(self):
        self.passage("2026-12-18T15:00:00+00:00")
        self.assertTrue(os.path.exists(os.path.join(self.dossier, "calibration.json")))


JETON = "jeton-secret-de-l-espace"


class Guichet(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        corps = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8")
        self.server.recu.append((self.command, self.path, dict(self.headers), corps))
        if self.server.muet:
            self.server.fini.wait(5)
        code, texte, entetes = self.server.reponse
        self.send_response(code)
        for k, x in entetes.items():
            self.send_header(k, x)
        self.end_headers()
        self.wfile.write(texte.encode("utf-8"))

    do_GET = do_POST   # une redirection suivie arriverait en GET

    def log_message(self, *_):
        pass


class EspacePrive(http.server.ThreadingHTTPServer):
    """Faux espace privé, sur ce PC seulement : garde ce qu'il reçoit et répond ce que le test demande."""
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Guichet)
        self.recu, self.muet, self.fini = [], False, threading.Event()
        self.reponse = (200, '{"ok":true,"envoye":true}', {})
        self.adresse = f"http://127.0.0.1:{self.server_port}/adresse-secrete"
        threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True).start()

    def handle_error(self, *_):   # le veilleur a raccroché avant la réponse
        pass

    def fermer(self):
        self.fini.set()
        self.shutdown()
        self.server_close()


class VraisEnvois(Passage):
    """Base : les vraies fonctions d'envoi tournent. L'espace privé est un faux serveur, le reste du réseau est intercepté : on lit ce qui partirait vraiment."""

    def setUp(self):
        super().setUp()
        self.requetes, self.agent_joignable, self.espace = [], True, EspacePrive()
        self.addCleanup(self.espace.fermer)
        plus = [mock.patch.object(self.v, k, f) for k, f in self.vraies.items()]
        plus += [mock.patch.object(self.v, k, x) for k, x in (("ALERTE_URL", self.espace.adresse), ("ALERTE_JETON", JETON), ("ALERTE_DELAI", 3),
                                                              ("ROUTINE_URL", "https://agent.exemple/reveil"), ("ROUTINE_TOKEN", "jeton"))]
        plus += [mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "proprietaire/depot", "GITHUB_TOKEN": "jeton"}), mock.patch("urllib.request.urlopen", self.reseau)]
        for p in plus:
            p.start()
        self.patchs += plus

    def reseau(self, req, timeout=None):
        if "agent.exemple" in req.full_url and not self.agent_joignable:
            raise OSError("refusé")
        self.requetes.append((req.full_url, req.data.decode("utf-8")))
        return io.BytesIO(b"{}")

    def alerte(self, jour, titre="{} chute - Journal"):
        """Deux passages : au second, une position et une bourse chutent et un titre tombe. Rend (texte public, texte privé, ticket GitHub)."""
        self.cours, self.titres = {s: (100.0, 0.0) for s in self.cours}, []
        self.passage(f"{jour}T15:00:00+00:00")
        self.requetes.clear()
        self.espace.recu.clear()
        self.pos, self.ind = CONFIG["positions"][0], next(i for i in CONFIG["indices"] if i["symbole"] == "SP:SPX")
        self.cours[self.pos["symbole"]], self.cours[self.ind["symbole"]] = (91.25, -9.0), (97.5, -6.5)
        self.titres = [titre.format(court(self.pos["nom"]))]
        self.passage(f"{jour}T15:10:00+00:00")
        ticket = next((json.loads(d) for u, d in self.requetes if "api.github.com" in u), {})
        prive = next((json.loads(d)["text"] for u, d in self.requetes if "agent.exemple" in u), "")
        return "\n".join(ticket[k] for k in ("title", "body") if ticket), prive, ticket

    def noms(self, texte):
        """Noms, symboles, groupes, sujets et titres de journaux trouvés dans un texte. Seul le lien de la page est permis."""
        texte, mots = texte.replace(CONFIG["page_url"], ""), set(self.titres)
        for it in CONFIG["positions"] + CONFIG["indices"]:
            mots |= {it["nom"], court(it["nom"]), it["symbole"], it["symbole"].split(":")[-1], it.get("yahoo"), it.get("groupe")}
        mots |= {court(a["sujet"]) for a in CONFIG["actualites"]}
        return sorted(m for m in mots if m and re.search(r"(?<!\w)" + re.escape(m) + r"(?!\w)", texte, re.I))

    def fuites(self, texte):
        return self.noms(texte) + re.findall(r"\d+|[%€$]", texte.replace(CONFIG["page_url"], ""))

    def sans_secret(self):
        """Ni le jeton ni l'adresse de l'espace dans ce que le veilleur laisse : journal et fichiers (publics), message GitHub, message à l'agent."""
        tout = "\n".join(self.journal + [self.fichier(f) for f in os.listdir(self.dossier)] + [d for _, d in self.requetes])
        for secret in ("jeton-secret", "adresse-secrete", "127.0.0.1"):
            self.assertNotIn(secret, tout)


class MessagePublic(VraisEnvois):
    """L'espace privé ne répond pas : le message public le remplace. Le dépôt est public, donc ce message aussi."""

    def setUp(self):
        super().setUp()
        self.espace.reponse = (500, "", {})

    def test_le_message_public_ne_dit_rien_et_l_agent_sait_tout(self):
        for jour, titre in (("2026-12-17", "{} chute après une enquête - Journal"), ("2026-12-18", "Trading halt on {} shares - Journal")):
            public, prive, ticket = self.alerte(jour, titre)
            self.assertIn("regarde quelque chose", public)
            self.assertEqual(self.fuites(public), [], public)
            self.assertIn(CONFIG["page_url"], ticket["body"])
            self.assertEqual(ticket["assignees"], ["proprietaire"])                 # sans ça, GitHub ne prévient personne
            for m in (court(self.pos["nom"]), self.pos["symbole"], "\u22129,00 %", "91.25", "+1,00 % sur un mois", "USD",
                      court(self.ind["nom"]), self.ind["symbole"], "\u22126,50 %", "97.5", self.titres[0]):
                self.assertIn(m, prive)
        self.assertEqual(self.noms("\n".join(self.journal)), [])                    # le journal de GitHub Actions est public aussi

    def test_agent_injoignable_le_message_public_le_dit_sans_rien_reveler(self):
        self.agent_joignable = False
        public, prive, _ = self.alerte("2026-12-18")
        self.assertEqual(prive, "")
        self.assertIn("ne répond pas", public)
        self.assertEqual(self.fuites(public), [], public)

    def test_le_controle_attrape_bien_une_fuite(self):
        pos = CONFIG["positions"][0]
        self.titres = ["Un gros titre du jour"]
        for t in (f"Alerte marchés : {pos['nom']} bouge", pos["symbole"], pos["symbole"].split(":")[-1].lower(), "ça baisse de \u22129,00 %", "cours 91.25",
                  "Bourses d'Asie en baisse", "Lire : un gros titre du jour"):
            self.assertTrue(self.fuites(t), t)


class Telephone(VraisEnvois):
    """L'appel à l'espace privé, qui fait sonner le téléphone."""

    def recus(self):
        return [json.loads(corps) for *_, corps in self.espace.recu]

    def test_pris_en_charge_aucun_message_public_et_rien_de_lisible_ne_part(self):
        for jour, envoye in (("2026-12-17", "true"), ("2026-12-18", "false")):         # « false » : déjà dit ou heures calmes, l'espace s'en occupe
            self.espace.reponse = (200, f'{{"ok":true,"envoye":{envoye}}}', {})
            public, prive, ticket = self.alerte(jour)
            self.assertEqual((public, ticket), ("", {}))
            self.assertIn(self.pos["symbole"], prive)
            self.assertEqual(len(self.espace.recu), 1)
            methode, chemin, entetes, corps = self.espace.recu[0]
            self.assertEqual((methode, chemin, entetes["Authorization"], entetes["Content-Type"]), ("POST", "/adresse-secrete", f"Bearer {JETON}", "application/json"))
            self.assertRegex(corps, r'^\{"genre": "alerte", "cle": "[0-9a-f]{32}"\}$')
            self.assertEqual(self.noms(str(entetes) + corps), [])
            self.assertEqual(json.loads(self.fichier("signaux.json"))["erreurs"], [])
            self.sans_secret()

    def test_chaque_echec_donne_le_message_neutre_sans_montrer_le_jeton(self):
        ferme = EspacePrive()
        ferme.fermer()
        cas = [({}, (401, f"refusé : {JETON}", {}), "HTTP 401"), ({}, (500, "", {}), "HTTP 500"), ({}, (202, '{"ok":true}', {}), "refusé"), ({}, (200, '{"ok":false}', {}), "refusé"),
               ({}, (200, '{"ok":"true"}', {}), "refusé"), ({}, (200, "[]", {}), "refusé"), ({}, (200, f"<html>{JETON}", {}), "JSONDecodeError"), ({}, (200, "", {}), "JSONDecodeError"),
               ({"ALERTE_URL": ""}, None, "pas configuré"), ({"ALERTE_JETON": ""}, None, "pas configuré"), ({"ALERTE_URL": ferme.adresse}, None, "Refused"),
               ({"ALERTE_URL": "http://adresse-secrete.exemple/"}, None, "ValueError"), ({"ALERTE_URL": "adresse-secrete mal collée"}, None, "ValueError"),
               ({"ALERTE_JETON": "jeton-secret\nmal collé"}, None, "ValueError")]
        for i, (reglages, reponse, erreur) in enumerate(cas):
            with self.subTest(erreur=erreur, i=i), contextlib.ExitStack() as pile:
                for k, x in reglages.items():
                    pile.enter_context(mock.patch.object(self.v, k, x))
                self.espace.reponse = reponse or (200, '{"ok":true}', {})
                public, _, _ = self.alerte(f"2026-12-{i + 1:02d}")
                self.assertIn("regarde quelque chose", public)
                self.assertEqual(self.fuites(public), [])
                erreurs = json.loads(self.fichier("signaux.json"))["erreurs"]
                self.assertEqual(len(erreurs), 1)
                self.assertRegex(erreurs[0], f"^espace privé: .*{erreur}")
                self.assertEqual(len(self.espace.recu), 0 if reglages else 1)          # un seul essai, et rien si le réglage est mauvais
                self.sans_secret()

    def test_espace_muet_le_veilleur_n_attend_pas(self):
        self.espace.muet = True
        with mock.patch.object(self.v, "ALERTE_DELAI", 0.3):
            debut = datetime.now()
            public, _, _ = self.alerte("2026-12-17")
        self.assertLess((datetime.now() - debut).total_seconds(), 3)
        self.assertIn("regarde quelque chose", public)
        self.assertEqual(json.loads(self.fichier("signaux.json"))["erreurs"], ["espace privé: TimeoutError"])
        self.sans_secret()

    def test_aucune_redirection_n_est_suivie(self):
        ailleurs = EspacePrive()
        self.addCleanup(ailleurs.fermer)
        for i, code in enumerate((301, 302, 303, 307, 308)):
            self.espace.reponse = (code, "", {"Location": ailleurs.adresse})
            public, _, _ = self.alerte(f"2026-12-{i + 1:02d}")
            self.assertEqual(len(self.espace.recu), 1)
            self.assertEqual(ailleurs.recu, [], code)
            self.assertIn("regarde quelque chose", public)
            self.assertEqual(json.loads(self.fichier("signaux.json"))["erreurs"], [f"espace privé: HTTP {code}"])
        self.sans_secret()

    def test_une_meme_alerte_garde_sa_cle(self):
        def cle(quand, prix, pct):
            self.cours[CONFIG["positions"][0]["symbole"]] = (prix, pct)
            self.espace.recu.clear()
            self.passage(quand)
            return [r["cle"] for r in self.recus()]
        self.assertEqual(cle("2026-12-17T15:00:00+00:00", 100.0, 0.0), [])
        memoire = {f: self.fichier(f) for f in os.listdir(self.dossier)}
        une = cle("2026-12-17T15:10:00+00:00", 94.0, -6.0)
        self.assertEqual(len(une), 1)
        for f, texte in memoire.items():                                              # la mémoire de ce passage n'a pas pu être enregistrée
            with open(os.path.join(self.dossier, f), "w", encoding="utf-8") as g:
                g.write(texte)
        self.assertEqual(cle("2026-12-17T15:20:00+00:00", 93.6, -6.4), une)             # même alerte, le prix a un peu bougé
        autres = cle("2026-12-17T15:30:00+00:00", 88.0, -12.0) + cle("2026-12-17T15:40:00+00:00", 106.0, 6.0) + cle("2026-12-18T15:00:00+00:00", 94.0, -6.0)
        self.assertEqual(len(set(une + autres)), 4)                                    # deux fois plus fort, dans l'autre sens, le lendemain

    def test_un_reveil_rate_est_une_panne(self):
        self.agent_joignable = False
        public, prive, _ = self.alerte("2026-12-16")
        self.assertEqual((public, prive), ("", ""))
        self.assertEqual([r["genre"] for r in self.recus()], ["panne"])

    def test_le_workflow_donne_au_veilleur_tous_ses_reglages(self):
        def lire(*chemin):
            with open(os.path.join(HERE, *chemin), encoding="utf-8") as f:
                return f.read()
        workflow = lire(".github", "workflows", "veilleur.yml")
        for nom in set(re.findall(r'environ\.get\("(\w+)"', lire("veilleur.py"))) - {"GITHUB_REPOSITORY"}:   # celui-là vient de GitHub
            self.assertRegex(workflow, rf"(?m)^          {nom}: \S")
        for secret in ("ALERTE_URL", "ALERTE_JETON"):
            self.assertIn(f"{secret}: ${{{{ secrets.{secret} }}}}", workflow)


if __name__ == "__main__":
    unittest.main()
