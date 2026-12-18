# -*- coding: utf-8 -*-
"""Pilotage de la synchro (minuteries, thread) et interface."""

import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import settings_store
import sync_exchange as ex
import sync_service as svc
import sync_ui
from tests.test_sync_service import Poste


class FakeApp:
    """Horloge simulée à la place de Tk (after / after_cancel)."""

    def __init__(self):
        self.now = 0
        self.jobs = {}
        self.next_id = 0
        self.busy = False
        self.refreshed = []
        self.conflicts_seen = []

    def after(self, ms, fn):
        self.next_id += 1
        self.jobs[self.next_id] = (self.now + ms, fn)
        return self.next_id

    def after_cancel(self, job):
        self.jobs.pop(job, None)

    def advance(self, ms, controller=None):
        end = self.now + ms
        while True:
            due = sorted((t, i) for i, (t, _f) in self.jobs.items() if t <= end)
            if not due:
                break
            t, i = due[0]
            _t, fn = self.jobs.pop(i)
            self.now = t
            if controller is not None and controller._thread is not None:
                controller._thread.join(10)
            fn()
        self.now = end

    def sync_is_busy(self):
        return self.busy

    def refresh_after_sync(self, report):
        self.refreshed.append(report)

    def conflicts_appeared(self, n):
        self.conflicts_seen.append(n)


class ControllerTestCase(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="garage-ui-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "Synchro")
        os.makedirs(self.root)
        ex.activate(self.root)
        self.a = Poste(self.tmp, "inspiron", self.root)
        self.b = Poste(self.tmp, "macbook-nana", self.root)

    def controller(self, poste, configured=True):
        path = os.path.join(poste.dir, "garage-settings.json")
        s = settings_store.load_settings(path)
        s.update(poste_uuid=poste.uuid, poste_name=poste.name, exchange_dir=self.root if configured else None)
        settings_store.save_settings(s, path)
        app = FakeApp()
        c = sync_ui.SyncController(app, poste.db, poste.photos, "test", path)
        return app, c

    def run_until_idle(self, app, c, ms):
        app.advance(ms, c)
        if c._thread is not None:
            c._thread.join(10)
            app.advance(sync_ui.POLL_MS, c)


class ControllerTest(ControllerTestCase):

    def test_premiere_synchro_au_demarrage(self):
        app, c = self.controller(self.a)
        c.start()
        self.assertEqual(c.last_report, None)
        self.run_until_idle(app, c, sync_ui.FIRST_SYNC_DELAY_MS)
        self.assertEqual(c.last_report.status, "ok")
        self.assertTrue(c.settings["last_sync"])
        self.assertEqual(settings_store.load_settings(c.settings_file)["last_sync"], c.settings["last_sync"])
        self.assertTrue(os.path.isfile(os.path.join(self.root, "garage", "inspiron.json")))

    def test_non_configure_ne_fait_rien(self):
        app, c = self.controller(self.a, configured=False)
        c.start()
        self.run_until_idle(app, c, sync_ui.PERIODIC_MS * 2)
        self.assertIsNone(c.last_report)
        self.assertEqual(c.indicator_text(), "")
        self.assertFalse(os.path.exists(os.path.join(self.root, "garage", "inspiron.json")))

    def test_modification_locale_declenche_une_synchro(self):
        app, c = self.controller(self.a)
        c.start()
        self.run_until_idle(app, c, sync_ui.FIRST_SYNC_DELAY_MS)
        first = c.last_report
        vu = None
        from tests.test_sync_service import SyncTestCase
        vu = SyncTestCase.new_vehicle(self, self.a)
        self.run_until_idle(app, c, sync_ui.TICK_MS)  # modification repérée au prochain contrôle
        self.assertIs(c.last_report, first)  # pas encore : délai de regroupement
        self.run_until_idle(app, c, sync_ui.AFTER_CHANGE_DELAY_MS)
        self.assertIsNot(c.last_report, first)
        self.assertTrue(c.last_report.file_written)
        self.assertTrue(vu)

    def test_synchro_periodique_recoit_les_modifications(self):
        from tests.test_sync_service import SyncTestCase
        SyncTestCase.new_vehicle(self, self.a, "Biche")
        self.a.sync()
        app, c = self.controller(self.b)
        c.start()
        self.run_until_idle(app, c, sync_ui.FIRST_SYNC_DELAY_MS)
        self.assertEqual(app.refreshed[-1].created, ["Biche"])
        vu = self.a.q("SELECT uuid FROM vehicules")[0][0]
        self.a.add_plein(vu, 130000)
        self.a.sync()
        self.run_until_idle(app, c, sync_ui.PERIODIC_MS + sync_ui.TICK_MS)
        self.assertEqual(app.refreshed[-1].updated, ["Biche"])
        self.assertEqual(app.refreshed[-1].changed_uuids, [vu])

    def test_saisie_en_cours_reporte_la_synchro(self):
        app, c = self.controller(self.a)
        app.busy = True
        c.start()
        self.run_until_idle(app, c, sync_ui.FIRST_SYNC_DELAY_MS + sync_ui.BUSY_RETRY_MS * 2)
        self.assertIsNone(c.last_report)
        app.busy = False
        self.run_until_idle(app, c, sync_ui.BUSY_RETRY_MS)
        self.assertEqual(c.last_report.status, "ok")

    def test_dossier_indisponible(self):
        app, c = self.controller(self.a)
        c.settings["exchange_dir"] = os.path.join(self.tmp, "Volumes", "Synchro")
        c.start()
        self.run_until_idle(app, c, sync_ui.FIRST_SYNC_DELAY_MS)
        self.assertEqual(c.last_report.status, "indisponible")
        self.assertEqual(c.indicator_text(), "Synchro : dossier indisponible")
        self.assertIn("reprendra automatiquement", c.status_text())
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "Volumes")))

    def test_pause_apres_import(self):
        app, c = self.controller(self.a)
        c.start()
        c.pause()
        self.run_until_idle(app, c, sync_ui.PERIODIC_MS * 2)
        self.assertIsNone(c.last_report)
        self.assertEqual(c.indicator_text(), "Synchro suspendue")

    def test_fermeture_fait_une_derniere_synchro(self):
        app, c = self.controller(self.a)
        c.start()
        from tests.test_sync_service import SyncTestCase
        SyncTestCase.new_vehicle(self, self.a)
        c.close()
        self.assertTrue(os.path.isfile(os.path.join(self.root, "garage", "inspiron.json")))
        self.assertTrue(c.settings["last_sync"])
        self.assertEqual(app.jobs, {})  # plus aucune minuterie

    def test_conflit_signale_et_resolu(self):
        from tests.test_sync_service import SyncTestCase
        vu = SyncTestCase.new_vehicle(self, self.a)
        for p in (self.a, self.b, self.a):
            p.sync()
        self.a.add_plein(vu, 121000)
        self.b.add_plein(vu, 122000)
        self.a.sync()
        app, c = self.controller(self.b)
        c.start()
        self.run_until_idle(app, c, sync_ui.FIRST_SYNC_DELAY_MS)
        self.assertEqual(app.conflicts_seen, [1])
        self.assertEqual(c.conflict_count, 1)
        self.assertIn("1 conflit", c.indicator_text())
        items = c.list_conflicts()
        self.assertEqual(items[0]["local_counts"]["pleins"], 2)
        texts = sync_ui.conflict_texts(items[0])
        self.assertIn("modifié sur les deux postes", texts["title"])
        self.assertIn("inspiron", texts["buttons"][svc.CHOICE_REMOTE])
        # Pendant une synchro, la résolution est refusée.
        c.lock.acquire()
        with self.assertRaises(RuntimeError):
            c.resolve(items[0]["id"], svc.CHOICE_LOCAL)
        c.lock.release()
        c.resolve(items[0]["id"], svc.CHOICE_LOCAL)
        self.assertEqual(c.conflict_count, 0)
        self.run_until_idle(app, c, 1000)
        self.assertEqual(self.a.sync().updated, ["Biche"])
        self.assertEqual(app.conflicts_seen, [1])

    def test_renommer_le_poste(self):
        app, c = self.controller(self.a)
        with self.assertRaises(ValueError):
            c.set_poste_name("   ")
        c.set_poste_name("Portable Klm")
        self.assertEqual(settings_store.load_settings(c.settings_file)["poste_name"], "Portable Klm")
        self.assertEqual(self.a.q("SELECT value FROM sync_local WHERE key='poste_name'")[0][0], "Portable Klm")
        self.run_until_idle(app, c, 1000)
        self.assertTrue(os.path.isfile(os.path.join(self.root, "garage", "portable-klm.json")))


class TextsTest(unittest.TestCase):

    def test_dates(self):
        now = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
        iso = lambda d: d.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        self.assertEqual(sync_ui.format_ago(None), "jamais")
        self.assertEqual(sync_ui.format_ago(iso(now - timedelta(seconds=20)), now), "à l'instant")
        self.assertEqual(sync_ui.format_ago(iso(now - timedelta(minutes=5)), now), "il y a 5 min")
        self.assertEqual(sync_ui.format_ago(iso(now - timedelta(hours=3)), now), "il y a 3 h")
        self.assertTrue(sync_ui.format_ago("2026-12-01T08:28:01.717Z", now).startswith("le 01/12/2026"))
        self.assertIsNotNone(sync_ui.parse_utc("2026-12-18T08:28:01.717Z"))
        self.assertIsNotNone(sync_ui.parse_utc("2026-12-18T08:28:01.717123Z"))
        self.assertIsNone(sync_ui.parse_utc("n'importe quoi"))

    def test_textes_au_vouvoiement(self):
        base = {"remote_poste_name": "inspiron", "local_nom": "Biche", "remote_nom": "Biche",
                "local_updated_at": None, "remote_updated_at": None,
                "local_counts": {"pleins": 1, "entretiens": 2}, "remote_counts": {"pleins": 3, "entretiens": 1}}
        for kind in (svc.CONFLICT_BOTH_MODIFIED, svc.CONFLICT_DELETED_HERE, svc.CONFLICT_DELETED_THERE):
            texts = sync_ui.conflict_texts(dict(base, kind=kind))
            blob = " ".join([texts["title"], texts["body"]] + list(texts["buttons"].values())
                            + list(texts["confirm"].values())).lower()
            for tu in (" tu ", " ton ", " ta ", " tes ", " toi "):
                self.assertNotIn(tu, " " + blob + " ")
            self.assertEqual(set(texts["buttons"]), set(svc.allowed_choices(kind)))

    def test_dossier_garage_choisi_par_erreur(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        ex.activate(tmp)
        self.assertEqual(sync_ui.normalize_chosen_root(os.path.join(tmp, "garage")), os.path.normpath(tmp))
        self.assertEqual(sync_ui.normalize_chosen_root(tmp), os.path.normpath(tmp))


def _display_available():
    if os.environ.get("GARAGE_TESTS_NO_GUI"):  # ex. tests lancés par SSH sur un Mac
        return False
    if not os.environ.get("DISPLAY") and not os.sys.platform.startswith(("win", "darwin")):
        return False
    try:
        import tkinter as tk
        r = tk.Tk()
        r.destroy()
        return True
    except Exception:
        return False


@unittest.skipUnless(_display_available(), "pas d'affichage disponible")
class GuiSmokeTest(ControllerTestCase):
    """Construit la vraie fenêtre sur des données de test et exerce la synchro."""

    def test_fenetre_complete(self):
        import database
        import garage
        from tests.test_sync_service import SyncTestCase
        vu = SyncTestCase.new_vehicle(self, self.a)
        for p in (self.a, self.b, self.a):
            p.sync()
        self.a.add_plein(vu, 121000)
        self.b.add_plein(vu, 122000)
        self.a.sync()
        settings_path = os.path.join(self.b.dir, "garage-settings.json")
        s = settings_store.load_settings(settings_path)
        s.update(poste_uuid=self.b.uuid, poste_name=self.b.name, exchange_dir=self.root)
        settings_store.save_settings(s, settings_path)

        patches = [mock.patch.object(garage, "DB_FILE", self.b.db),
                   mock.patch.object(database, "DB_FILE", self.b.db),
                   mock.patch.object(garage, "VEHICLE_PHOTOS_DIR", self.b.photos),
                   mock.patch.object(settings_store, "settings_path", return_value=settings_path),
                   mock.patch.object(garage.messagebox, "askyesno", return_value=False),
                   mock.patch.object(garage.messagebox, "showinfo"),
                   mock.patch.object(garage.messagebox, "showerror")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

        app = garage.GarageApp()
        try:
            app.update()
            self.assertEqual(app.sync.poste_name, "macbook-nana")
            self.assertTrue(app.sync_panel.frame.winfo_exists())
            app.sync.request_sync(0)
            for _ in range(200):
                app.update()
                if app.sync.last_report is not None and not app.sync.running:
                    break
                app.after(20)
            self.assertEqual(app.sync.last_report.status, "ok")
            self.assertEqual(app.sync.conflict_count, 1)
            self.assertIn("1 conflit", app.sync_indicator.label.cget("text"))

            dlg = sync_ui.ConflictDialog(app, app.sync, on_resolved=app._on_conflict_resolved,
                                         confirm=lambda *_a: True)
            app.update()
            self.assertEqual(len(dlg.items), 1)
            self.assertTrue(dlg.choose(dlg.items[0], svc.CHOICE_BOTH))
            self.assertEqual(dlg.items, [])
            dlg.win.destroy()
            self.assertEqual(sorted(app.veh_vehicle_cb["values"]),
                             sorted(["Biche — Citroën C3", "Biche (copie inspiron) — Citroën C3"]))
            app._on_close()
        finally:
            try:
                app.destroy()
            except Exception:
                pass
        self.assertEqual(self.a.sync().created, ["Biche (copie inspiron)"])
