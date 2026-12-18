# -*- coding: utf-8 -*-
"""Migration automatique du schéma (v1) avec sauvegarde préalable."""

import os
import sqlite3
import uuid
from unittest import mock

import database
import db_backup
import sync_schema
from sync_schema import MigrationError
from tests.support import TempDbTestCase

DATA_TABLES = ("vehicules", "pleins", "entretien_types", "vehicule_entretien_types",
               "entretiens", "preconisations")


class MigrationTest(TempDbTestCase):

    def _fill_old_db(self):
        """Données au schéma v5.0.0 (avant migration, sans triggers)."""
        conn = self.connect()
        cur = conn.cursor()
        cur.execute("INSERT INTO vehicules(nom, marque, immatriculation, photo_file) "
                    "VALUES ('Clio', 'Renault', 'AA-123-AA', 'V1.png')")
        v1 = cur.lastrowid
        cur.execute("INSERT INTO vehicules(nom, marque) VALUES ('Zoé', 'Renault')")
        v2 = cur.lastrowid
        for i in range(5):
            cur.execute("INSERT INTO pleins(vehicule_id, date_iso, km, litres, prix_litre, total) "
                        "VALUES (?, ?, ?, 40.5, 1.789, 72.45)", (v1, "2026-0{}-01".format(i + 1), 1000 * i))
        cur.execute("INSERT INTO entretien_types(nom, owner_vehicle_id, period_km) VALUES ('Vidange', NULL, 15000)")
        tg = cur.lastrowid
        cur.execute("INSERT INTO entretien_types(nom, owner_vehicle_id) VALUES ('Courroie', ?)", (v1,))
        tp = cur.lastrowid
        cur.execute("INSERT INTO vehicule_entretien_types(vehicule_id, type_id) VALUES (?, ?)", (v1, tg))
        cur.execute("INSERT INTO vehicule_entretien_types(vehicule_id, type_id) VALUES (?, ?)", (v1, tp))
        cur.execute("INSERT INTO vehicule_entretien_types(vehicule_id, type_id) VALUES (?, ?)", (v2, tg))
        cur.execute("INSERT INTO entretiens(vehicule_id, type_id, intervention, date_iso, km, cout) "
                    "VALUES (?, ?, 'Vidange', '2026-03-01', 3000, 89.9)", (v1, tg))
        cur.execute("INSERT INTO preconisations(vehicule_id, texte) VALUES (?, 'Huile 5W30')", (v2,))
        conn.commit()
        conn.close()

    def _dump(self, path=None):
        conn = sqlite3.connect(path or self.db_path)
        try:
            out = {}
            for t in DATA_TABLES:
                cols = [r[1] for r in conn.execute("PRAGMA table_info({})".format(t))]
                keep = [c for c in cols if c not in ("uuid", "sync_version", "updated_at",
                                                    "updated_by", "sync_base_hash", "sync_rev",
                                                    "sync_rev_hash", "sync_history")]
                if not keep:
                    continue
                out[t] = conn.execute("SELECT {} FROM {} ORDER BY 1, 2".format(
                    ", ".join(keep), t)).fetchall()
            return out
        finally:
            conn.close()

    def _user_version(self):
        return self.query("PRAGMA user_version")[0][0]

    def test_migration_conserve_les_donnees_et_sauvegarde(self):
        self._fill_old_db()
        before = self._dump()
        self.assertEqual(self._user_version(), 0)

        database._ensure_schema()

        self.assertEqual(self._user_version(), sync_schema.SCHEMA_VERSION)
        self.assertEqual(self._dump(), before)

        backups = self.backups()
        self.assertEqual(len(backups), 1)
        self.assertTrue(backups[0].startswith(
            "garage-avant-migration-v{}-".format(sync_schema.SCHEMA_VERSION)))
        backup_path = os.path.join(self.tmpdir, "backups", backups[0])
        self.assertEqual(self._dump(backup_path), before)
        conn = sqlite3.connect(backup_path)
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 0)
        conn.close()

        rows = self.query("SELECT uuid, sync_version, updated_at, updated_by FROM vehicules")
        uuids = [r["uuid"] for r in rows]
        self.assertEqual(len(set(uuids)), 2)
        for r in rows:
            uuid.UUID(r["uuid"])
            self.assertEqual(r["sync_version"], 0)
            self.assertTrue(r["updated_at"])
            self.assertTrue(r["updated_by"])
        poste = self.query("SELECT value FROM sync_local WHERE key='poste_name'")
        self.assertEqual(len(poste), 1)
        for t in ("sync_tombstones", "sync_conflicts", "sync_suspend"):
            self.assertEqual(self.query("SELECT COUNT(*) FROM {}".format(t))[0][0], 0)

    def test_migration_idempotente(self):
        self._fill_old_db()
        database._ensure_schema()
        first = [tuple(r) for r in self.query(
            "SELECT id, uuid, sync_version, updated_at FROM vehicules ORDER BY id")]
        database._ensure_schema()
        database._ensure_schema()
        again = [tuple(r) for r in self.query(
            "SELECT id, uuid, sync_version, updated_at FROM vehicules ORDER BY id")]
        self.assertEqual(first, again)
        self.assertEqual(len(self.backups()), 1)

    def test_base_vide_sans_sauvegarde(self):
        database._ensure_schema()
        self.assertEqual(self._user_version(), sync_schema.SCHEMA_VERSION)
        self.assertEqual(self.backups(), [])

    def test_echec_de_sauvegarde_bloque_la_migration(self):
        self._fill_old_db()
        before = self._dump()
        with open(os.path.join(self.tmpdir, "backups"), "w") as f:
            f.write("ceci n'est pas un dossier")
        with self.assertRaises(MigrationError):
            database._ensure_schema()
        self.assertEqual(self._user_version(), 0)
        cols = {r[1] for r in self.query("PRAGMA table_info(vehicules)")}
        self.assertNotIn("uuid", cols)
        self.assertEqual(self._dump(), before)

    def test_echec_en_cours_de_migration_annule_tout(self):
        self._fill_old_db()
        before = self._dump()
        with mock.patch.object(sync_schema, "_install_triggers", side_effect=RuntimeError("panne")):
            with self.assertRaises(MigrationError):
                database._ensure_schema()
        self.assertEqual(self._user_version(), 0)
        cols = {r[1] for r in self.query("PRAGMA table_info(vehicules)")}
        self.assertNotIn("uuid", cols)
        tables = {r[0] for r in self.query("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn("sync_tombstones", tables)
        self.assertEqual(self._dump(), before)
        self.assertEqual(len(self.backups()), 1)  # la sauvegarde, elle, est conservée

        database._ensure_schema()  # le démarrage suivant réussit
        self.assertEqual(self._user_version(), sync_schema.SCHEMA_VERSION)
        self.assertEqual(self._dump(), before)

    def test_passage_v3_vers_v4(self):
        """Une base 5.1.x (schéma v3) reçoit les colonnes de révision sans autre changement."""
        self._fill_old_db()
        database._ensure_schema()
        conn = self.connect()
        conn.executescript("""
            DROP TRIGGER trg_sync_vehicules_del;
            ALTER TABLE vehicules DROP COLUMN sync_rev;
            ALTER TABLE vehicules DROP COLUMN sync_rev_hash;
            ALTER TABLE vehicules DROP COLUMN sync_history;
            ALTER TABLE sync_tombstones DROP COLUMN rev;
            ALTER TABLE sync_tombstones DROP COLUMN history;
            PRAGMA user_version = 3;
        """)
        conn.close()
        before = self._dump()
        before_v = [tuple(r) for r in self.query("SELECT id, sync_version, updated_at, sync_base_hash FROM vehicules")]

        database._ensure_schema()

        self.assertEqual(self._user_version(), 4)
        self.assertEqual(self._dump(), before)
        self.assertEqual([tuple(r) for r in self.query(
            "SELECT id, sync_version, updated_at, sync_base_hash FROM vehicules")], before_v)
        self.assertTrue(any(n.startswith("garage-avant-migration-v4-") for n in self.backups()))
        # Le trigger de suppression note la révision de l'état supprimé.
        conn = self.connect()
        conn.execute("UPDATE vehicules SET sync_rev='0123456789abcdef', sync_history='fedcba9876543210' WHERE id=1")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("DELETE FROM vehicules WHERE id=1")
        conn.commit()
        conn.close()
        rev, hist = self.query("SELECT rev, history FROM sync_tombstones")[0]
        self.assertRegex(rev, r"^[0-9a-f]{16}$")
        self.assertEqual(hist, "fedcba9876543210 0123456789abcdef")

    def test_passage_v1_vers_v2_sans_fausse_modification(self):
        """Une base 5.1.0 (schéma v1, triggers v1) passe en v2 sans rien marquer comme modifié."""
        self._fill_old_db()
        database._ensure_schema()
        conn = self.connect()
        conn.executescript("""
            DROP TRIGGER trg_sync_entretien_types_uuid;
            DROP TRIGGER trg_sync_entretien_types_upd;
            DROP INDEX idx_entretien_types_uuid;
            ALTER TABLE entretien_types DROP COLUMN uuid;
            CREATE TRIGGER trg_sync_entretien_types_upd AFTER UPDATE ON entretien_types
              WHEN NOT EXISTS (SELECT 1 FROM sync_suspend) AND OLD.updated_at IS NEW.updated_at
              BEGIN UPDATE entretien_types SET updated_at = 'MODIFIE' WHERE id = NEW.id;
                    UPDATE vehicules SET sync_version = sync_version + 1; END;
            PRAGMA user_version = 1;
        """)
        conn.close()
        before_v = [tuple(r) for r in self.query("SELECT id, sync_version, updated_at FROM vehicules")]
        before_t = [tuple(r) for r in self.query("SELECT id, updated_at FROM entretien_types")]

        database._ensure_schema()

        self.assertEqual(self._user_version(), sync_schema.SCHEMA_VERSION)
        self.assertEqual([tuple(r) for r in self.query("SELECT id, sync_version, updated_at FROM vehicules")],
                         before_v)
        self.assertEqual([tuple(r) for r in self.query("SELECT id, updated_at FROM entretien_types")], before_t)
        uuids = [r[0] for r in self.query("SELECT uuid FROM entretien_types")]
        self.assertTrue(all(uuids))
        self.assertEqual(len(set(uuids)), len(uuids))
        self.assertTrue(any(n.startswith("garage-avant-migration-v{}-".format(sync_schema.SCHEMA_VERSION))
                            for n in self.backups()))

    def test_nouveau_type_recoit_un_uuid(self):
        database._ensure_schema()
        self.execute("INSERT INTO entretien_types(nom) VALUES ('Pneus')")
        self.assertEqual(len(self.query("SELECT uuid FROM entretien_types")[0][0]), 36)

    def test_vehicule_reste_sans_uuid_est_corrige_au_demarrage(self):
        database._ensure_schema()
        self.execute("INSERT INTO vehicules(nom) VALUES ('X')")
        self.execute("UPDATE vehicules SET uuid = NULL")
        database._ensure_schema()
        self.assertIsNotNone(self.query("SELECT uuid FROM vehicules")[0]["uuid"])

    def test_suspension_oubliee_est_levee_au_demarrage(self):
        database._ensure_schema()
        self.execute("INSERT INTO sync_suspend(x) VALUES (1)")
        database._ensure_schema()
        self.assertEqual(self.query("SELECT COUNT(*) FROM sync_suspend")[0][0], 0)


class BackupRotationTest(TempDbTestCase):

    def test_conserve_les_dix_dernieres(self):
        conn = sqlite3.connect(self.db_path)
        try:
            paths = [db_backup.backup_database(conn, self.db_path, "essai") for _ in range(12)]
        finally:
            conn.close()
        remaining = self.backups()
        self.assertEqual(len(remaining), 10)
        self.assertEqual(sorted(remaining), sorted(os.path.basename(p) for p in paths[2:]))

    def test_autres_prefixes_non_touches(self):
        conn = sqlite3.connect(self.db_path)
        try:
            db_backup.backup_database(conn, self.db_path, "autre")
            for _ in range(11):
                db_backup.backup_database(conn, self.db_path, "essai")
        finally:
            conn.close()
        names = self.backups()
        self.assertEqual(len([n for n in names if n.startswith("autre-")]), 1)
        self.assertEqual(len([n for n in names if n.startswith("essai-")]), 10)
