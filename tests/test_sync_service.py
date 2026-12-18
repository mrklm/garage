# -*- coding: utf-8 -*-
"""Synchronisation de bout en bout entre deux postes simulés et un dossier d'échange."""

import errno
import json
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
import uuid as uuid_mod
from unittest import mock

import database
import fuel_repository
import maintenance_repository
import maintenance_type_repository
import settings_store
import sync_exchange as ex
import sync_service as svc
import vehicle_repository
from tests.support import TEMPLATE_DB
from vehicle_photo_store import store_vehicle_photo


class Poste:

    def __init__(self, root, name, exchange_root):
        self.dir = os.path.join(root, name)
        os.makedirs(self.dir)
        self.name = name
        self.uuid = str(uuid_mod.uuid4())
        self.exchange = exchange_root
        self.db = os.path.join(self.dir, "garage.db")
        self.photos = os.path.join(self.dir, "vehicle_photos")
        os.makedirs(self.photos)
        shutil.copy(TEMPLATE_DB, self.db)
        with self.use():
            database._ensure_schema()

    def use(self):
        return mock.patch.object(database, "DB_FILE", self.db)

    def sync(self):
        report = svc.run_sync(self.db, self.photos, self.exchange, self.uuid, self.name, "test")
        if report.status != "ok" or report.errors:
            raise AssertionError("Synchro {} : {} {} {}".format(self.name, report.status, report.message,
                                                                 report.errors))
        return report

    def q(self, sql, params=()):
        c = sqlite3.connect(self.db)
        c.row_factory = sqlite3.Row
        try:
            return c.execute(sql, params).fetchall()
        finally:
            c.close()

    def vid(self, vuuid):
        rows = self.q("SELECT id FROM vehicules WHERE uuid=?", (vuuid,))
        return rows[0][0] if rows else None

    def hashes(self):
        from sync_bundle import connect, vehicle_hash
        c = connect(self.db)
        try:
            return {r["uuid"]: vehicle_hash(c, r["id"], self.photos) for r in c.execute("SELECT id, uuid FROM vehicules")}
        finally:
            c.close()

    def conflicts(self):
        from sync_bundle import connect
        c = connect(self.db)
        try:
            return svc.list_conflicts(c)
        finally:
            c.close()

    def resolve(self, choice, index=0):
        conflict = self.conflicts()[index]
        return svc.resolve_conflict(self.db, self.photos, self.exchange, conflict["id"], choice, self.name)

    def sync_backups(self):
        d = os.path.join(self.dir, "backups")
        return sorted(n for n in os.listdir(d) if n.startswith(svc.SYNC_BACKUP_PREFIX)) if os.path.isdir(d) else []

    def add_plein(self, vuuid, km):
        with self.use():
            fuel_repository.insert_plein(self.vid(vuuid), "2026-03-{:02d}".format(km % 28 + 1), km, 40, 1.7)


class SyncTestCase(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="garage-sync-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "Synchro")
        os.makedirs(self.root)
        ex.activate(self.root)
        self.a = Poste(self.tmp, "inspiron", self.root)
        self.b = Poste(self.tmp, "macbook-nana", self.root)

    def new_vehicle(self, poste, nom="Biche", photo=False):
        with poste.use():
            pf = None
            if photo:
                from PIL import Image
                src = os.path.join(self.tmp, "src-{}.png".format(nom))
                Image.new("RGB", (6, 6), (len(nom) * 20 % 255, 80, 160)).save(src)
                pf = store_vehicle_photo(src, poste.photos)
            vid = vehicle_repository.insert_vehicle(nom, "Citroën", "C3", "", "Essence", "2012", "AB-123-CD",
                                                    photo_file=pf)
            tid = maintenance_type_repository.create_type_for_vehicle(vid, "Vidange", 15000, 12)
            fuel_repository.insert_plein(vid, "2026-01-05", 120000, 43.46, 1.429, 62.10434, "Total")
            maintenance_repository.insert_entretien(vid, "2026-01-10", 120100, "Entretien", tid, cout=89.9)
        return poste.q("SELECT uuid FROM vehicules WHERE id=?", (vid,))[0][0]

    def shared(self, nom="Biche", photo=False):
        """Véhicule créé sur A puis reçu par B, état commun établi des deux côtés."""
        vu = self.new_vehicle(self.a, nom, photo)
        self.a.sync()
        self.b.sync()
        self.a.sync()
        return vu

    def assertInSync(self):
        self.assertEqual(self.a.hashes(), self.b.hashes())
        self.assertEqual(self.a.conflicts(), [])
        self.assertEqual(self.b.conflicts(), [])
        # Un aller-retour pour que chacun publie le nouvel état commun,
        # puis stabilité : de nouveaux passages ne changent plus rien.
        self.a.sync()
        self.b.sync()
        for p in (self.a, self.b, self.a, self.b):
            r = p.sync()
            self.assertFalse(r.changed, "{} a encore changé : {}".format(p.name, r))
            self.assertFalse(r.file_written, "{} réécrit son fichier sans raison".format(p.name))


class PropagationTest(SyncTestCase):

    def test_creation_propagee(self):
        vu = self.new_vehicle(self.a)
        ra = self.a.sync()
        self.assertTrue(ra.file_written)
        self.assertTrue(os.path.isfile(os.path.join(self.root, "garage", "inspiron.json")))
        rb = self.b.sync()
        self.assertEqual(rb.created, ["Biche"])
        self.assertEqual(rb.remote_postes, ["inspiron"])
        self.assertEqual(len(self.b.sync_backups()), 1)
        self.assertEqual(self.b.hashes()[vu], self.a.hashes()[vu])
        self.a.sync()
        self.assertEqual(self.a.q("SELECT sync_base_hash FROM vehicules")[0][0], self.a.hashes()[vu])
        self.assertInSync()
        self.assertEqual(len(self.b.sync_backups()), 1)  # aucune sauvegarde sans modification
        self.assertEqual(self.a.sync_backups(), [])

    def test_modification_d_un_seul_cote(self):
        vu = self.shared()
        self.b.add_plein(vu, 121000)
        self.b.sync()
        ra = self.a.sync()
        self.assertEqual(ra.updated, ["Biche"])
        self.assertEqual(self.a.q("SELECT COUNT(*) FROM pleins")[0][0], 2)
        self.assertInSync()

    def test_un_vehicule_chacun(self):
        va = self.new_vehicle(self.a, "Biche")
        vb = self.new_vehicle(self.b, "Titine")
        for p in (self.a, self.b, self.a, self.b):
            p.sync()
        self.assertEqual(set(self.a.hashes()), {va, vb})
        self.a.add_plein(va, 130000)
        self.b.add_plein(vb, 50000)
        for p in (self.a, self.b, self.a):
            p.sync()
        self.assertInSync()

    def test_identifiants_renumerotes(self):
        self.new_vehicle(self.b, "Titine")  # occupe les premiers id sur B
        vu = self.shared()
        self.assertNotEqual(self.a.vid(vu), self.b.vid(vu))
        self.assertEqual(self.a.hashes()[vu], self.b.hashes()[vu])

    def _delete_plein(self, poste, km):
        pid = poste.q("SELECT id FROM pleins WHERE km=?", (km,))[0][0]
        with poste.use():
            fuel_repository.delete_plein(pid)

    def test_ajout_puis_suppression_en_face(self):
        """Plein ajouté sur B, reçu puis supprimé sur A : B doit le perdre aussi.
        Le contenu revient à l'état commun d'avant (cas A-B-A)."""
        vu = self.shared()
        self.b.add_plein(vu, 121000)
        self.b.sync()
        self.assertEqual(self.a.sync().updated, ["Biche"])
        self._delete_plein(self.a, 121000)
        self.a.sync()
        rb = self.b.sync()
        self.assertEqual(rb.updated, ["Biche"])
        self.assertEqual(rb.conflicts, [])
        self.assertEqual(self.b.q("SELECT COUNT(*) FROM pleins WHERE km=121000")[0][0], 0)
        self.assertInSync()

    def test_retour_arriere_local_non_ecrase(self):
        """A reçoit un ajout de B puis le supprime avant que B ait relu :
        le vieux fichier de B ne doit pas réimposer le plein sur A."""
        vu = self.shared()
        self.b.add_plein(vu, 121000)
        self.b.sync()
        self.a.sync()
        self.b.sync()
        self.b.add_plein(vu, 122000)
        self.b.sync()
        self.a.sync()
        self._delete_plein(self.a, 122000)
        self.a.sync()
        self.a.sync()  # relit l'ancien fichier de B
        self.assertEqual(self.a.q("SELECT COUNT(*) FROM pleins WHERE km=122000")[0][0], 0)
        self.b.sync()
        self.assertEqual(self.b.q("SELECT COUNT(*) FROM pleins WHERE km=122000")[0][0], 0)
        self.assertEqual(self.b.q("SELECT COUNT(*) FROM pleins WHERE km=121000")[0][0], 1)
        self.assertInSync()


class ConflictTest(SyncTestCase):

    def _diverge(self):
        vu = self.shared()
        self.a.add_plein(vu, 121000)
        self.b.add_plein(vu, 122000)
        self.a.sync()
        rb = self.b.sync()
        self.assertFalse(rb.changed)
        self.assertEqual(len(rb.conflicts), 1)
        self.assertEqual(rb.conflicts[0]["kind"], svc.CONFLICT_BOTH_MODIFIED)
        self.assertEqual(rb.conflicts[0]["remote_poste_name"], "inspiron")
        # Rien n'est écrasé : B garde son plein, sans celui de A.
        kms = {r[0] for r in self.b.q("SELECT km FROM pleins")}
        self.assertIn(122000, kms)
        self.assertNotIn(121000, kms)
        ra = self.a.sync()
        self.assertEqual(len(ra.conflicts), 1)
        return vu

    def test_conflit_redetecte_sans_doublon(self):
        self._diverge()
        self.b.sync()
        self.b.sync()
        self.assertEqual(len(self.b.conflicts()), 1)

    def test_resolution_garder_ma_version(self):
        vu = self._diverge()
        self.b.resolve(svc.CHOICE_LOCAL)
        self.b.sync()
        ra = self.a.sync()
        self.assertEqual(ra.updated, ["Biche"])
        kms = {r[0] for r in self.a.q("SELECT km FROM pleins")}
        self.assertIn(122000, kms)
        self.assertNotIn(121000, kms)
        self.b.sync()
        self.assertInSync()
        self.assertTrue(vu)

    def test_resolution_prendre_l_autre(self):
        self._diverge()
        backup = self.b.resolve(svc.CHOICE_REMOTE)
        self.assertTrue(backup and os.path.isfile(backup))
        kms = {r[0] for r in self.b.q("SELECT km FROM pleins")}
        self.assertIn(121000, kms)
        self.assertNotIn(122000, kms)
        self.b.sync()
        self.a.sync()
        self.assertInSync()

    def test_resolution_garder_les_deux(self):
        self._diverge()
        self.b.resolve(svc.CHOICE_BOTH)
        noms = sorted(r[0] for r in self.b.q("SELECT nom FROM vehicules"))
        self.assertEqual(noms, ["Biche", "Biche (copie inspiron)"])
        self.b.sync()
        self.a.sync()
        self.b.sync()
        self.assertEqual(sorted(r[0] for r in self.a.q("SELECT nom FROM vehicules")), noms)
        self.assertInSync()
        # Chaque plein divergent existe une fois, dans l'un des deux véhicules.
        self.assertEqual(sorted(r[0] for r in self.a.q("SELECT km FROM pleins WHERE km > 120000")),
                         [121000, 122000])

    def test_choix_impossible(self):
        self._diverge()
        with self.assertRaises(ValueError):
            self.b.resolve("n'importe quoi")


class DeletionTest(SyncTestCase):

    def test_suppression_propagee_avec_copie(self):
        vu = self.shared(photo=True)
        with self.a.use():
            vehicle_repository.delete_vehicle(self.a.vid(vu))
        self.a.sync()
        rb = self.b.sync()
        self.assertEqual(rb.deleted, ["Biche"])
        self.assertIsNone(self.b.vid(vu))
        self.assertEqual(self.b.q("SELECT COUNT(*) FROM pleins")[0][0], 0)
        saved = os.listdir(os.path.join(self.b.dir, "backups", "suppressions"))
        self.assertTrue(any(n.startswith(vu) and n.endswith(".json") for n in saved))
        self.assertTrue(any(n.startswith(vu) and n.endswith(".png") for n in saved))
        rec = json.load(open(os.path.join(self.b.dir, "backups", "suppressions",
                                          [n for n in saved if n.endswith(".json")][0]), encoding="utf-8"))
        self.assertEqual(rec["uuid"], vu)
        self.assertEqual(len(rec["data"]["pleins"]), 1)
        self.assertEqual(len(self.b.sync_backups()), 2)  # réception + suppression
        self.a.sync()
        self.assertEqual(self.a.hashes(), {})
        self.assertInSync()

    def _delete_vs_modify(self):
        vu = self.shared()
        with self.a.use():
            vehicle_repository.delete_vehicle(self.a.vid(vu))
        self.b.add_plein(vu, 125000)
        self.a.sync()
        rb = self.b.sync()
        self.assertFalse(rb.changed)
        self.assertEqual([c["kind"] for c in rb.conflicts], [svc.CONFLICT_DELETED_THERE])
        self.assertIsNotNone(self.b.vid(vu))
        ra = self.a.sync()
        self.assertEqual([c["kind"] for c in ra.conflicts], [svc.CONFLICT_DELETED_HERE])
        self.assertIsNone(self.a.vid(vu))
        return vu

    def test_garder_le_vehicule_modifie(self):
        vu = self._delete_vs_modify()
        self.assertEqual(svc.allowed_choices(svc.CONFLICT_DELETED_THERE), (svc.CHOICE_LOCAL, svc.CHOICE_REMOTE))
        self.b.resolve(svc.CHOICE_LOCAL)
        self.b.sync()
        ra = self.a.sync()
        self.assertEqual(ra.created, ["Biche"])
        self.assertIsNotNone(self.a.vid(vu))
        self.b.sync()
        self.assertInSync()

    def test_accepter_la_suppression(self):
        vu = self._delete_vs_modify()
        self.b.resolve(svc.CHOICE_REMOTE)
        self.assertIsNone(self.b.vid(vu))
        self.b.sync()
        self.a.sync()
        self.assertInSync()
        self.assertEqual(self.a.hashes(), {})

    def test_maintenir_la_suppression_depuis_l_autre_poste(self):
        vu = self._delete_vs_modify()
        self.a.resolve(svc.CHOICE_LOCAL)
        self.a.sync()
        rb = self.b.sync()
        self.assertEqual(rb.deleted, ["Biche"])
        self.a.sync()
        self.assertInSync()
        self.assertIsNone(self.b.vid(vu))

    def test_reprendre_le_vehicule_depuis_le_poste_qui_l_a_supprime(self):
        vu = self._delete_vs_modify()
        self.a.resolve(svc.CHOICE_REMOTE)
        self.assertIsNotNone(self.a.vid(vu))
        self.a.sync()
        self.b.sync()
        self.a.sync()
        self.assertInSync()


class GlobalTypesSyncTest(SyncTestCase):

    def test_types_globaux(self):
        c = sqlite3.connect(self.a.db)
        c.execute("INSERT INTO entretien_types(nom, period_km, period_months) VALUES ('Contrôle technique', 0, 24)")
        c.commit()
        c.close()
        self.a.sync()
        self.b.sync()
        self.assertEqual(self.b.q("SELECT period_months FROM entretien_types WHERE owner_vehicle_id IS NULL")[0][0], 24)
        time.sleep(0.002)
        c = sqlite3.connect(self.b.db)
        c.execute("UPDATE entretien_types SET period_months=12 WHERE owner_vehicle_id IS NULL")
        c.commit()
        c.close()
        self.b.sync()
        self.a.sync()
        self.assertEqual(self.a.q("SELECT period_months FROM entretien_types WHERE owner_vehicle_id IS NULL")[0][0], 12)


class PhotoSyncTest(SyncTestCase):

    def test_photo_copiee(self):
        vu = self.shared(photo=True)
        pf_a = self.a.q("SELECT photo_file FROM vehicules")[0][0]
        pf_b = self.b.q("SELECT photo_file FROM vehicules")[0][0]
        self.assertEqual(pf_a, pf_b)
        with open(os.path.join(self.a.photos, pf_a), "rb") as fa, open(os.path.join(self.b.photos, pf_b), "rb") as fb:
            self.assertEqual(fa.read(), fb.read())
        self.assertTrue(os.path.isfile(os.path.join(self.root, "garage", "photos", pf_a[1:])))
        self.assertTrue(vu)

    def test_photo_pas_encore_arrivee(self):
        self.new_vehicle(self.a, photo=True)
        self.a.sync()
        photos = os.path.join(self.root, "garage", "photos")
        hidden = os.path.join(self.tmp, "cache")
        shutil.move(photos, hidden)
        rb = self.b.sync()
        self.assertEqual(rb.deferred, ["Biche"])
        self.assertEqual(self.b.hashes(), {})
        shutil.move(hidden, photos)
        rb = self.b.sync()
        self.assertEqual(rb.created, ["Biche"])

    def test_photo_alteree_refusee(self):
        self.new_vehicle(self.a, photo=True)
        self.a.sync()
        photos = os.path.join(self.root, "garage", "photos")
        name = os.listdir(photos)[0]
        with open(os.path.join(photos, name), "wb") as f:
            f.write(b"incomplet")
        rb = self.b.sync()
        self.assertEqual(rb.deferred, ["Biche"])
        self.assertEqual(os.listdir(self.b.photos), [])


class ExchangeRobustnessTest(SyncTestCase):

    def test_fichiers_ignores_et_invalides(self):
        self.new_vehicle(self.a)
        self.a.sync()
        d = os.path.join(self.root, "garage")
        good = open(os.path.join(d, "inspiron.json"), encoding="utf-8").read()
        intruder = json.loads(good)
        intruder["poste_uuid"] = str(uuid_mod.uuid4())
        intruder["vehicles"][0]["data"]["vehicle"]["nom"] = "Fantôme"
        bad = json.dumps(intruder)
        for name, content in (("._inspiron.json", bad), (".DS_Store", "x"), ("autre.json.tmp", bad),
                              ("inspiron.sync-conflict-20261218-1.json", bad),
                              ("tronque.json", good[: len(good) // 2]), ("vide.json", ""),
                              ("liste.json", "[]"), ("notes.txt", bad)):
            with open(os.path.join(d, name), "w", encoding="utf-8") as f:
                f.write(content)
        rb = self.b.sync()
        self.assertEqual(rb.created, ["Biche"])
        self.assertEqual(rb.remote_postes, ["inspiron"])

    def test_paquet_altere_signale(self):
        self.new_vehicle(self.a)
        self.a.sync()
        path = os.path.join(self.root, "garage", "inspiron.json")
        data = json.load(open(path, encoding="utf-8"))
        data["vehicles"][0]["data"]["pleins"][0]["litres"] = 999
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        rb = svc.run_sync(self.b.db, self.b.photos, self.root, self.b.uuid, self.b.name)
        self.assertEqual(rb.status, "ok")
        self.assertEqual(len(rb.errors), 1)
        self.assertEqual(self.b.hashes(), {})

    def test_dossier_absent(self):
        missing = os.path.join(self.tmp, "Volumes", "Synchro")
        r = svc.run_sync(self.a.db, self.a.photos, missing, self.a.uuid, self.a.name)
        self.assertEqual(r.status, "indisponible")
        self.assertFalse(os.path.exists(missing))
        self.assertFalse(os.path.exists(os.path.dirname(missing)))
        r = svc.run_sync(self.a.db, self.a.photos, None, self.a.uuid, self.a.name)
        self.assertEqual(r.status, "indisponible")

    def test_racine_non_activee(self):
        other = os.path.join(self.tmp, "VideSMB")
        os.makedirs(other)
        r = svc.run_sync(self.a.db, self.a.photos, other, self.a.uuid, self.a.name)
        self.assertEqual(r.status, "indisponible")
        self.assertEqual(os.listdir(other), [])
        with self.assertRaises(ex.ExchangeUnavailable):
            ex.activate(os.path.join(self.tmp, "inexistant"))

    def test_temporaires_orphelins(self):
        d = os.path.join(self.root, "garage")
        old = os.path.join(d, ".inspiron.json.tmp")
        fresh = os.path.join(d, "photos", ".0123456789abcdef.png.tmp")
        for p in (old, fresh):
            open(p, "w").close()
        past = time.time() - 2 * ex.STALE_TMP_SECONDS
        os.utime(old, (past, past))
        self.b.sync()
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(fresh))

    def test_pas_de_reecriture_inutile(self):
        self.new_vehicle(self.a)
        self.assertTrue(self.a.sync().file_written)
        path = os.path.join(self.root, "garage", "inspiron.json")
        mtime = os.stat(path).st_mtime_ns
        self.assertFalse(self.a.sync().file_written)
        self.assertEqual(os.stat(path).st_mtime_ns, mtime)

    def test_renommage_refuse_par_le_partage(self):
        self.new_vehicle(self.a)
        self.a.sync()
        self.a.add_plein(self.a.q("SELECT uuid FROM vehicules")[0][0], 130000)
        real_replace = os.replace

        def smb_replace(src, dst):
            if os.path.exists(dst):
                raise OSError(errno.EEXIST, "File exists")
            return real_replace(src, dst)

        with mock.patch.object(ex.os, "replace", side_effect=smb_replace):
            self.assertTrue(self.a.sync().file_written)
        self.assertEqual(self.b.sync().created, ["Biche"])
        self.assertEqual(self.b.q("SELECT COUNT(*) FROM pleins")[0][0], 2)
        self.assertEqual([n for n in os.listdir(os.path.join(self.root, "garage")) if n.endswith(".tmp")], [])

    def test_coupure_pendant_l_ecriture(self):
        vu = self.shared()
        path = os.path.join(self.root, "garage", "macbook-nana.json")
        before = open(path, "rb").read()
        self.b.add_plein(vu, 126000)
        with mock.patch.object(ex, "atomic_write_bytes", side_effect=OSError(errno.EIO, "Partage démonté")):
            r = svc.run_sync(self.b.db, self.b.photos, self.root, self.b.uuid, self.b.name)
        self.assertEqual(r.status, "erreur")
        self.assertIn("Partage démonté", r.message)
        self.assertEqual(open(path, "rb").read(), before)  # ancien fichier intact
        self.assertTrue(self.b.sync().file_written)  # passage suivant
        self.assertEqual(self.a.sync().updated, ["Biche"])

    def test_renommage_du_poste(self):
        self.new_vehicle(self.a)
        self.a.sync()
        self.a.name = "portable"
        self.a.sync()
        names = sorted(n for n in os.listdir(os.path.join(self.root, "garage")) if n.endswith(".json"))
        self.assertEqual(names, ["portable.json"])
        self.assertEqual(self.b.sync().remote_postes, ["portable"])

    def test_deux_postes_meme_nom(self):
        self.new_vehicle(self.a)
        self.a.sync()
        self.b.name = "inspiron"
        self.new_vehicle(self.b, "Titine")
        self.b.sync()
        names = sorted(n for n in os.listdir(os.path.join(self.root, "garage")) if n.endswith(".json"))
        self.assertEqual(names, ["inspiron-{}.json".format(self.b.uuid[:8]), "inspiron.json"])
        self.assertEqual(self.a.sync().created, ["Titine"])

    def test_rotation_des_sauvegardes(self):
        vu = self.shared()
        for i in range(11):
            self.a.add_plein(vu, 130000 + i)
            self.a.sync()
            self.b.sync()
        self.assertEqual(len(self.b.sync_backups()), 10)


class SettingsSyncTest(SyncTestCase):

    def test_derniere_synchro_enregistree(self):
        path = os.path.join(self.tmp, "a-settings.json")
        s = settings_store.load_settings(path)
        s["exchange_dir"] = self.root
        settings_store.save_settings(s, path)
        r = svc.run_sync_with_settings(self.a.db, self.a.photos, "test", path)
        self.assertEqual(r.status, "ok")
        self.assertEqual(settings_store.load_settings(path)["last_sync"], r.finished_at)
        s = settings_store.load_settings(path)
        s["exchange_dir"] = os.path.join(self.tmp, "absent")
        settings_store.save_settings(s, path)
        r2 = svc.run_sync_with_settings(self.a.db, self.a.photos, "test", path)
        self.assertEqual(r2.status, "indisponible")
        self.assertEqual(settings_store.load_settings(path)["last_sync"], r.finished_at)
