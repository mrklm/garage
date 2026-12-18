# -*- coding: utf-8 -*-
"""Chaque écriture doit faire changer la version du véhicule concerné, et lui seul."""

import inspect
import time

import database
import fuel_repository
import maintenance_repository
import maintenance_type_repository
import preconisation_repository
import vehicle_repository
from tests.support import TempDbTestCase

REPOSITORIES = (vehicle_repository, fuel_repository, maintenance_repository,
                preconisation_repository, maintenance_type_repository)
WRITE_PREFIXES = ("insert_", "update_", "delete_", "create_", "set_")

# Les 16 fonctions d'écriture couvertes par ce fichier (un test chacune).
TESTED_WRITE_FUNCTIONS = {
    "vehicle_repository.insert_vehicle",
    "vehicle_repository.update_vehicle",
    "vehicle_repository.delete_vehicle",
    "fuel_repository.insert_plein",
    "fuel_repository.update_plein",
    "fuel_repository.delete_plein",
    "maintenance_repository.insert_entretien",
    "maintenance_repository.update_entretien",
    "maintenance_repository.delete_entretien",
    "preconisation_repository.insert_preconisation",
    "preconisation_repository.update_preconisation",
    "preconisation_repository.delete_preconisation",
    "maintenance_type_repository.create_type_for_vehicle",
    "maintenance_type_repository.update_type",
    "maintenance_type_repository.delete_type_from_vehicle",
    "maintenance_type_repository.set_vehicle_type_enabled",
}


class WriteFunctionInventoryTest(TempDbTestCase):

    def test_toutes_les_fonctions_d_ecriture_sont_testees(self):
        found = set()
        for mod in REPOSITORIES:
            for name, obj in inspect.getmembers(mod, inspect.isfunction):
                if obj.__module__ == mod.__name__ and name.startswith(WRITE_PREFIXES):
                    found.add("{}.{}".format(mod.__name__, name))
        self.assertEqual(found, TESTED_WRITE_FUNCTIONS,
                         "Nouvelle fonction d'écriture : ajoutez son test de version.")
        self.assertEqual(len(found), 16)


class TriggerTestCase(TempDbTestCase):

    def setUp(self):
        super().setUp()
        database._ensure_schema()
        self.va = vehicle_repository.insert_vehicle("A", "Renault", "Clio", "", "Essence", "2015", "AA-111-AA")
        self.vb = vehicle_repository.insert_vehicle("B", "Peugeot", "208", "", "Diesel", "2018", "BB-222-BB")
        self.tg = self.execute("INSERT INTO entretien_types(nom, owner_vehicle_id, period_km) "
                               "VALUES ('Vidange', NULL, 15000)")
        self.execute("INSERT INTO vehicule_entretien_types(vehicule_id, type_id) VALUES (?, ?)", (self.va, self.tg))
        self.execute("INSERT INTO vehicule_entretien_types(vehicule_id, type_id) VALUES (?, ?)", (self.vb, self.tg))
        time.sleep(0.002)  # updated_at est à la milliseconde

    def snapshot(self):
        return {r["id"]: (r["sync_version"], r["updated_at"])
                for r in self.query("SELECT id, sync_version, updated_at FROM vehicules")}

    def assertBumped(self, before, changed, untouched=()):
        after = self.snapshot()
        for vid in changed:
            self.assertGreater(after[vid][0], before[vid][0], "version inchangée pour {}".format(vid))
            self.assertGreater(after[vid][1], before[vid][1], "updated_at inchangé pour {}".format(vid))
        for vid in untouched:
            self.assertEqual(after[vid], before[vid], "véhicule {} modifié à tort".format(vid))

    def last_id(self, table):
        return self.query("SELECT MAX(id) FROM {}".format(table))[0][0]


class VehicleTriggersTest(TriggerTestCase):

    def test_insert_vehicle(self):
        vid = vehicle_repository.insert_vehicle("C", "", "", "", "", "", "")
        row = self.query("SELECT uuid, sync_version, updated_at, updated_by FROM vehicules WHERE id=?", (vid,))[0]
        self.assertTrue(row["uuid"])
        self.assertEqual(len(row["uuid"]), 36)
        self.assertGreaterEqual(row["sync_version"], 1)
        self.assertTrue(row["updated_at"])
        self.assertTrue(row["updated_by"])

    def test_uuid_uniques(self):
        for i in range(20):
            vehicle_repository.insert_vehicle("V{}".format(i), "", "", "", "", "", "")
        uuids = [r[0] for r in self.query("SELECT uuid FROM vehicules")]
        self.assertEqual(len(uuids), len(set(uuids)))

    def test_update_vehicle(self):
        before = self.snapshot()
        vehicle_repository.update_vehicle(self.va, "A2", "Renault", "Clio", "", "Essence", "2015", "AA-111-AA")
        self.assertBumped(before, [self.va], [self.vb])

    def test_update_vehicle_sans_changement_ne_bouge_pas(self):
        before = self.snapshot()
        vehicle_repository.update_vehicle(self.va, "A", "Renault", "Clio", "", "Essence", "2015", "AA-111-AA")
        self.assertEqual(self.snapshot(), before)

    def test_delete_vehicle_cascade_et_trace(self):
        fuel_repository.insert_plein(self.va, "2026-01-01", 1000, 40, 1.8)
        maintenance_repository.insert_entretien(self.va, "2026-01-02", 1100, "Entretien", self.tg, cout=50)
        preconisation_repository.insert_preconisation(self.va, "Huile")
        own = maintenance_type_repository.create_type_for_vehicle(self.va, "Courroie", 120000)
        va_uuid = self.query("SELECT uuid FROM vehicules WHERE id=?", (self.va,))[0][0]
        before = self.snapshot()

        vehicle_repository.delete_vehicle(self.va)

        for table in ("pleins", "entretiens", "preconisations", "vehicule_entretien_types"):
            n = self.query("SELECT COUNT(*) FROM {} WHERE vehicule_id=?".format(table), (self.va,))[0][0]
            self.assertEqual(n, 0, table)
        tomb = self.query("SELECT uuid, version, deleted_at, deleted_by FROM sync_tombstones")
        self.assertEqual(len(tomb), 1)
        self.assertEqual(tomb[0]["uuid"], va_uuid)
        self.assertGreater(tomb[0]["version"], before[self.va][0])
        self.assertTrue(tomb[0]["deleted_at"])
        self.assertTrue(tomb[0]["deleted_by"])
        # Le type propre disparaît avec le véhicule (ON DELETE CASCADE), le global reste.
        self.assertEqual(self.query("SELECT COUNT(*) FROM entretien_types WHERE id=?", (own,))[0][0], 0)
        self.assertEqual(self.query("SELECT COUNT(*) FROM entretien_types WHERE id=?", (self.tg,))[0][0], 1)
        self.assertEqual(self.snapshot()[self.vb], before[self.vb])


class FuelTriggersTest(TriggerTestCase):

    def test_insert_plein(self):
        before = self.snapshot()
        fuel_repository.insert_plein(self.va, "2026-01-01", 1000, 40, 1.8, lieu="Total")
        self.assertBumped(before, [self.va], [self.vb])

    def test_update_plein(self):
        fuel_repository.insert_plein(self.va, "2026-01-01", 1000, 40, 1.8)
        pid = self.last_id("pleins")
        before = self.snapshot()
        fuel_repository.update_plein(pid, self.va, "2026-01-01", 1000, 41, 1.8)
        self.assertBumped(before, [self.va], [self.vb])

    def test_update_plein_change_de_vehicule(self):
        fuel_repository.insert_plein(self.va, "2026-01-01", 1000, 40, 1.8)
        pid = self.last_id("pleins")
        before = self.snapshot()
        fuel_repository.update_plein(pid, self.vb, "2026-01-01", 1000, 40, 1.8)
        self.assertBumped(before, [self.va, self.vb])

    def test_delete_plein(self):
        fuel_repository.insert_plein(self.va, "2026-01-01", 1000, 40, 1.8)
        pid = self.last_id("pleins")
        before = self.snapshot()
        fuel_repository.delete_plein(pid)
        self.assertBumped(before, [self.va], [self.vb])


class MaintenanceTriggersTest(TriggerTestCase):

    def test_insert_entretien(self):
        before = self.snapshot()
        maintenance_repository.insert_entretien(self.va, "2026-01-02", 1100, "Entretien", self.tg, cout=50)
        self.assertBumped(before, [self.va], [self.vb])

    def test_update_entretien(self):
        maintenance_repository.insert_entretien(self.va, "2026-01-02", 1100, "Entretien", self.tg, cout=50)
        eid = self.last_id("entretiens")
        before = self.snapshot()
        maintenance_repository.update_entretien(eid, self.va, "2026-01-02", 1100, "Entretien", self.tg, cout=60)
        self.assertBumped(before, [self.va], [self.vb])

    def test_delete_entretien(self):
        maintenance_repository.insert_entretien(self.va, "2026-01-02", 1100, "Entretien", self.tg, cout=50)
        eid = self.last_id("entretiens")
        before = self.snapshot()
        maintenance_repository.delete_entretien(eid)
        self.assertBumped(before, [self.va], [self.vb])


class PreconisationTriggersTest(TriggerTestCase):

    def test_insert_preconisation(self):
        before = self.snapshot()
        preconisation_repository.insert_preconisation(self.va, "Huile 5W30")
        self.assertBumped(before, [self.va], [self.vb])

    def test_update_preconisation(self):
        preconisation_repository.insert_preconisation(self.va, "Huile 5W30")
        pid = self.last_id("preconisations")
        before = self.snapshot()
        preconisation_repository.update_preconisation(pid, "Huile 5W40")
        self.assertBumped(before, [self.va], [self.vb])

    def test_delete_preconisation(self):
        preconisation_repository.insert_preconisation(self.va, "Huile 5W30")
        pid = self.last_id("preconisations")
        before = self.snapshot()
        preconisation_repository.delete_preconisation(pid)
        self.assertBumped(before, [self.va], [self.vb])


class TypeTriggersTest(TriggerTestCase):

    def test_create_type_for_vehicle(self):
        before = self.snapshot()
        tid = maintenance_type_repository.create_type_for_vehicle(self.va, "Courroie", 120000, 60)
        self.assertBumped(before, [self.va], [self.vb])
        self.assertTrue(self.query("SELECT updated_at FROM entretien_types WHERE id=?", (tid,))[0][0])

    def test_update_type_propre(self):
        tid = maintenance_type_repository.create_type_for_vehicle(self.va, "Courroie", 120000, 60)
        before = self.snapshot()
        maintenance_type_repository.update_type(tid, "Courroie distribution", 120000, 60)
        self.assertBumped(before, [self.va], [self.vb])

    def test_update_type_global_touche_tous_les_vehicules_lies(self):
        before = self.snapshot()
        t_before = self.query("SELECT updated_at FROM entretien_types WHERE id=?", (self.tg,))[0][0]
        maintenance_type_repository.update_type(self.tg, "Vidange moteur", 20000, 12)
        self.assertBumped(before, [self.va, self.vb])
        t_after = self.query("SELECT updated_at FROM entretien_types WHERE id=?", (self.tg,))[0][0]
        self.assertGreater(t_after, t_before)

    def test_colonne_ancienne_du_type_suivie(self):
        tid = maintenance_type_repository.create_type_for_vehicle(self.va, "Courroie", 120000)
        before = self.snapshot()
        self.execute("UPDATE entretien_types SET description='Kit complet' WHERE id=?", (tid,))
        self.assertBumped(before, [self.va], [self.vb])

    def test_colonne_ancienne_du_lien_suivie(self):
        before = self.snapshot()
        self.execute("UPDATE vehicule_entretien_types SET notes='x' WHERE vehicule_id=? AND type_id=?",
                     (self.va, self.tg))
        self.assertBumped(before, [self.va], [self.vb])

    def test_update_type_global_non_lie_ne_touche_personne(self):
        other = self.execute("INSERT INTO entretien_types(nom) VALUES ('Pneus')")
        before = self.snapshot()
        maintenance_type_repository.update_type(other, "Pneus hiver", 30000)
        self.assertEqual(self.snapshot(), before)

    def test_delete_type_from_vehicle(self):
        before = self.snapshot()
        maintenance_type_repository.delete_type_from_vehicle(self.va, self.tg)
        self.assertBumped(before, [self.va], [self.vb])

    def test_delete_type_propre_supprime_le_type(self):
        tid = maintenance_type_repository.create_type_for_vehicle(self.va, "Courroie", 120000)
        before = self.snapshot()
        maintenance_type_repository.delete_type_from_vehicle(self.va, tid)
        self.assertEqual(self.query("SELECT COUNT(*) FROM entretien_types WHERE id=?", (tid,))[0][0], 0)
        self.assertBumped(before, [self.va], [self.vb])

    def test_set_vehicle_type_enabled(self):
        before = self.snapshot()
        maintenance_type_repository.set_vehicle_type_enabled(self.va, self.tg, 0)
        self.assertBumped(before, [self.va], [self.vb])

    def test_set_vehicle_type_enabled_cree_le_lien(self):
        other = self.execute("INSERT INTO entretien_types(nom) VALUES ('Pneus')")
        before = self.snapshot()
        maintenance_type_repository.set_vehicle_type_enabled(self.va, other, 1)
        self.assertBumped(before, [self.va], [self.vb])


class CascadeTriggersTest(TriggerTestCase):

    def test_suppression_type_global_touche_chaque_vehicule_lie(self):
        # Lien sur A et B ; entretien de A référençant le type (type_id passera à NULL).
        maintenance_repository.insert_entretien(self.va, "2026-01-02", 1100, "Entretien", self.tg, cout=50)
        vc = vehicle_repository.insert_vehicle("C", "", "", "", "", "", "")
        time.sleep(0.002)
        before = self.snapshot()
        self.execute("DELETE FROM entretien_types WHERE id=?", (self.tg,))
        self.assertBumped(before, [self.va, self.vb], [vc])
        self.assertIsNone(self.query("SELECT type_id FROM entretiens WHERE vehicule_id=?", (self.va,))[0][0])

    def test_entretien_dont_le_type_disparait(self):
        tid = maintenance_type_repository.create_type_for_vehicle(self.va, "Courroie", 120000)
        maintenance_repository.insert_entretien(self.va, "2026-01-02", 1100, "Entretien", tid)
        before = self.snapshot()
        self.execute("DELETE FROM entretien_types WHERE id=?", (tid,))
        self.assertBumped(before, [self.va], [self.vb])


class SuspendTest(TriggerTestCase):
    """Pendant l'application d'une synchro, aucune version ne doit changer."""

    def test_aucune_version_ne_bouge_pendant_la_suspension(self):
        fuel_repository.insert_plein(self.va, "2026-01-01", 1000, 40, 1.8)
        pid = self.last_id("pleins")
        self.execute("INSERT INTO sync_suspend(x) VALUES (1)")
        before = self.snapshot()

        vehicle_repository.update_vehicle(self.va, "A2", "", "", "", "", "", "")
        fuel_repository.update_plein(pid, self.va, "2026-01-01", 1000, 41, 1.8)
        fuel_repository.insert_plein(self.vb, "2026-01-01", 1000, 40, 1.8)
        maintenance_repository.insert_entretien(self.va, "2026-01-02", 1100, "Entretien", self.tg)
        preconisation_repository.insert_preconisation(self.vb, "Texte")
        tid = maintenance_type_repository.create_type_for_vehicle(self.va, "Courroie", 120000)
        maintenance_type_repository.update_type(self.tg, "Vidange moteur", 20000)
        maintenance_type_repository.set_vehicle_type_enabled(self.vb, self.tg, 0)
        maintenance_type_repository.delete_type_from_vehicle(self.va, tid)
        vc = vehicle_repository.insert_vehicle("C", "", "", "", "", "", "")
        vehicle_repository.delete_vehicle(self.vb)

        after = self.snapshot()
        self.assertEqual(after[self.va], before[self.va])
        self.assertEqual(after[vc][0], 0)
        self.assertTrue(self.query("SELECT uuid FROM vehicules WHERE id=?", (vc,))[0][0])
        self.assertEqual(self.query("SELECT COUNT(*) FROM sync_tombstones")[0][0], 0)

        self.execute("DELETE FROM sync_suspend")
        before = self.snapshot()
        fuel_repository.update_plein(pid, self.va, "2026-01-01", 1000, 42, 1.8)
        self.assertBumped(before, [self.va])
