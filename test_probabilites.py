"""Tests du moteur de probabilités : python -m unittest test_probabilites (doit être vert avant tout push)."""
import math
import random
import unittest

import probabilites as pb


def simuler(n=1600, nu=5, graine=7):
    """Série de cours avec volatilité qui change (GARCH(1,1)) et queues épaisses, en barres quotidiennes."""
    rnd = random.Random(graine)
    v, prix, barres = 1e-4, 100.0, []
    for i in range(n):
        g = sum(rnd.gauss(0, 1) ** 2 for _ in range(nu))
        z = rnd.gauss(0, 1) / math.sqrt(g / nu) * math.sqrt((nu - 2) / nu)
        r = math.sqrt(v) * z
        o = prix
        c = prix * math.exp(r)
        amp = abs(r) + math.sqrt(v) * 0.6 * abs(rnd.gauss(0, 1))
        barres.append({"date": f"j{i:05d}", "o": o, "h": max(o, c) * math.exp(amp / 2), "l": min(o, c) * math.exp(-amp / 2), "c": c})
        prix = c
        v = 2e-6 + 0.08 * r * r + 0.9 * v
    return barres


class Student(unittest.TestCase):
    def test_valeurs_connues(self):
        self.assertAlmostEqual(pb.student_cdf(2.0, 5), 0.94903, places=4)
        self.assertAlmostEqual(pb.student_cdf(-1.0, 10), 0.17045, places=4)
        self.assertAlmostEqual(pb.student_cdf(0.0, 3), 0.5, places=9)
        self.assertAlmostEqual(pb.student_cdf(1.96, 2000), 0.975, places=3)

    def test_quantile_inverse(self):
        for nu in (3, 5, 30):
            for p in (0.1, 0.5, 0.9, 0.99):
                self.assertAlmostEqual(pb.student_cdf(pb.student_quantile(p, nu), nu), p, places=6)

    def test_proba_coherente(self):
        self.assertAlmostEqual(pb.proba_sous(100, 100, 0.01, 5), 0.5, places=9)
        bas = pb.proba_sous(100, 95, 0.0025, 5)
        self.assertTrue(0.1 < bas < 0.25, bas)


class Variance(unittest.TestCase):
    def test_garman_klass_positive(self):
        self.assertGreater(pb.variance_jour(100, 103, 98, 101, 99), 0)

    def test_repli_cloture(self):
        v = pb.variance_jour(None, None, None, 101, 100)
        self.assertAlmostEqual(v, math.log(1.01) ** 2)

    def test_donnees_cassees(self):
        self.assertIsNone(pb.variance_jour(None, None, None, None, 100))


class Har(unittest.TestCase):
    def test_fourchettes_calibrees_hors_echantillon(self):
        serie = pb.series_rv(simuler())
        appr, test = serie[:1000], serie
        modeles = pb.apprendre({"X": appr})
        m = modeles["X"]
        self.assertEqual(m.source, "propre")
        self.assertTrue(3 <= m.nu <= 30)
        rvs = [v for _, v, _, _ in test]
        dedans = total = 0
        for t in range(1000, len(test) - 1):
            bas, haut = pb.fourchette(test[t][3], m.variance(rvs, 1, t), m.nu)
            dedans += bas <= test[t + 1][3] <= haut
            total += 1
        couverture = dedans / total
        self.assertTrue(0.72 <= couverture <= 0.88, couverture)

    def test_peu_d_historique_prend_le_modele_commun(self):
        longue = pb.series_rv(simuler())
        courte = pb.series_rv(simuler(n=8, graine=3))
        modeles = pb.apprendre({"LONG": longue, "NEUF": courte})
        self.assertEqual(modeles["NEUF"].source, "commun")
        a = pb.analyser("NEUF", courte, modeles["NEUF"], jour_pct=-4.0)
        self.assertIn("mouvement_du_jour_sigma", a)
        self.assertLess(a["fourchette80_5j"][0], a["fourchette80_1j"][0])

    def test_rien_sans_modele(self):
        self.assertIsNone(pb.analyser("X", [], None))


class Calibration(unittest.TestCase):
    def test_journal(self):
        serie = pb.series_rv(simuler(n=400))
        m = pb.apprendre({"X": serie[:300]})["X"]
        journal = []
        for t in range(250, 300):
            self.assertTrue(pb.enregistrer_prevision(journal, "X", serie[: t + 1], m))
        self.assertFalse(pb.enregistrer_prevision(journal, "X", serie[:300], m))
        pb.verifier(journal, {"X": serie})
        b = pb.bilan(journal)
        self.assertEqual(b["verifiees_1j"], 50)
        self.assertEqual(b["verifiees_5j"], 50)
        self.assertTrue(55 <= b["couverture_1j_pct"] <= 100)


if __name__ == "__main__":
    unittest.main()
