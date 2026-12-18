# -*- coding: utf-8 -*-
"""Synchronisation à plus de deux postes (révisions) et passage depuis la 5.1.x."""

import json
import os
import random
import unittest

import fuel_repository
import sync_exchange as ex
import vehicle_repository
from tests.test_sync_service import Poste, SyncTestCase


class MultiPosteCase(SyncTestCase):

    def add_postes(self, n):
        """Postes supplémentaires (A et B existent déjà)."""
        extra = [Poste(self.tmp, "poste-{}".format(i + 3), self.root) for i in range(n - 2)]
        self.postes = [self.a, self.b] + extra
        return self.postes

    def rounds(self, n=3, postes=None):
        for _ in range(n):
            for p in postes or self.postes:
                p.sync()

    def pleins(self, poste, vu):
        return sorted(r[0] for r in poste.q(
            "SELECT p.km FROM pleins p JOIN vehicules v ON v.id = p.vehicule_id WHERE v.uuid=?", (vu,)))

    def delete_plein(self, poste, vu, km):
        pid = poste.q("SELECT p.id FROM pleins p JOIN vehicules v ON v.id = p.vehicule_id "
                      "WHERE v.uuid=? AND p.km=?", (vu, km))[0][0]
        with poste.use():
            fuel_repository.delete_plein(pid)

    def assertAllEqual(self):
        ref = self.postes[0].hashes()
        for p in self.postes[1:]:
            self.assertEqual(p.hashes(), ref, "{} diffère de {}".format(p.name, self.postes[0].name))
        for p in self.postes:
            self.assertEqual(p.conflicts(), [], "conflit restant sur {}".format(p.name))


class TroisPostesTest(MultiPosteCase):

    def setUp(self):
        super().setUp()
        self.add_postes(3)
        self.c = self.postes[2]

    def test_poste_en_retard_ne_fait_pas_revenir_en_arriere(self):
        vu = self.new_vehicle(self.a)
        self.rounds()
        self.a.add_plein(vu, 121000)
        self.a.sync()
        self.b.sync()            # B reçoit ; le fichier de C est encore l'ancien
        self.b.sync()
        self.a.sync()
        self.assertEqual(len(self.pleins(self.b, vu)), 2)
        self.assertEqual(len(self.pleins(self.a, vu)), 2)
        self.rounds()
        self.assertAllEqual()
        self.assertEqual(len(self.pleins(self.c, vu)), 2)

    def test_modification_relayee_sans_faux_conflit(self):
        """A modifie, B reçoit puis modifie à son tour ; C passe de l'état initial à celui de B."""
        vu = self.new_vehicle(self.a)
        self.rounds()
        self.a.add_plein(vu, 121000)
        self.a.sync()
        self.b.sync()
        self.b.add_plein(vu, 122000)
        self.b.sync()
        self.c.sync()
        self.a.sync()
        self.rounds()
        self.assertAllEqual()
        self.assertEqual(self.pleins(self.c, vu), [120000, 121000, 122000])

    def test_retour_a_l_etat_precedent(self):
        """Ajout sur A, suppression sur C : tout le monde perd le plein, sans conflit."""
        vu = self.new_vehicle(self.a)
        self.rounds()
        self.a.add_plein(vu, 121000)
        self.rounds(1)
        self.delete_plein(self.c, vu, 121000)
        self.rounds()
        self.assertAllEqual()
        self.assertEqual(self.pleins(self.a, vu), [120000])

    def test_suppression_de_vehicule(self):
        vu = self.new_vehicle(self.a)
        self.rounds()
        with self.b.use():
            vehicle_repository.delete_vehicle(self.b.vid(vu))
        self.rounds()
        for p in self.postes:
            self.assertIsNone(p.vid(vu), p.name)
        self.assertAllEqual()

    def test_conflit_resolu_une_fois_pour_tous(self):
        vu = self.new_vehicle(self.a)
        self.rounds()
        self.a.add_plein(vu, 121000)
        self.c.add_plein(vu, 125000)
        self.a.sync()
        self.c.sync()
        self.assertTrue(self.c.conflicts())
        self.c.resolve("local")
        self.rounds(4)
        self.assertAllEqual()
        self.assertEqual(self.pleins(self.a, vu), [120000, 125000])

    def test_meme_contenu_lignees_differentes(self):
        """Deux postes font la même saisie : pas de conflit, une seule révision au final."""
        vu = self.new_vehicle(self.a)
        self.rounds()
        self.a.add_plein(vu, 121000)
        self.c.add_plein(vu, 121000)
        self.rounds()
        self.assertAllEqual()
        revs = {p.q("SELECT sync_rev FROM vehicules WHERE uuid=?", (vu,))[0][0] for p in self.postes}
        self.assertEqual(len(revs), 1)


class PassageDepuis515Test(MultiPosteCase):

    def setUp(self):
        super().setUp()
        self.postes = [self.a, self.b]

    def _as_515(self, poste):
        """Base telle qu'après la migration v4 d'une 5.1.5 (révisions pas encore attribuées)."""
        import sqlite3
        c = sqlite3.connect(poste.db)
        c.execute("UPDATE vehicules SET sync_rev=NULL, sync_rev_hash=NULL, sync_history=NULL")
        c.commit()
        c.close()

    def _strip_file(self, poste):
        """Fichier d'échange tel qu'écrit par la 5.1.5 (sans révisions)."""
        path = os.path.join(self.root, "garage", poste.name + ".json")
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
        for rec in payload["vehicles"] + payload["tombstones"]:
            rec.pop("rev", None)
            rec.pop("history", None)
        ex.atomic_write_bytes(path, json.dumps(payload).encode("utf-8"))

    def test_deux_postes_deja_synchronises(self):
        vu = self.shared()
        self._as_515(self.a)
        self._as_515(self.b)
        for p in (self.a, self.b, self.a, self.b):
            self.assertFalse(p.sync().changed)
        revs = {p.q("SELECT sync_rev FROM vehicules WHERE uuid=?", (vu,))[0][0] for p in self.postes}
        self.assertEqual(len(revs), 1)
        self.assertEqual(self.a.sync_backups(), [])

    def test_modification_faite_en_5_1_5(self):
        vu = self.shared()
        self._as_515(self.a)
        self.b.add_plein(vu, 121000)
        self.b.sync()
        self._strip_file(self.b)
        self.assertEqual(self.a.sync().updated, ["Biche"])
        self.rounds()
        self.assertAllEqual()

    def test_modification_locale_non_publiee_avant_mise_a_jour(self):
        vu = self.shared()
        self.a.add_plein(vu, 121000)        # saisi en 5.1.5, pas encore synchronisé
        self._as_515(self.a)
        self.a.sync()
        self.assertEqual(self.b.sync().updated, ["Biche"])
        self.rounds()
        self.assertAllEqual()


    def test_aller_retour_avec_un_poste_en_5_1_5(self):
        """A en 5.2 modifie, B (5.1.5) reçoit puis modifie à son tour : pas de conflit."""
        vu = self.shared()
        self.a.add_plein(vu, 121000)
        self.a.sync()
        self.b.sync()
        self._strip_file(self.b)
        self.b.add_plein(vu, 122000)
        self.b.sync()
        self._strip_file(self.b)
        r = self.a.sync()
        self.assertEqual(r.updated, ["Biche"])
        self.assertEqual(r.conflicts, [])
        self.assertEqual(self.pleins(self.a, vu), [120000, 121000, 122000])
        self.rounds()
        self.assertAllEqual()

    def test_suppressions_avec_un_poste_en_5_1_5(self):
        vu = self.shared()
        vt = self.shared("Titine")
        with self.b.use():                       # supprimé sur le poste en 5.1.5
            vehicle_repository.delete_vehicle(self.b.vid(vu))
        self.b.sync()
        self._strip_file(self.b)
        self.assertEqual(self.a.sync().deleted, ["Biche"])
        with self.a.use():                       # supprimé sur le poste en 5.2
            vehicle_repository.delete_vehicle(self.a.vid(vt))
        self.a.sync()
        self.b.sync()
        self._strip_file(self.b)
        self.a.sync()
        for p in self.postes:
            self.assertIsNone(p.vid(vu))
            self.assertIsNone(p.vid(vt))
            self.assertEqual(p.conflicts(), [])


class AleatoireTest(MultiPosteCase):
    """Saisies et synchros dans le désordre : tous les postes doivent converger."""

    def _run(self, seed, n_postes, shared_edits):
        self.setUp()
        rnd = random.Random(seed)
        postes = self.add_postes(n_postes)
        vus = [self.new_vehicle(p, "V{}".format(i)) for i, p in enumerate(postes)]
        self.rounds()
        km = 130000
        for _ in range(45):
            i = rnd.randrange(n_postes)
            me = postes[i]
            vu = vus[rnd.randrange(n_postes)] if shared_edits else vus[i]
            if me.vid(vu) is None:
                me.sync()
                continue
            r = rnd.random()
            if r < 0.3:
                km += 1
                me.add_plein(vu, km)
            elif r < 0.5:
                kms = [k for k in self.pleins(me, vu) if k >= 130000]
                if kms:
                    self.delete_plein(me, vu, rnd.choice(kms))
            elif r < 0.52 and not shared_edits:
                with me.use():
                    vehicle_repository.delete_vehicle(me.vid(vu))
            else:
                rnd.choice(postes).sync()
        # Fin : chacun résout ses conflits (choix aléatoire), puis tout converge.
        for _ in range(6):
            self.rounds(2)
            pending = [(p, c) for p in postes for c in p.conflicts()]
            if not pending:
                break
            p, _c = pending[0]
            p.resolve(rnd.choice(["local", "remote"]))
        self.rounds(3)
        tag = "graine {} / {} postes".format(seed, n_postes)
        ref = postes[0].hashes()
        for p in postes:
            self.assertEqual(p.hashes(), ref, tag + " : " + p.name)
            self.assertEqual(p.conflicts(), [], tag)
        if not shared_edits:
            # Un propriétaire par véhicule : chacun garde exactement sa version.
            for i, vu in enumerate(vus):
                self.assertEqual(ref.get(vu), postes[i].hashes().get(vu), tag)
            for p in postes:
                for _ in range(2):
                    self.assertFalse(p.sync().changed, tag)

    def test_un_proprietaire_par_vehicule(self):
        for n in (2, 3, 4):
            for seed in range(4):
                self._run(1000 * n + seed, n, shared_edits=False)

    def test_modifications_concurrentes(self):
        for n in (2, 3):
            for seed in range(3):
                self._run(5000 * n + seed, n, shared_edits=True)


if __name__ == "__main__":
    unittest.main()
