# -*- coding: utf-8 -*-
"""Photos nommées par contenu, préférences du poste, compatibilité Python ancienne."""

import ast
import glob
import json
import os
import shutil
import tempfile
import unittest
import uuid
from unittest import mock

import settings_store
import vehicle_photo_cleanup
from tests.support import ROOT, TempDbTestCase
from vehicle_photo_store import GARAGE_PHOTO_RE, store_vehicle_photo

# Le build High Sierra éventuel peut reposer sur un Python ancien.
OLDEST_PYTHON = (3, 8)


def _make_png(path, color):
    from PIL import Image
    Image.new("RGB", (8, 8), color).save(path, format="PNG")


class PhotoStoreTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="garage-photos-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.photos = os.path.join(self.tmp, "vehicle_photos")

    def test_nom_par_contenu_stable(self):
        a = os.path.join(self.tmp, "a.png")
        b = os.path.join(self.tmp, "b.jpg")
        _make_png(a, (255, 0, 0))
        from PIL import Image
        Image.new("RGB", (8, 8), (0, 0, 255)).save(b, format="JPEG")

        n1 = store_vehicle_photo(a, self.photos)
        n2 = store_vehicle_photo(a, self.photos)
        n3 = store_vehicle_photo(b, self.photos)
        self.assertEqual(n1, n2)
        self.assertNotEqual(n1, n3)
        for n in (n1, n3):
            self.assertTrue(GARAGE_PHOTO_RE.fullmatch(n), n)
            self.assertTrue(n.startswith("P"))
        self.assertEqual(sorted(os.listdir(self.photos)), sorted({n1, n3}))

    def test_format_refuse(self):
        bad = os.path.join(self.tmp, "x.gif")
        open(bad, "wb").close()
        with self.assertRaises(ValueError):
            store_vehicle_photo(bad, self.photos)

    def test_motif_de_nettoyage(self):
        for ok in ("V1.png", "V42.png", "P0123456789abcdef.png"):
            self.assertTrue(GARAGE_PHOTO_RE.fullmatch(ok), ok)
        for ko in ("logo.png", "P0123.png", "V1.jpg", "PABCDEF0123456789.png", ".photo-x.png"):
            self.assertFalse(GARAGE_PHOTO_RE.fullmatch(ko), ko)


class PhotoCleanupTest(TempDbTestCase):

    def test_orphelines_supprimees_photos_utilisees_conservees(self):
        import database
        import vehicle_repository
        database._ensure_schema()
        photos = os.path.join(self.tmpdir, "vehicle_photos")
        os.makedirs(photos)
        used_p, orphan_p = "P" + "a" * 16 + ".png", "P" + "b" * 16 + ".png"
        for name in (used_p, orphan_p, "V1.png", "V2.png", "perso.png"):
            open(os.path.join(photos, name), "wb").close()
        vehicle_repository.insert_vehicle("A", "", "", "", "", "", "", photo_file=used_p)
        vehicle_repository.insert_vehicle("B", "", "", "", "", "", "", photo_file="V1.png")

        with mock.patch.object(vehicle_photo_cleanup, "VEHICLE_PHOTOS_DIR", photos):
            vehicle_photo_cleanup.cleanup_orphan_vehicle_photos()
        self.assertEqual(sorted(os.listdir(photos)), sorted([used_p, "V1.png", "perso.png"]))


class SettingsStoreTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="garage-settings-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "garage-settings.json")

    def test_identite_creee_puis_stable(self):
        d1 = settings_store.load_settings(self.path)
        uuid.UUID(d1["poste_uuid"])
        self.assertTrue(d1["poste_name"])
        self.assertIsNone(d1["exchange_dir"])
        d2 = settings_store.load_settings(self.path)
        self.assertEqual(d1["poste_uuid"], d2["poste_uuid"])
        self.assertEqual(settings_store.get_poste_identity(self.path),
                         (d1["poste_uuid"], d1["poste_name"]))

    def test_reglages_conserves(self):
        d = settings_store.load_settings(self.path)
        d["poste_name"] = "macbook-nana"
        d["exchange_dir"] = "/Volumes/Synchro"
        settings_store.save_settings(d, self.path)
        again = settings_store.load_settings(self.path)
        self.assertEqual(again["poste_name"], "macbook-nana")
        self.assertEqual(again["exchange_dir"], "/Volumes/Synchro")
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_fichier_illisible_mis_de_cote(self):
        with open(self.path, "w") as f:
            f.write("{pas du json")
        d = settings_store.load_settings(self.path)
        uuid.UUID(d["poste_uuid"])
        with open(self.path) as f:
            self.assertEqual(json.load(f)["poste_uuid"], d["poste_uuid"])
        self.assertTrue(any(n.startswith("garage-settings.json.illisible-") for n in os.listdir(self.tmp)))

    def test_nom_par_defaut(self):
        with mock.patch("socket.gethostname", return_value="Linux-Inspiron-5520.local"):
            self.assertEqual(settings_store.default_poste_name(), "linux-inspiron-5520")
        with mock.patch("socket.gethostname", return_value="!!!"):
            self.assertEqual(settings_store.default_poste_name(), "poste")


class PythonCompatTest(unittest.TestCase):

    def test_syntaxe_compatible_python_ancien(self):
        files = glob.glob(os.path.join(ROOT, "*.py")) + glob.glob(os.path.join(ROOT, "tests", "*.py"))
        self.assertTrue(files)
        for path in files:
            with open(path, encoding="utf-8") as f:
                src = f.read()
            with self.subTest(fichier=os.path.basename(path)):
                ast.parse(src, filename=path, feature_version=OLDEST_PYTHON)
