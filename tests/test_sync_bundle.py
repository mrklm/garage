# -*- coding: utf-8 -*-
"""Paquet véhicule : empreinte stable entre postes et application en bloc."""

import copy
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

import database
import fuel_repository
import maintenance_repository
import maintenance_type_repository
import preconisation_repository
import vehicle_repository
from sync_bundle import (BundleError, apply_vehicle_record, bundle_hash, clone_record_as_new_vehicle,
                         connect, export_all_vehicle_records, export_global_types, export_vehicle_record,
                         merge_global_types, norm_value, sync_transaction)
from tests.support import TEMPLATE_DB

PHOTO_ID = "0123456789abcdef"


class Poste:
    """Une base et un dossier photos, comme sur un poste réel."""

    def __init__(self, root, name):
        self.dir = os.path.join(root, name)
        os.makedirs(self.dir)
        self.db = os.path.join(self.dir, "garage.db")
        self.photos = os.path.join(self.dir, "vehicle_photos")
        os.makedirs(self.photos)
        shutil.copy(TEMPLATE_DB, self.db)
        with self.use():
            database._ensure_schema()

    def use(self):
        """Les repositories écrivent dans cette base."""
        return mock.patch.object(database, "DB_FILE", self.db)

    def conn(self):
        return connect(self.db)

    def q(self, sql, params=()):
        c = sqlite3.connect(self.db)
        c.row_factory = sqlite3.Row
        try:
            return c.execute(sql, params).fetchall()
        finally:
            c.close()

    def export(self, uuid):
        c = self.conn()
        try:
            vid = c.execute("SELECT id FROM vehicules WHERE uuid=?", (uuid,)).fetchone()[0]
            return export_vehicle_record(c, vid, self.photos)
        finally:
            c.close()

    def apply(self, record, **kw):
        c = self.conn()
        try:
            with sync_transaction(c):
                return apply_vehicle_record(c, record, self.photos, **kw)
        finally:
            c.close()

    def counts(self, vid):
        return {t: self.q("SELECT COUNT(*) FROM {} WHERE vehicule_id=?".format(t), (vid,))[0][0]
                for t in ("pleins", "entretiens", "preconisations", "vehicule_entretien_types")}

    def snapshot_versions(self):
        return {r["uuid"]: (r["sync_version"], r["updated_at"])
                for r in self.q("SELECT uuid, sync_version, updated_at FROM vehicules")}


class BundleTestCase(unittest.TestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="garage-bundle-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.a = Poste(self.root, "inspiron")
        self.b = Poste(self.root, "macbook")
        self.va_uuid = self._fill_a()

    def _fill_a(self):
        open(os.path.join(self.a.photos, "P{}.png".format(PHOTO_ID)), "wb").close()
        with self.a.use():
            vid = vehicle_repository.insert_vehicle("Biche", "Citroe\u0308n", "C3", "1.2", "Essence", "2012",
                                                    "AB-123-CD", photo_file="P{}.png".format(PHOTO_ID))
            t1 = maintenance_type_repository.create_type_for_vehicle(vid, "Remplacement Batterie")
            t2 = maintenance_type_repository.create_type_for_vehicle(vid, "Remplacement Batterie")
            t3 = maintenance_type_repository.create_type_for_vehicle(vid, "Vidange", 15000, 12)
            tg = self._global_type("Contrôle technique", 0, 24)
            maintenance_type_repository.set_vehicle_type_enabled(vid, tg, 1)
            maintenance_type_repository.set_vehicle_type_enabled(vid, t3, 0)
            fuel_repository.insert_plein(vid, "2026-01-05", 120000, 43.46, 1.429, 62.10434, "Total")
            fuel_repository.insert_plein(vid, "2026-02-05", 120600, 50.0, 1.44, 72.0, None)
            maintenance_repository.insert_entretien(vid, "2025-06-01", 110000, "Remplacement", t1, cout=120)
            maintenance_repository.insert_entretien(vid, "2026-01-10", 120100, "Remplacement", t2, cout=135.5)
            maintenance_repository.insert_entretien(vid, "2026-01-11", 120110, "Contrôle", tg,
                                                    battery_voltage=12.6, details="RAS")
            maintenance_repository.insert_entretien(vid, "2026-01-12", 120120, "Entretien", t3, cout=89.9,
                                                    performed_by="Garage du coin")
            preconisation_repository.insert_preconisation(vid, "Huile 5W30")
            preconisation_repository.insert_preconisation(vid, "Pneus 185/65 R15")
        return self.a.q("SELECT uuid FROM vehicules WHERE id=?", (vid,))[0][0]

    def _global_type(self, nom, period_km, period_months):
        c = sqlite3.connect(database.DB_FILE)
        try:
            cur = c.execute("INSERT INTO entretien_types(nom, owner_vehicle_id, period_km, period_months) "
                            "VALUES (?, NULL, ?, ?)", (nom, period_km, period_months))
            c.commit()
            return cur.lastrowid
        finally:
            c.close()


class TransferTest(BundleTestCase):

    def test_empreinte_identique_apres_transfert(self):
        rec_a = self.a.export(self.va_uuid)
        vid_b = self.b.apply(rec_a)
        rec_b = self.b.export(self.va_uuid)
        self.assertEqual(rec_b["hash"], rec_a["hash"])
        self.assertEqual(rec_b["data"], rec_a["data"])
        self.assertEqual(rec_b["version"], rec_a["version"])
        self.assertEqual(rec_b["base_hash"], rec_a["hash"])
        vid_a = self.a.q("SELECT id FROM vehicules WHERE uuid=?", (self.va_uuid,))[0][0]
        self.assertEqual(self.b.counts(vid_b), self.a.counts(vid_a))
        # Les types propres de même nom restent distincts et bien référencés.
        n = self.b.q("SELECT COUNT(*) FROM entretien_types WHERE owner_vehicle_id=? AND nom=?",
                     (vid_b, "Remplacement Batterie"))[0][0]
        self.assertEqual(n, 2)

    def test_aller_retour(self):
        rec_a = self.a.export(self.va_uuid)
        self.b.apply(rec_a)
        rec_b = self.b.export(self.va_uuid)
        self.a.apply(rec_b)
        self.assertEqual(self.a.export(self.va_uuid)["hash"], rec_a["hash"])

    def test_application_repetee_sans_doublon(self):
        rec = self.a.export(self.va_uuid)
        vid1 = self.b.apply(rec)
        before = self.b.counts(vid1)
        n_types = self.b.q("SELECT COUNT(*) FROM entretien_types")[0][0]
        vid2 = self.b.apply(rec)
        self.assertEqual(vid1, vid2)
        self.assertEqual(self.b.counts(vid2), before)
        self.assertEqual(self.b.q("SELECT COUNT(*) FROM entretien_types")[0][0], n_types)
        self.assertEqual(self.b.export(self.va_uuid)["hash"], rec["hash"])

    def test_remplacement_en_bloc(self):
        vid_b = self.b.apply(self.a.export(self.va_uuid))
        vid_a = self.a.q("SELECT id FROM vehicules WHERE uuid=?", (self.va_uuid,))[0][0]
        with self.a.use():
            fuel_repository.insert_plein(vid_a, "2026-03-01", 121000, 40, 1.5)
            eid = self.a.q("SELECT MIN(id) FROM entretiens WHERE vehicule_id=?", (vid_a,))[0][0]
            maintenance_repository.delete_entretien(eid)
            tid = self.a.q("SELECT id FROM entretien_types WHERE nom='Vidange'")[0][0]
            maintenance_type_repository.update_type(tid, "Vidange + filtre", 20000, 12)
            vehicle_repository.update_vehicle(vid_a, "Biche", "Citroën", "C3", "1.2", "Essence", "2012",
                                              "AB-123-CD", photo_file=None)
        rec = self.a.export(self.va_uuid)
        vid_b2 = self.b.apply(rec)
        self.assertEqual(vid_b2, vid_b)  # id local conservé
        self.assertEqual(self.b.export(self.va_uuid)["data"], rec["data"])
        self.assertEqual(self.b.counts(vid_b), self.a.counts(vid_a))
        self.assertIsNone(self.b.q("SELECT photo_file FROM vehicules WHERE id=?", (vid_b,))[0][0])

    def test_autre_vehicule_intact(self):
        with self.b.use():
            vc = vehicle_repository.insert_vehicle("Titine", "", "", "", "", "", "")
            fuel_repository.insert_plein(vc, "2026-01-01", 1000, 30, 1.7)
            tc = maintenance_type_repository.create_type_for_vehicle(vc, "Vidange", 10000)
            maintenance_repository.insert_entretien(vc, "2026-01-02", 1100, "Entretien", tc)
        vc_uuid = self.b.q("SELECT uuid FROM vehicules WHERE id=?", (vc,))[0][0]
        before = self.b.export(vc_uuid)
        versions = self.b.snapshot_versions()[vc_uuid]
        self.b.apply(self.a.export(self.va_uuid))
        self.b.apply(self.a.export(self.va_uuid))
        self.assertEqual(self.b.export(vc_uuid)["hash"], before["hash"])
        self.assertEqual(self.b.snapshot_versions()[vc_uuid], versions)

    def test_triggers_suspendus_puis_reactives(self):
        rec = self.a.export(self.va_uuid)
        vid_b = self.b.apply(rec)
        row = self.b.q("SELECT sync_version, updated_at, updated_by FROM vehicules WHERE id=?", (vid_b,))[0]
        self.assertEqual(row["sync_version"], rec["version"])
        self.assertEqual(row["updated_at"], rec["updated_at"])
        self.assertEqual(row["updated_by"], rec["updated_by"])
        self.assertEqual(self.b.q("SELECT COUNT(*) FROM sync_suspend")[0][0], 0)
        time.sleep(0.002)
        with self.b.use():
            fuel_repository.insert_plein(vid_b, "2026-04-01", 122000, 30, 1.7)
        self.assertGreater(self.b.q("SELECT sync_version FROM vehicules WHERE id=?", (vid_b,))[0][0],
                           rec["version"])
        self.assertNotEqual(self.b.export(self.va_uuid)["hash"], rec["hash"])

    def test_trace_de_suppression_effacee(self):
        c = self.b.conn()
        c.execute("INSERT INTO sync_tombstones(uuid, version) VALUES (?, 3)", (self.va_uuid,))
        c.close()
        self.b.apply(self.a.export(self.va_uuid))
        self.assertEqual(self.b.q("SELECT COUNT(*) FROM sync_tombstones")[0][0], 0)


class HashStabilityTest(BundleTestCase):

    def test_champs_exclus_sans_effet(self):
        h = self.a.export(self.va_uuid)["hash"]
        shutil.copy(os.path.join(self.a.photos, "P{}.png".format(PHOTO_ID)), os.path.join(self.a.photos, "x"))
        c = self.a.conn()
        c.execute("INSERT INTO sync_suspend(x) VALUES (1)")
        c.execute("UPDATE vehicules SET sync_version=99, updated_at='2000-01-01', updated_by='autre', "
                  "sync_base_hash='zz' WHERE uuid=?", (self.va_uuid,))
        c.execute("DELETE FROM sync_suspend")
        c.close()
        self.assertEqual(self.a.export(self.va_uuid)["hash"], h)

    def test_photo_representee_par_son_contenu(self):
        from vehicle_photo_store import photo_name_for_file
        src = os.path.join(self.a.photos, "V7.png")
        with open(src, "wb") as f:
            f.write(b"contenu photo")
        pid = photo_name_for_file(src)[1:17]
        c = self.a.conn()
        c.execute("UPDATE vehicules SET photo_file='V7.png' WHERE uuid=?", (self.va_uuid,))
        rec_v = self.a.export(self.va_uuid)
        os.rename(src, os.path.join(self.a.photos, "P{}.png".format(pid)))
        c.execute("UPDATE vehicules SET photo_file=? WHERE uuid=?", ("P{}.png".format(pid), self.va_uuid))
        c.close()
        self.assertEqual(rec_v["data"]["photo"], pid)
        self.assertEqual(self.a.export(self.va_uuid)["hash"], rec_v["hash"])
        # Côté B : la même image déjà présente sous un autre nom est conservée.
        with open(os.path.join(self.b.photos, "V1.png"), "wb") as f:
            f.write(b"contenu photo")
        vid_b = self.b.apply(rec_v)
        c = self.b.conn()
        c.execute("UPDATE vehicules SET photo_file='V1.png' WHERE id=?", (vid_b,))
        c.close()
        self.b.apply(rec_v)
        self.assertEqual(self.b.q("SELECT photo_file FROM vehicules WHERE id=?", (vid_b,))[0][0], "V1.png")

    def test_normalisation(self):
        self.assertEqual(norm_value(72.0), 72)
        self.assertEqual(norm_value(72), 72)
        self.assertEqual(norm_value(72.0000001), 72)
        self.assertEqual(norm_value(62.10434), 62.10434)
        self.assertEqual(norm_value(0.1 + 0.2), 0.3)
        self.assertEqual(norm_value(-0.0), 0)
        self.assertIsNone(norm_value(float("nan")))
        self.assertEqual(norm_value("Citroe\u0308n"), "Citro\u00ebn")
        self.assertEqual(bundle_hash({"a": norm_value(72.0), "b": norm_value("e\u0301")}),
                         bundle_hash({"b": norm_value("\u00e9"), "a": norm_value(72)}))

    def test_ordre_de_saisie_sans_effet(self):
        with self.b.use():
            vid = vehicle_repository.insert_vehicle("X", "", "", "", "", "", "")
            fuel_repository.insert_plein(vid, "2026-01-01", 1000, 30, 1.7)
            fuel_repository.insert_plein(vid, "2026-02-01", 2000, 31, 1.8)
        uuid_b = self.b.q("SELECT uuid FROM vehicules WHERE id=?", (vid,))[0][0]
        h1 = self.b.export(uuid_b)["hash"]
        c = self.b.conn()
        c.execute("INSERT INTO sync_suspend(x) VALUES (1)")
        rows = c.execute("SELECT * FROM pleins WHERE vehicule_id=? ORDER BY id DESC", (vid,)).fetchall()
        c.execute("DELETE FROM pleins WHERE vehicule_id=?", (vid,))
        for r in rows:  # ordre inversé, nouveaux id
            c.execute("INSERT INTO pleins(vehicule_id, date_iso, km, litres, prix_litre, total, lieu) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?)", (vid, r["date_iso"], r["km"], r["litres"],
                                                       r["prix_litre"], r["total"], r["lieu"]))
        c.execute("DELETE FROM sync_suspend")
        c.close()
        self.assertEqual(self.b.export(uuid_b)["hash"], h1)


class InvalidRecordTest(BundleTestCase):

    def _b_state(self):
        return [tuple(r) for r in self.b.q("SELECT uuid, sync_version FROM vehicules")], \
            self.b.q("SELECT COUNT(*) FROM pleins")[0][0], self.b.q("SELECT COUNT(*) FROM entretien_types")[0][0]

    def test_contenu_altere_refuse(self):
        rec = self.a.export(self.va_uuid)
        bad = copy.deepcopy(rec)
        bad["data"]["pleins"][0]["litres"] = 999
        before = self._b_state()
        with self.assertRaises(BundleError):
            self.b.apply(bad)
        self.assertEqual(self._b_state(), before)

    def test_paquet_incomplet_refuse(self):
        rec = self.a.export(self.va_uuid)
        for mutilate in (lambda r: r["data"].pop("pleins"), lambda r: r.pop("data"),
                         lambda r: r["data"].update(format=99), lambda r: r.update(uuid="autre")):
            bad = copy.deepcopy(rec)
            mutilate(bad)
            with self.assertRaises(BundleError):
                self.b.apply(bad)
        self.assertEqual(self.b.q("SELECT COUNT(*) FROM vehicules")[0][0], 0)

    def test_echec_apres_ecriture_annule_tout(self):
        rec = self.a.export(self.va_uuid)
        self.b.apply(rec)
        before = self._b_state()
        rec2 = copy.deepcopy(rec)
        with self.assertRaises(BundleError):
            self.b.apply(rec2, photo_file="V999.png")  # photo différente : empreinte incohérente
        self.assertEqual(self._b_state(), before)
        self.assertEqual(self.b.export(self.va_uuid)["hash"], rec["hash"])
        self.assertEqual(self.b.q("SELECT COUNT(*) FROM sync_suspend")[0][0], 0)


class GlobalTypesTest(BundleTestCase):

    def _merge(self, poste, remote):
        c = poste.conn()
        try:
            with sync_transaction(c):
                return merge_global_types(c, remote)
        finally:
            c.close()

    def _globals(self, poste):
        return {r["nom"]: (r["period_km"], r["period_months"], r["updated_at"])
                for r in poste.q("SELECT nom, period_km, period_months, updated_at FROM entretien_types "
                                 "WHERE owner_vehicle_id IS NULL")}

    def test_cree_si_absent(self):
        remote = export_global_types(self.a.conn())
        self.assertEqual(self._merge(self.b, remote), 1)
        g = self._globals(self.b)
        self.assertEqual(g["Contrôle technique"][:2], (0, 24))
        self.assertEqual(g["Contrôle technique"][2], remote[0]["updated_at"])
        self.assertEqual(self._merge(self.b, remote), 0)

    def test_plus_recent_gagne(self):
        self._merge(self.b, [{"nom": "controle TECHNIQUE ", "period_km": 0, "period_months": 12,
                              "is_active": 1, "updated_at": "2026-01-01T00:00:00.000Z"}])
        versions = self.b.snapshot_versions()
        # Plus ancien : ignoré.
        self.assertEqual(self._merge(self.b, [{"nom": "Controle technique", "period_months": 6, "is_active": 1,
                                               "updated_at": "2025-01-01T00:00:00.000Z"}]), 0)
        # Plus récent (même nom à la casse et aux espaces près) : appliqué.
        self.assertEqual(self._merge(self.b, [{"nom": "Controle technique", "period_km": 0, "period_months": 24,
                                               "is_active": 1, "updated_at": "2026-06-01T00:00:00.000Z"}]), 1)
        g = self._globals(self.b)
        self.assertEqual(len(g), 1)
        self.assertEqual(g["Controle technique"], (0, 24, "2026-06-01T00:00:00.000Z"))
        self.assertEqual(self.b.snapshot_versions(), versions)

    def test_type_global_reference_par_nom(self):
        rec = self.a.export(self.va_uuid)
        refs = [l["type"] for l in rec["data"]["links"]]
        self.assertIn({"global": "Contrôle technique"}, refs)
        vid_b = self.b.apply(rec)  # le type global est créé à la volée
        self.assertEqual(self.b.q("SELECT COUNT(*) FROM entretien_types WHERE owner_vehicle_id IS NULL")[0][0], 1)
        self.assertEqual(self.b.export(self.va_uuid)["hash"], rec["hash"])
        self.assertTrue(vid_b)


class CloneTest(BundleTestCase):

    def test_conserver_les_deux(self):
        rec = self.a.export(self.va_uuid)
        self.b.apply(rec)
        clone = clone_record_as_new_vehicle(rec, "(copie macbook)")
        self.assertNotEqual(clone["uuid"], rec["uuid"])
        vid = self.b.apply(clone)
        self.assertEqual(self.b.q("SELECT COUNT(*) FROM vehicules")[0][0], 2)
        self.assertEqual(self.b.q("SELECT nom FROM vehicules WHERE id=?", (vid,))[0][0], "Biche (copie macbook)")
        self.assertEqual(self.b.export(clone["uuid"])["hash"], clone["hash"])
        self.assertEqual(self.b.export(self.va_uuid)["hash"], rec["hash"])


class ExportAllTest(BundleTestCase):

    def test_export_complet(self):
        c = self.a.conn()
        try:
            recs = export_all_vehicle_records(c, self.a.photos)
        finally:
            c.close()
        self.assertEqual([r["uuid"] for r in recs], [self.va_uuid])
        self.assertEqual(len(recs[0]["data"]["pleins"]), 2)
        self.assertEqual(len(recs[0]["data"]["entretiens"]), 4)
        self.assertEqual(len(recs[0]["data"]["types"]), 3)
        for item in recs[0]["data"]["types"]:
            self.assertNotIn("id", item)
