#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Interface de la synchronisation multiposte.

- SyncController : synchro automatique en arrière-plan (thread), sans figer
  l'interface même si le partage réseau ne répond plus ;
  déclenchée au démarrage, toutes les 60 s, quelques secondes après une
  modification locale, et à la fermeture.
- SyncSettingsPanel : réglages (nom du poste, dossier d'échange, état).
- SyncIndicator : état discret dans la barre de navigation.
- ConflictDialog : résolution des conflits.
"""

from __future__ import annotations

import os
import sqlite3
import sys
import threading
from datetime import datetime, timezone

import settings_store
import sync_exchange as ex
import sync_service as svc
from sync_schema import set_local_poste_name

FIRST_SYNC_DELAY_MS = 1500
TICK_MS = 3000                 # surveillance des modifications locales
AFTER_CHANGE_DELAY_MS = 4000   # regroupe les saisies rapprochées
PERIODIC_MS = 60000
BUSY_RETRY_MS = 5000
POLL_MS = 200
CLOSE_TIMEOUT_S = 8.0


# ---------------------------------------------------------------- textes

def parse_utc(value):
    if not value:
        return None
    try:
        s = str(value).replace("Z", "+00:00")
        if "." in s:  # fromisoformat (Python 3.8) : 3 ou 6 décimales seulement
            head, rest = s.split(".", 1)
            frac, tz = rest[:-6], rest[-6:]
            s = "{}.{}{}".format(head, (frac + "000000")[:6], tz)
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def format_local_datetime(value) -> str:
    dt = parse_utc(value)
    if dt is None:
        return "date inconnue"
    return dt.astimezone().strftime("%d/%m/%Y à %H:%M")


def format_ago(value, now=None) -> str:
    dt = parse_utc(value)
    if dt is None:
        return "jamais"
    now = now or datetime.now(timezone.utc)
    seconds = max(0, int((now - dt).total_seconds()))
    if seconds < 60:
        return "à l'instant"
    if seconds < 3600:
        return "il y a {} min".format(seconds // 60)
    if seconds < 86400:
        return "il y a {} h".format(seconds // 3600)
    return "le " + format_local_datetime(value)


def plural(n: int, singular: str, plural_form: str) -> str:
    return "{} {}".format(n, singular if n == 1 else plural_form)


def default_exchange_suggestion() -> str:
    if sys.platform == "darwin" and os.path.isdir("/Volumes/Synchro"):
        return "/Volumes/Synchro"
    home_sync = os.path.expanduser("~/Synchro")
    return home_sync if os.path.isdir(home_sync) else os.path.expanduser("~")


def normalize_chosen_root(path: str) -> str:
    """Si l'utilisateur choisit le sous-dossier « garage » lui-même, on remonte d'un cran."""
    path = os.path.normpath(path)
    if os.path.basename(path) == ex.EXCHANGE_SUBDIR and os.path.isfile(os.path.join(path, ex.MARKER_NAME)):
        return os.path.dirname(path)
    return path


# ---------------------------------------------------------------- contrôleur

class SyncController:
    """Pilote la synchro. `app` fournit after/after_cancel et des points d'accroche :
    sync_is_busy(), refresh_after_sync(report), conflicts_appeared(n)."""

    def __init__(self, app, db_path: str, photos_dir: str, app_version: str = "",
                 settings_file: str | None = None):
        self.app = app
        self.db_path = db_path
        self.photos_dir = photos_dir
        self.app_version = app_version
        self.settings_file = settings_file
        self.settings = settings_store.load_settings(settings_file)
        self.lock = threading.Lock()          # synchro et résolution jamais en même temps
        self.listeners = []
        self.last_report = None
        self.running = False
        self.paused = False
        self.closing = False
        self._thread = None
        self._result = None
        self._rerun = False
        self._scheduled = None
        self._tick_job = None
        self._signature = None
        self._next_periodic = 0
        self._elapsed = 0
        self._conflict_count = 0

    # --- état
    @property
    def poste_name(self) -> str:
        return str(self.settings.get("poste_name") or "")

    @property
    def exchange_dir(self):
        return self.settings.get("exchange_dir")

    @property
    def configured(self) -> bool:
        return bool(self.exchange_dir)

    @property
    def conflict_count(self) -> int:
        return self._conflict_count

    def add_listener(self, fn) -> None:
        self.listeners.append(fn)

    def _notify(self) -> None:
        for fn in list(self.listeners):
            try:
                fn()
            except Exception:
                pass

    # --- démarrage et surveillance
    def start(self) -> None:
        self._signature = self._local_signature()
        self._conflict_count = self._count_conflicts()
        self.request_sync(FIRST_SYNC_DELAY_MS)
        self._next_periodic = PERIODIC_MS
        self._tick_job = self.app.after(TICK_MS, self._tick)
        self._notify()

    def _tick(self) -> None:
        self._tick_job = None
        if self.closing:
            return
        self._elapsed += TICK_MS
        sig = self._local_signature()
        if sig is not None and sig != self._signature:
            self._signature = sig
            self.request_sync(AFTER_CHANGE_DELAY_MS)
        elif self._elapsed >= self._next_periodic:
            self.request_sync(0)
        if self._elapsed >= self._next_periodic:
            self._next_periodic = self._elapsed + PERIODIC_MS
        self._notify()  # rafraîchit « il y a N min »
        self._tick_job = self.app.after(TICK_MS, self._tick)

    def _local_signature(self):
        """Empreinte légère de l'état local : change à chaque modification."""
        try:
            conn = sqlite3.connect(self.db_path, timeout=1)
            try:
                v = conn.execute("SELECT COALESCE(SUM(sync_version), 0), COUNT(*), "
                                 "COALESCE(MAX(updated_at), '') FROM vehicules").fetchone()
                t = conn.execute("SELECT COUNT(*) FROM sync_tombstones").fetchone()
                g = conn.execute("SELECT COALESCE(MAX(updated_at), ''), COUNT(*) FROM entretien_types "
                                 "WHERE owner_vehicle_id IS NULL").fetchone()
                return tuple(v) + tuple(t) + tuple(g)
            finally:
                conn.close()
        except sqlite3.Error:
            return None

    def _count_conflicts(self) -> int:
        try:
            conn = sqlite3.connect(self.db_path, timeout=1)
            try:
                return int(conn.execute("SELECT COUNT(*) FROM sync_conflicts").fetchone()[0])
            finally:
                conn.close()
        except sqlite3.Error:
            return self._conflict_count

    # --- lancement
    def request_sync(self, delay_ms: int = 0) -> None:
        if self.closing:
            return
        if self._scheduled is not None:
            try:
                self.app.after_cancel(self._scheduled)
            except Exception:
                pass
        self._scheduled = self.app.after(max(0, int(delay_ms)), self._launch)

    def _launch(self) -> None:
        self._scheduled = None
        if self.closing or self.paused or not self.configured:
            self._notify()
            return
        if self.running:
            self._rerun = True
            return
        if self.app.sync_is_busy():
            self.request_sync(BUSY_RETRY_MS)
            return
        self._start_thread()
        self.app.after(POLL_MS, self._poll)

    def _start_thread(self) -> None:
        self.running = True
        self._result = None
        root, uuid, name = self.exchange_dir, self.settings["poste_uuid"], self.poste_name

        def work():
            with self.lock:
                self._result = svc.run_sync(self.db_path, self.photos_dir, root, uuid, name, self.app_version)

        self._thread = threading.Thread(target=work, name="garage-synchro", daemon=True)
        self._thread.start()
        self._notify()

    def _poll(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            self.app.after(POLL_MS, self._poll)
            return
        self._finish()

    def _finish(self) -> None:
        report = self._result
        self.running = False
        self._thread = None
        if report is None:
            report = svc.SyncReport()
            report.status = "erreur"
            report.message = "La synchronisation s'est arrêtée de façon inattendue."
        self.last_report = report
        if report.status == "ok":
            self.settings["last_sync"] = report.finished_at
            self._save_settings()
        self._signature = self._local_signature()
        before = self._conflict_count
        self._conflict_count = len(report.conflicts) if report.status == "ok" else self._count_conflicts()
        if report.changed and not self.closing:
            try:
                self.app.refresh_after_sync(report)
            except Exception:
                pass
        self._notify()
        if self._conflict_count > before and not self.closing:
            try:
                self.app.conflicts_appeared(self._conflict_count)
            except Exception:
                pass
        if self._rerun and not self.closing:
            self._rerun = False
            self.request_sync(1000)

    # --- réglages
    def _save_settings(self) -> None:
        try:
            settings_store.save_settings(self.settings, self.settings_file)
        except OSError:
            pass

    def set_poste_name(self, name: str) -> str:
        name = (name or "").strip()
        if not name:
            raise ValueError("Veuillez saisir un nom de poste.")
        self.settings["poste_name"] = name
        self._save_settings()
        try:
            set_local_poste_name(self.db_path, name)
        except sqlite3.Error:
            pass
        self.request_sync(500)
        self._notify()
        return name

    def set_exchange_dir(self, root) -> None:
        self.settings["exchange_dir"] = root or None
        self._save_settings()
        if root:
            self.request_sync(300)
        self._notify()

    def pause(self) -> None:
        """Après un import zip : plus de synchro avant le redémarrage."""
        self.paused = True
        if self._scheduled is not None:
            try:
                self.app.after_cancel(self._scheduled)
            except Exception:
                pass
            self._scheduled = None
        self._notify()

    # --- conflits
    def list_conflicts(self) -> list:
        from sync_bundle import connect
        conn = connect(self.db_path)
        try:
            items = svc.list_conflicts(conn)
            for item in items:
                row = conn.execute("SELECT id FROM vehicules WHERE uuid=?", (item["uuid"],)).fetchone()
                item["local_counts"] = None if row is None else {
                    t: conn.execute("SELECT COUNT(*) FROM {} WHERE vehicule_id=?".format(t),
                                    (row["id"],)).fetchone()[0]
                    for t in ("pleins", "entretiens", "preconisations")}
            return items
        finally:
            conn.close()

    def resolve(self, conflict_id: int, choice: str):
        """Applique un choix ; refuse si une synchro est en cours (réessayer)."""
        if not self.lock.acquire(blocking=False):
            raise RuntimeError("Une synchronisation est en cours. Veuillez réessayer dans un instant.")
        try:
            backup = svc.resolve_conflict(self.db_path, self.photos_dir, self.exchange_dir, conflict_id, choice,
                                          self.poste_name)
        finally:
            self.lock.release()
        self._conflict_count = self._count_conflicts()
        self._signature = self._local_signature()
        self.request_sync(500)
        self._notify()
        return backup

    # --- fermeture
    def close(self, timeout: float = CLOSE_TIMEOUT_S) -> None:
        """Dernière synchro avant de quitter (attente bornée)."""
        if self._tick_job is not None:
            try:
                self.app.after_cancel(self._tick_job)
            except Exception:
                pass
            self._tick_job = None
        if self._scheduled is not None:
            try:
                self.app.after_cancel(self._scheduled)
            except Exception:
                pass
            self._scheduled = None
        self.closing = True
        if self.paused or not self.configured:
            return
        if self.running and self._thread is not None:
            self._thread.join(timeout)
            if self._thread.is_alive():
                return  # partage bloqué : on quitte sans attendre davantage
            self.running = False
            self._remember_last_sync()
        if not ex.is_available(self.exchange_dir):
            return
        self._start_thread()
        self._thread.join(timeout)
        if not self._thread.is_alive():
            self.running = False
            self._remember_last_sync()

    def _remember_last_sync(self) -> None:
        if self._result is not None and self._result.status == "ok":
            self.settings["last_sync"] = self._result.finished_at
            self._save_settings()

    # --- texte d'état
    def status_text(self) -> str:
        if not self.configured:
            return "Synchronisation non configurée."
        if self.paused:
            return "Synchronisation suspendue jusqu'au redémarrage de Garage."
        if self.running:
            return "Synchronisation en cours…"
        parts = []
        r = self.last_report
        if r is not None and r.status == "indisponible":
            parts.append("Dossier d'échange indisponible (partage non monté ou poste hors du réseau). "
                         "La synchronisation reprendra automatiquement.")
        elif r is not None and r.status == "erreur":
            parts.append(r.message or "La dernière synchronisation a échoué.")
        parts.append("Dernière synchronisation réussie : {}.".format(format_ago(self.settings.get("last_sync"))))
        if r is not None and r.deferred:
            parts.append("En attente de photo : {}.".format(", ".join(str(n) for n in r.deferred)))
        if r is not None and r.errors:
            parts.append("Anomalies : {}".format(" ; ".join(r.errors)))
        if self._conflict_count:
            parts.append("{} à résoudre.".format(plural(self._conflict_count, "conflit", "conflits")))
        return "\n".join(parts)

    def indicator_text(self) -> str:
        if not self.configured:
            return ""
        if self.paused:
            return "Synchro suspendue"
        if self._conflict_count:
            return "⚠ Synchro : {} à résoudre".format(plural(self._conflict_count, "conflit", "conflits"))
        if self.running:
            return "Synchro en cours…"
        r = self.last_report
        if r is not None and r.status == "indisponible":
            return "Synchro : dossier indisponible"
        if r is not None and r.status == "erreur":
            return "⚠ Synchro : erreur"
        return "Synchro : {}".format(format_ago(self.settings.get("last_sync")))


# ---------------------------------------------------------------- widgets Tk

def _tk():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    return tk, ttk, filedialog, messagebox


class SyncIndicator:
    """Libellé cliquable dans la barre de navigation (masqué si non configuré)."""

    def __init__(self, parent, controller: SyncController, on_click):
        tk, ttk, _f, _m = _tk()
        self.controller = controller
        self.label = ttk.Label(parent, text="", cursor="hand2")
        self.label.bind("<Button-1>", lambda _e: on_click())
        controller.add_listener(self.update)
        self.update()

    def grid(self, **kw):
        self.label.grid(**kw)

    def update(self) -> None:
        try:
            self.label.config(text=self.controller.indicator_text())
        except Exception:
            pass


class SyncSettingsPanel:
    """Section « Synchronisation entre postes » de Paramètres > Données."""

    def __init__(self, parent, controller: SyncController, open_conflicts):
        tk, ttk, _f, _m = _tk()
        self.controller = controller
        self.open_conflicts = open_conflicts
        self.frame = ttk.LabelFrame(parent, text="Synchronisation entre postes", padding=10)
        self.frame.columnconfigure(1, weight=1)

        ttk.Label(self.frame, text="Nom de ce poste :").grid(row=0, column=0, sticky="w", pady=3)
        self.name_var = tk.StringVar(value=controller.poste_name)
        ttk.Entry(self.frame, textvariable=self.name_var, width=28).grid(row=0, column=1, sticky="w", padx=(8, 0))
        ttk.Button(self.frame, text="Enregistrer le nom", command=self._save_name).grid(
            row=0, column=2, sticky="w", padx=(8, 0))

        ttk.Label(self.frame, text="Dossier d'échange :").grid(row=1, column=0, sticky="w", pady=3)
        self.dir_var = tk.StringVar()
        ttk.Entry(self.frame, textvariable=self.dir_var, state="readonly", width=48).grid(
            row=1, column=1, sticky="ew", padx=(8, 0))
        btns = ttk.Frame(self.frame)
        btns.grid(row=1, column=2, sticky="w", padx=(8, 0))
        ttk.Button(btns, text="Choisir…", command=self._choose_dir).grid(row=0, column=0)
        self.btn_disable = ttk.Button(btns, text="Ne plus synchroniser", command=self._disable)
        self.btn_disable.grid(row=0, column=1, padx=(6, 0))

        ttk.Label(self.frame, text="État :").grid(row=2, column=0, sticky="nw", pady=3)
        self.state_label = ttk.Label(self.frame, text="", wraplength=560, justify="left")
        self.state_label.grid(row=2, column=1, columnspan=2, sticky="w", padx=(8, 0), pady=3)

        actions = ttk.Frame(self.frame)
        actions.grid(row=3, column=0, columnspan=3, sticky="w", pady=(6, 0))
        self.btn_sync = ttk.Button(actions, text="Synchroniser maintenant",
                                   command=lambda: controller.request_sync(0))
        self.btn_sync.grid(row=0, column=0)
        self.btn_conflicts = ttk.Button(actions, text="Résoudre les conflits", command=open_conflicts)
        self.btn_conflicts.grid(row=0, column=1, padx=(8, 0))

        ttk.Label(
            self.frame, wraplength=720, justify="left",
            text=("Chaque poste écrit son propre fichier dans le sous-dossier « garage » du dossier "
                  "d'échange ; la base de données n'y est jamais copiée. Choisissez le même dossier "
                  "partagé sur chaque poste (par exemple ~/Synchro sous Linux, /Volumes/Synchro sur Mac). "
                  "N'utilisez pas l'import d'une sauvegarde pour synchroniser deux postes."),
        ).grid(row=4, column=0, columnspan=3, sticky="w", pady=(10, 0))

        controller.add_listener(self.update)
        self.update()

    def grid(self, **kw):
        self.frame.grid(**kw)

    def update(self) -> None:
        c = self.controller
        try:
            self.dir_var.set(c.exchange_dir or "(aucun)")
            self.state_label.config(text=c.status_text())
            self.btn_disable.config(state="normal" if c.configured else "disabled")
            self.btn_sync.config(state="normal" if c.configured and not c.paused and not c.running else "disabled")
            n = c.conflict_count
            self.btn_conflicts.config(text="Résoudre les conflits ({})".format(n) if n else "Résoudre les conflits",
                                      state="normal" if n else "disabled")
        except Exception:
            pass

    def _save_name(self) -> None:
        _tk_, _ttk, _f, messagebox = _tk()
        try:
            name = self.controller.set_poste_name(self.name_var.get())
        except ValueError as exc:
            messagebox.showerror("Nom du poste", str(exc), parent=self.frame)
            return
        self.name_var.set(name)
        messagebox.showinfo("Nom du poste", "Le nom de ce poste est enregistré : « {} ».".format(name),
                            parent=self.frame)

    def _choose_dir(self) -> None:
        _tk_, _ttk, filedialog, messagebox = _tk()
        initial = self.controller.exchange_dir or default_exchange_suggestion()
        path = filedialog.askdirectory(parent=self.frame, title="Choisir le dossier d'échange",
                                       initialdir=initial if os.path.isdir(initial) else os.path.expanduser("~"),
                                       mustexist=True)
        if not path:
            return
        root = normalize_chosen_root(path)
        if not ex.is_available(root):
            ok = messagebox.askyesno(
                "Activer la synchronisation",
                "Le dossier « {} » ne contient pas encore de données de synchronisation Garage.\n\n"
                "Un sous-dossier « garage » va y être créé. Si un autre poste utilise déjà la "
                "synchronisation, vérifiez que vous avez choisi le même dossier partagé que lui.\n\n"
                "Voulez-vous continuer ?".format(root),
                parent=self.frame)
            if not ok:
                return
            try:
                ex.activate(root)
            except OSError as exc:
                messagebox.showerror("Activer la synchronisation",
                                     "Impossible de préparer ce dossier.\n\nDétail : {}".format(exc),
                                     parent=self.frame)
                return
        self.controller.set_exchange_dir(root)

    def _disable(self) -> None:
        _tk_, _ttk, _f, messagebox = _tk()
        if messagebox.askyesno(
                "Ne plus synchroniser",
                "Garage ne synchronisera plus ce poste. Vos données restent sur ce poste et le dossier "
                "d'échange n'est pas modifié.\n\nVoulez-vous continuer ?", parent=self.frame):
            self.controller.set_exchange_dir(None)


# ---------------------------------------------------------------- conflits

def conflict_texts(item: dict) -> dict:
    """Titre, explication et libellés des boutons d'un conflit (vouvoiement)."""
    poste = item.get("remote_poste_name") or "l'autre poste"
    nom = item.get("local_nom") or item.get("remote_nom") or "Véhicule"

    def counts(c):
        if not c:
            return ""
        return " ({}, {})".format(plural(c.get("pleins", 0), "plein", "pleins"),
                                  plural(c.get("entretiens", 0), "entretien", "entretiens"))

    here = "Sur ce poste : modifié le {}{}.".format(format_local_datetime(item.get("local_updated_at")),
                                                   counts(item.get("local_counts")))
    there = "Sur « {} » : modifié le {}{}.".format(poste, format_local_datetime(item.get("remote_updated_at")),
                                                   counts(item.get("remote_counts")))
    kind = item.get("kind")
    if kind == svc.CONFLICT_DELETED_THERE:
        return {
            "short": "{} — supprimé sur « {} »".format(nom, poste),
            "title": "« {} » a été supprimé sur « {} »".format(nom, poste),
            "body": ("Ce véhicule a été supprimé sur « {} » le {}, mais il a été modifié sur ce poste "
                     "depuis la dernière synchronisation.\n\n{}").format(
                poste, format_local_datetime(item.get("remote_updated_at")), here),
            "buttons": {svc.CHOICE_LOCAL: "Conserver le véhicule", svc.CHOICE_REMOTE: "Accepter la suppression"},
            "confirm": {
                svc.CHOICE_LOCAL: "Le véhicule sera conservé et transmis de nouveau à « {} ».".format(poste),
                svc.CHOICE_REMOTE: ("Le véhicule sera supprimé de ce poste. Une sauvegarde complète de la base "
                                    "et une copie du véhicule seront faites auparavant (dossier backups)."),
            },
        }
    if kind == svc.CONFLICT_DELETED_HERE:
        return {
            "short": "{} — modifié sur « {} »".format(nom, poste),
            "title": "« {} » a été modifié sur « {} »".format(nom, poste),
            "body": ("Vous avez supprimé ce véhicule sur ce poste, mais il a été modifié sur « {} » "
                     "entre-temps.\n\n{}").format(poste, there),
            "buttons": {svc.CHOICE_LOCAL: "Maintenir la suppression",
                        svc.CHOICE_REMOTE: "Récupérer la version de « {} »".format(poste)},
            "confirm": {
                svc.CHOICE_LOCAL: "Le véhicule sera aussi supprimé sur « {} ».".format(poste),
                svc.CHOICE_REMOTE: ("Le véhicule sera recréé sur ce poste avec la version de « {} ». "
                                    "Une sauvegarde complète de la base sera faite auparavant.").format(poste),
            },
        }
    return {
        "short": "{} — modifié sur les deux postes".format(nom),
        "title": "« {} » a été modifié sur les deux postes".format(nom),
        "body": ("Depuis la dernière synchronisation, ce véhicule a été modifié sur ce poste et sur « {} ». "
                 "Aucune des deux versions n'a été écrasée.\n\n{}\n{}").format(poste, here, there),
        "buttons": {svc.CHOICE_LOCAL: "Garder la version de ce poste",
                    svc.CHOICE_REMOTE: "Prendre la version de « {} »".format(poste),
                    svc.CHOICE_BOTH: "Conserver les deux"},
        "confirm": {
            svc.CHOICE_LOCAL: ("La version de ce poste sera conservée et transmise à « {} ». Les modifications "
                               "faites sur « {} » pour ce véhicule seront abandonnées.").format(poste, poste),
            svc.CHOICE_REMOTE: ("La version de « {} » remplacera celle de ce poste. Une sauvegarde complète de "
                                "la base sera faite auparavant.").format(poste),
            svc.CHOICE_BOTH: ("La version de « {} » sera ajoutée comme un nouveau véhicule nommé « {} (copie {}) ». "
                              "Vous pourrez ensuite comparer les deux et supprimer celui qui ne sert plus.").format(
                poste, nom, poste),
        },
    }


class ConflictDialog:
    """Fenêtre de résolution des conflits."""

    def __init__(self, parent, controller: SyncController, on_resolved=None, confirm=None):
        tk, ttk, _f, messagebox = _tk()
        self.controller = controller
        self.on_resolved = on_resolved
        self.confirm = confirm or (lambda title, text: messagebox.askyesno(title, text, parent=self.win))
        self.items = []

        self.win = tk.Toplevel(parent)
        self.win.title("Conflits de synchronisation")
        self.win.transient(parent)
        self.win.geometry("900x420")
        self.win.columnconfigure(1, weight=1)
        self.win.rowconfigure(0, weight=1)

        self.listbox = tk.Listbox(self.win, width=38, exportselection=False)
        self.listbox.grid(row=0, column=0, sticky="nsw", padx=(10, 6), pady=10)
        self.listbox.bind("<<ListboxSelect>>", lambda _e: self._show())

        right = ttk.Frame(self.win, padding=(6, 10, 10, 10))
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        self.title_label = ttk.Label(right, text="", font=("TkDefaultFont", 12, "bold"), wraplength=480)
        self.title_label.grid(row=0, column=0, sticky="w")
        self.body_label = ttk.Label(right, text="", wraplength=480, justify="left")
        self.body_label.grid(row=1, column=0, sticky="nw", pady=(10, 10))
        self.buttons_frame = ttk.Frame(right)
        self.buttons_frame.grid(row=2, column=0, sticky="w")
        ttk.Button(right, text="Fermer", command=self.win.destroy).grid(row=3, column=0, sticky="e", pady=(20, 0))

        self.reload()
        try:
            self.win.grab_set()
        except Exception:
            pass

    def reload(self) -> None:
        self.items = self.controller.list_conflicts()
        self.listbox.delete(0, "end")
        for item in self.items:
            self.listbox.insert("end", conflict_texts(item)["short"])
        if self.items:
            self.listbox.selection_set(0)
        self._show()

    def _show(self) -> None:
        _tk_, ttk, _f, _m = _tk()
        for w in self.buttons_frame.winfo_children():
            w.destroy()
        sel = self.listbox.curselection()
        if not self.items or not sel:
            self.title_label.config(text="Aucun conflit à résoudre.")
            self.body_label.config(text="Les deux postes sont d'accord sur tous les véhicules.")
            return
        item = self.items[sel[0]]
        texts = conflict_texts(item)
        self.title_label.config(text=texts["title"])
        self.body_label.config(text=texts["body"])
        for col, choice in enumerate(svc.allowed_choices(item["kind"])):
            ttk.Button(self.buttons_frame, text=texts["buttons"][choice],
                       command=lambda c=choice, it=item: self.choose(it, c)).grid(row=0, column=col, padx=(0, 8))

    def choose(self, item: dict, choice: str) -> bool:
        _tk_, _ttk, _f, messagebox = _tk()
        texts = conflict_texts(item)
        if not self.confirm(texts["buttons"][choice], texts["confirm"][choice] + "\n\nVoulez-vous continuer ?"):
            return False
        try:
            self.controller.resolve(item["id"], choice)
        except (RuntimeError, ValueError, OSError) as exc:
            messagebox.showerror("Conflit de synchronisation", str(exc), parent=self.win)
            return False
        if self.on_resolved:
            self.on_resolved()
        self.reload()
        return True
