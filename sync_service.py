#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Orchestration de la synchronisation multiposte.

Un passage de synchro :
1. lit les fichiers des autres postes (dossier absent : rien n'est fait) ;
2. décide, véhicule par véhicule, d'après les révisions (jamais l'heure) :
   - même révision                       → rien (mémorise l'état commun) ;
   - la version reçue descend de la nôtre → remplacement en bloc ;
   - la nôtre descend de la version reçue → rien (l'autre poste est en retard) ;
   - aucune ne descend de l'autre        → conflit enregistré, rien n'est
     écrasé (sauf contenus identiques : la plus grande révision est adoptée) ;
   - supprimé de l'autre côté            → suppression (copie du véhicule
     gardée dans backups/suppressions), ou conflit si modifié ici ;
   Ce fonctionnement vaut pour deux postes ou davantage.
3. sauvegarde complète de la base avant toute modification réelle
   (10 dernières conservées), puis applique tout en transaction ;
4. réécrit le fichier de ce poste (uniquement s'il a changé) et publie les
   photos manquantes.

Les conflits sont résolus ensuite par l'utilisateur (resolve_conflict).
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from datetime import datetime

import sync_exchange as ex
from db_backup import backup_database, backups_dir_for
from sync_bundle import (BundleError, apply_vehicle_record, clone_record_as_new_vehicle, connect,
                         export_all_vehicle_records, export_global_types, export_tombstones,
                         export_vehicle_record, history_text, merge_global_types, merge_history, new_rev,
                         parse_history, photo_id_for, record_revision, refresh_revisions, set_base_hash,
                         set_revision, sync_transaction, tombstone_revision, validate_record, vehicle_hash)

SYNC_BACKUP_PREFIX = "garage-avant-synchro"

# Types de conflit
CONFLICT_BOTH_MODIFIED = "modifie"          # modifié ici et sur l'autre poste
CONFLICT_DELETED_HERE = "supprime_ici"      # supprimé ici, modifié sur l'autre poste
CONFLICT_DELETED_THERE = "supprime_la_bas"  # supprimé sur l'autre poste, modifié ici

CHOICE_LOCAL = "local"
CHOICE_REMOTE = "remote"
CHOICE_BOTH = "both"


class SyncReport:
    """Résultat d'un passage, destiné à l'interface."""

    def __init__(self):
        self.status = "ok"          # ok | indisponible | erreur
        self.message = ""
        self.created = []           # noms des véhicules reçus (nouveaux)
        self.updated = []           # noms des véhicules remplacés
        self.deleted = []           # noms des véhicules supprimés
        self.changed_uuids = []     # UUID des véhicules créés, remplacés ou supprimés
        self.deferred = []          # en attente (photo pas encore arrivée)
        self.conflicts = []         # conflits en attente (voir list_conflicts)
        self.errors = []            # anomalies non bloquantes
        self.remote_postes = []     # noms des autres postes lus
        self.backup_path = None
        self.file_written = False
        self.finished_at = None

    @property
    def changed(self) -> bool:
        return bool(self.created or self.updated or self.deleted)

    def __repr__(self):
        return "SyncReport({})".format(self.__dict__)


def _now() -> str:
    return ex.utc_now()


def tombstone_marker(tomb) -> str:
    """Repère commun aux deux postes d'une suppression donnée."""
    return "suppression:{}:{}".format(tomb.get("deleted_at") or "", tomb.get("deleted_by") or "")


# ---------------------------------------------------------------- état local

def _local_state(conn: sqlite3.Connection, photos_dir: str) -> dict:
    out = {}
    for r in conn.execute("SELECT id, uuid, nom, sync_base_hash, sync_version, photo_file, "
                          "sync_rev, sync_history FROM vehicules"):
        out[r["uuid"]] = {
            "id": int(r["id"]), "nom": r["nom"], "base": r["sync_base_hash"],
            "version": int(r["sync_version"] or 0), "photo_file": r["photo_file"],
            "hash": vehicle_hash(conn, r["id"], photos_dir),
            "rev": r["sync_rev"], "history": parse_history(r["sync_history"]),
        }
    return out


def _local_tombstones(conn: sqlite3.Connection) -> dict:
    out = {}
    for r in conn.execute("SELECT * FROM sync_tombstones"):
        t = dict(r)
        t["rev"], t["history"] = tombstone_revision(t)
        out[r["uuid"]] = t
    return out


def _stored_conflicts(conn: sqlite3.Connection) -> dict:
    return {(r["uuid"], r["remote_poste_uuid"]): r for r in conn.execute("SELECT * FROM sync_conflicts")}


# ---------------------------------------------------------------- décision

def plan_remote(conn: sqlite3.Connection, remote: dict, photos_dir: str) -> list:
    """Actions à mener pour le fichier d'un autre poste (aucune écriture)."""
    local = _local_state(conn, photos_dir)
    tombs = _local_tombstones(conn)
    stored = _stored_conflicts(conn)
    poste = remote["poste_uuid"]
    actions = []

    def conflict(uuid, kind, payload, nom):
        prev = stored.get((uuid, poste))
        if prev is None or prev["remote_json"] != json.dumps(payload, sort_keys=True) or prev["kind"] != kind:
            actions.append(("conflict", uuid, kind, payload, nom))

    remote_uuids = set()
    for rec in remote.get("vehicles", []):
        try:
            validate_record(rec)
        except BundleError as exc:
            actions.append(("error", "Véhicule ignoré ({}) : {}".format(remote.get("poste_name"), exc)))
            continue
        uuid = rec["uuid"]
        remote_uuids.add(uuid)
        nom = rec["data"]["vehicle"].get("nom")
        r_rev, r_hist = record_revision(rec)
        L = local.get(uuid)
        if L is None:
            T = tombs.get(uuid)
            if T is None:
                actions.append(("apply", rec, "created"))
            elif r_rev == T["rev"] or r_rev in T["history"] or (
                    "rev" not in rec and rec["hash"] == T.get("base_hash")):
                pass                                            # la suppression descend de cette version
            elif T["rev"] in r_hist:
                actions.append(("apply", rec, "created"))      # suppression écartée là-bas
            else:
                conflict(uuid, CONFLICT_DELETED_HERE, rec, nom)
            continue
        if "rev" not in rec:
            # Poste encore en 5.1.x (sans révisions) : règle à deux postes par
            # empreintes ; la version reçue est rattachée à notre lignée.
            if rec["hash"] == L["hash"]:
                if L["base"] != rec["hash"]:
                    actions.append(("set_base", uuid, rec["hash"]))
                if (uuid, poste) in stored:
                    actions.append(("clear_conflict", uuid))
            elif rec.get("base_hash") == L["hash"] or (L["hash"] == L["base"] and rec["hash"] != L["base"]):
                actions.append(("apply", dict(rec, rev=r_rev, history=merge_history(
                    L["history"], L["rev"], r_hist)), "updated"))
            elif rec["hash"] != L["base"]:
                conflict(uuid, CONFLICT_BOTH_MODIFIED, rec, L["nom"])
            continue
        if r_rev == L["rev"]:
            if rec["hash"] == L["hash"] and L["base"] != rec["hash"]:
                actions.append(("set_base", uuid, rec["hash"]))
            if (uuid, poste) in stored:
                actions.append(("clear_conflict", uuid))
        elif L["rev"] in r_hist:
            actions.append(("apply", rec, "updated"))          # descend de notre version
        elif r_rev in L["history"]:
            if (uuid, poste) in stored:                          # l'autre poste est en retard
                actions.append(("clear_conflict", uuid))
        elif rec["hash"] == L["hash"]:
            # Même contenu, lignées distinctes : tous adoptent la plus grande révision.
            if r_rev > (L["rev"] or ""):
                actions.append(("adopt_rev", uuid, r_rev, merge_history(L["history"], L["rev"], r_hist)))
            if L["base"] != rec["hash"]:
                actions.append(("set_base", uuid, rec["hash"]))
            if (uuid, poste) in stored:
                actions.append(("clear_conflict", uuid))
        else:
            conflict(uuid, CONFLICT_BOTH_MODIFIED, rec, L["nom"])

    for T in remote.get("tombstones", []):
        uuid = T.get("uuid") if isinstance(T, dict) else None
        if not uuid or uuid in remote_uuids:
            continue
        t_rev, t_hist = tombstone_revision(T)
        L = local.get(uuid)
        if L is None:
            mine = tombs.get(uuid)
            if mine is None or (mine["rev"] != t_rev and mine["rev"] in t_hist):
                actions.append(("copy_tombstone", T))
            continue
        legacy_ok = "rev" not in T and (L["hash"] == T.get("base_hash") or (
            L["base"] is not None and L["hash"] == L["base"]))       # suppression faite en 5.1.x
        if L["rev"] in t_hist or legacy_ok:
            actions.append(("delete", uuid, T, L["nom"]))
        elif t_rev in L["history"]:
            if (uuid, poste) in stored:                          # suppression déjà écartée ici
                actions.append(("clear_conflict", uuid))
        else:
            conflict(uuid, CONFLICT_DELETED_THERE, T, L["nom"])

    # Conflits devenus sans objet (tranchés sur l'autre poste).
    remote_tombs = {T.get("uuid") for T in remote.get("tombstones", []) if isinstance(T, dict)}
    planned = {a[1] for a in actions if a[0] in ("conflict", "clear_conflict", "set_base", "delete", "adopt_rev")}
    planned |= {a[1]["uuid"] for a in actions if a[0] == "apply"}
    for (uuid, p), row in stored.items():
        if p != poste or uuid in planned:
            continue
        still = uuid in remote_tombs if row["kind"] == CONFLICT_DELETED_THERE else uuid in remote_uuids
        if not still:
            actions.append(("clear_conflict", uuid))
    return actions


def _modifies_data(actions: list, globals_changes: int) -> bool:
    return globals_changes > 0 or any(a[0] in ("apply", "delete") for a in actions)


# ---------------------------------------------------------------- application

def _save_deleted_vehicle(conn, db_path: str, photos_dir: str, uuid: str) -> None:
    """Copie JSON (et photo) d'un véhicule avant sa suppression par synchro."""
    row = conn.execute("SELECT id, photo_file FROM vehicules WHERE uuid=?", (uuid,)).fetchone()
    if row is None:
        return
    rec = export_vehicle_record(conn, row["id"], photos_dir)
    d = os.path.join(backups_dir_for(db_path), "suppressions")
    os.makedirs(d, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    base = os.path.join(d, "{}-{}".format(uuid, stamp))
    ex.atomic_write_bytes(base + ".json", json.dumps(rec, ensure_ascii=False, indent=1).encode("utf-8"))
    if row["photo_file"]:
        src = os.path.join(photos_dir, os.path.basename(row["photo_file"]))
        if os.path.isfile(src):
            shutil.copyfile(src, base + ".png")


def _insert_tombstone(conn, T: dict) -> None:
    rev, hist = tombstone_revision(T)
    conn.execute("INSERT OR REPLACE INTO sync_tombstones(uuid, version, deleted_at, deleted_by, base_hash, "
                 "rev, history) VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (T.get("uuid"), T.get("version"), T.get("deleted_at"), T.get("deleted_by"),
                  T.get("base_hash"), rev, history_text(hist)))


def _upsert_conflict(conn, uuid, poste_uuid, poste_name, kind, payload) -> None:
    conn.execute("INSERT OR REPLACE INTO sync_conflicts(uuid, remote_poste_uuid, remote_poste_name, kind, "
                 "remote_json, detected_at) VALUES (?, ?, ?, ?, ?, ?)",
                 (uuid, poste_uuid, poste_name, kind, json.dumps(payload, sort_keys=True), _now()))


def _ensure_photo(rec: dict, local: dict, root: str, photos_dir: str):
    """Nom local de la photo du paquet, ou False si elle n'est pas encore disponible."""
    pid = rec["data"].get("photo")
    if not pid:
        return None
    L = local.get(rec["uuid"])
    if L is not None and photo_id_for(L["photo_file"], photos_dir) == pid:
        return L["photo_file"]
    name = "P{}.png".format(pid)
    if os.path.isfile(os.path.join(photos_dir, name)):
        return name
    try:
        got = ex.fetch_photo(root, pid, photos_dir)
    except (OSError, ValueError):
        got = None
    return got if got else False


def _apply_actions(conn, db_path, photos_dir, root, remote, actions, globals_changes, report) -> None:
    poste_uuid, poste_name = remote["poste_uuid"], remote.get("poste_name") or "?"
    local = _local_state(conn, photos_dir)

    # Préparation hors transaction : photos et copies des véhicules supprimés.
    photo_names = {}
    ready = []
    for a in actions:
        if a[0] == "apply":
            got = _ensure_photo(a[1], local, root, photos_dir)
            if got is False:
                report.deferred.append(a[1]["data"]["vehicle"].get("nom"))
                continue
            photo_names[a[1]["uuid"]] = got
        elif a[0] == "delete":
            try:
                _save_deleted_vehicle(conn, db_path, photos_dir, a[1])
            except Exception as exc:
                report.errors.append("Suppression reportée (copie impossible) : {}".format(exc))
                continue
        elif a[0] == "error":
            report.errors.append(a[1])
            continue
        ready.append(a)

    if not ready and not globals_changes:
        return

    with sync_transaction(conn):
        if globals_changes:
            merge_global_types(conn, remote.get("global_types", []))
        for a in ready:
            kind = a[0]
            conn.execute("SAVEPOINT action")
            try:
                if kind == "apply":
                    rec = a[1]
                    apply_vehicle_record(conn, rec, photos_dir, photo_file=photo_names.get(rec["uuid"]))
                    conn.execute("DELETE FROM sync_conflicts WHERE uuid=?", (rec["uuid"],))
                    (report.created if a[2] == "created" else report.updated).append(
                        rec["data"]["vehicle"].get("nom"))
                    report.changed_uuids.append(rec["uuid"])
                elif kind == "delete":
                    uuid, T, nom = a[1], a[2], a[3]
                    conn.execute("DELETE FROM vehicules WHERE uuid=?", (uuid,))
                    _insert_tombstone(conn, T)
                    conn.execute("DELETE FROM sync_conflicts WHERE uuid=?", (uuid,))
                    report.deleted.append(nom)
                    report.changed_uuids.append(uuid)
                elif kind == "set_base":
                    set_base_hash(conn, a[1], a[2])
                elif kind == "adopt_rev":
                    L = local.get(a[1])
                    if L is not None:
                        set_revision(conn, a[1], a[2], a[3], L["hash"])
                elif kind == "clear_conflict":
                    conn.execute("DELETE FROM sync_conflicts WHERE uuid=? AND remote_poste_uuid=?",
                                 (a[1], poste_uuid))
                elif kind == "copy_tombstone":
                    _insert_tombstone(conn, a[1])
                elif kind == "conflict":
                    _upsert_conflict(conn, a[1], poste_uuid, poste_name, a[2], a[3])
                conn.execute("RELEASE action")
            except (BundleError, sqlite3.Error) as exc:
                conn.execute("ROLLBACK TO action")
                conn.execute("RELEASE action")
                report.errors.append("{} ({}) : {}".format(
                    "Véhicule non appliqué" if kind == "apply" else "Opération ignorée", poste_name, exc))


def _publish_own_file(conn, photos_dir, root, poste_uuid, poste_name, app_version) -> bool:
    refresh_revisions(conn, photos_dir)
    records = export_all_vehicle_records(conn, photos_dir)
    if any("rev" not in r for r in records):      # modifié pendant le passage : nouvelle révision
        refresh_revisions(conn, photos_dir)
        records = export_all_vehicle_records(conn, photos_dir)
    # Un véhicule sans révision cohérente n'est pas publié cette fois-ci
    # (son absence n'entraîne rien chez les autres postes).
    records = [r for r in records if "rev" in r]
    photo_files = {r["uuid"]: r["photo_file"] for r in conn.execute("SELECT uuid, photo_file FROM vehicules")}
    for rec in records:
        pid = rec["data"].get("photo")
        pf = photo_files.get(rec["uuid"])
        if pid and pf:
            src = os.path.join(photos_dir, os.path.basename(pf))
            if os.path.isfile(src):
                ex.publish_photo(root, pid, src)
    payload = {
        "app_version": app_version,
        "vehicles": records,
        "global_types": export_global_types(conn),
        "tombstones": export_tombstones(conn),
    }
    return ex.write_own_file(root, poste_uuid, poste_name, payload)


def run_sync(db_path: str, photos_dir: str, exchange_root, poste_uuid: str, poste_name: str,
             app_version: str = "") -> SyncReport:
    """Un passage complet. Ne lève jamais d'exception : tout est dans le rapport."""
    report = SyncReport()
    if not ex.is_available(exchange_root):
        report.status = "indisponible"
        report.message = "Dossier d'échange indisponible."
        return report

    conn = None
    try:
        ex.cleanup_stale_tmp(exchange_root)
        remotes = ex.read_remote_files(exchange_root, poste_uuid)
        report.remote_postes = [r.get("poste_name") or "?" for r in remotes]
        conn = connect(db_path)
        refresh_revisions(conn, photos_dir)
        for remote in remotes:
            actions = plan_remote(conn, remote, photos_dir)
            globals_changes = merge_global_types(conn, remote.get("global_types", []), dry_run=True)
            if not actions and not globals_changes:
                continue
            if _modifies_data(actions, globals_changes) and report.backup_path is None:
                report.backup_path = backup_database(conn, db_path, SYNC_BACKUP_PREFIX)
            _apply_actions(conn, db_path, photos_dir, exchange_root, remote, actions, globals_changes, report)
        report.file_written = _publish_own_file(conn, photos_dir, exchange_root, poste_uuid, poste_name,
                                                app_version)
        report.conflicts = list_conflicts(conn)
    except OSError as exc:
        report.status = "indisponible" if not ex.is_available(exchange_root) else "erreur"
        report.message = "Synchronisation interrompue : {}".format(exc)
    except Exception as exc:  # jamais d'exception vers l'interface
        report.status = "erreur"
        report.message = "Synchronisation impossible : {}".format(exc)
    finally:
        if conn is not None:
            try:
                report.conflicts = list_conflicts(conn)
            except Exception:
                pass
            conn.close()
    report.finished_at = _now()
    return report


def run_sync_with_settings(db_path: str, photos_dir: str, app_version: str = "",
                           settings_file: str | None = None) -> SyncReport:
    """Passage de synchro d'après garage-settings.json ; met à jour last_sync."""
    import settings_store
    settings = settings_store.load_settings(settings_file)
    report = run_sync(db_path, photos_dir, settings.get("exchange_dir"), settings["poste_uuid"],
                      settings["poste_name"], app_version)
    if report.status == "ok":
        settings["last_sync"] = report.finished_at
        try:
            settings_store.save_settings(settings, settings_file)
        except OSError:
            pass
    return report


# ---------------------------------------------------------------- conflits

def list_conflicts(conn: sqlite3.Connection) -> list:
    """Conflits en attente, avec de quoi les présenter à l'utilisateur."""
    out = []
    for r in conn.execute("SELECT * FROM sync_conflicts ORDER BY detected_at, id"):
        payload = json.loads(r["remote_json"])
        local = conn.execute("SELECT nom, updated_at, updated_by FROM vehicules WHERE uuid=?",
                             (r["uuid"],)).fetchone()
        item = {
            "id": int(r["id"]), "uuid": r["uuid"], "kind": r["kind"],
            "remote_poste_uuid": r["remote_poste_uuid"], "remote_poste_name": r["remote_poste_name"],
            "detected_at": r["detected_at"],
            "local_nom": local["nom"] if local else None,
            "local_updated_at": local["updated_at"] if local else None,
            "local_updated_by": local["updated_by"] if local else None,
        }
        if r["kind"] == CONFLICT_DELETED_THERE:
            item.update(remote_nom=None, remote_updated_at=payload.get("deleted_at"),
                        remote_updated_by=payload.get("deleted_by"))
        else:
            item.update(remote_nom=payload["data"]["vehicle"].get("nom"),
                        remote_updated_at=payload.get("updated_at"), remote_updated_by=payload.get("updated_by"),
                        remote_counts={k: len(payload["data"][k]) for k in ("pleins", "entretiens", "preconisations")})
        if local is None:
            item["local_nom"] = item.get("remote_nom")
        out.append(item)
    return out


def allowed_choices(kind: str) -> tuple:
    if kind == CONFLICT_BOTH_MODIFIED:
        return (CHOICE_LOCAL, CHOICE_REMOTE, CHOICE_BOTH)
    return (CHOICE_LOCAL, CHOICE_REMOTE)


def resolve_conflict(db_path: str, photos_dir: str, exchange_root, conflict_id: int, choice: str,
                     poste_name: str = "") -> str | None:
    """Applique le choix de l'utilisateur. Retourne le chemin de la sauvegarde éventuelle.

    - local  : la version de ce poste l'emporte (elle sera adoptée par l'autre poste) ;
    - remote : la version de l'autre poste remplace celle-ci ;
    - both   : (modifié des deux côtés) la version distante est ajoutée comme
               nouveau véhicule « (copie <poste>) », la locale l'emporte.
    """
    conn = connect(db_path)
    backup_path = None
    try:
        row = conn.execute("SELECT * FROM sync_conflicts WHERE id=?", (int(conflict_id),)).fetchone()
        if row is None:
            raise ValueError("Ce conflit n'existe plus.")
        kind, uuid = row["kind"], row["uuid"]
        if choice not in allowed_choices(kind):
            raise ValueError("Choix impossible pour ce conflit.")
        payload = json.loads(row["remote_json"])
        refresh_revisions(conn, photos_dir)
        local = _local_state(conn, photos_dir)
        L = local.get(uuid)
        if kind == CONFLICT_DELETED_THERE:
            r_rev, r_hist = tombstone_revision(payload)
        else:
            r_rev, r_hist = record_revision(payload)
        # Lignée commune : la décision prise ici descend des deux versions en
        # présence, les autres postes l'adoptent donc sans nouveau conflit.
        T_local = _local_tombstones(conn).get(uuid)
        mine = (L["history"] + [L["rev"]]) if L is not None else (
            (T_local["history"] + [T_local["rev"]]) if T_local is not None else [])
        joined = merge_history(r_hist, r_rev, mine)

        photo_name = None
        if choice in (CHOICE_REMOTE, CHOICE_BOTH) and kind != CONFLICT_DELETED_THERE:
            photo_name = _ensure_photo(payload, local if choice == CHOICE_REMOTE else {}, exchange_root, photos_dir)
            if photo_name is False:
                raise ValueError("La photo de l'autre poste n'est pas encore disponible ; réessayez plus tard.")
        if choice != CHOICE_LOCAL:  # les données changent : sauvegarde complète d'abord
            backup_path = backup_database(conn, db_path, SYNC_BACKUP_PREFIX)
        if kind == CONFLICT_DELETED_THERE and choice == CHOICE_REMOTE:
            _save_deleted_vehicle(conn, db_path, photos_dir, uuid)

        with sync_transaction(conn):
            if kind in (CONFLICT_BOTH_MODIFIED, CONFLICT_DELETED_HERE) and choice == CHOICE_REMOTE:
                apply_vehicle_record(conn, payload, photos_dir, photo_file=photo_name)
                set_revision(conn, uuid, new_rev(), joined, payload["hash"])
            elif kind == CONFLICT_BOTH_MODIFIED:
                if choice == CHOICE_BOTH:
                    suffix = "(copie {})".format(row["remote_poste_name"] or "autre poste")
                    apply_vehicle_record(conn, clone_record_as_new_vehicle(payload, suffix), photos_dir,
                                         photo_file=photo_name)
                _win_local(conn, uuid, payload["hash"], payload.get("version"), poste_name, L, joined)
            elif kind == CONFLICT_DELETED_HERE:  # la suppression l'emporte
                conn.execute("UPDATE sync_tombstones SET base_hash=?, version=MAX(COALESCE(version, 0), ?) + 1, "
                             "rev=?, history=? WHERE uuid=?",
                             (payload["hash"], int(payload.get("version") or 0), new_rev(), history_text(joined),
                              uuid))
            elif kind == CONFLICT_DELETED_THERE:
                if choice == CHOICE_REMOTE:
                    conn.execute("DELETE FROM vehicules WHERE uuid=?", (uuid,))
                    _insert_tombstone(conn, dict(payload, rev=new_rev(), history=joined))
                elif L is not None:  # le véhicule est conservé
                    _win_local(conn, uuid, tombstone_marker(payload), payload.get("version"), poste_name, L, joined)
            conn.execute("DELETE FROM sync_conflicts WHERE uuid=?", (uuid,))
    finally:
        conn.close()
    return backup_path


def _win_local(conn, uuid: str, superseded_base: str, remote_version, poste_name: str,
               L: dict, joined: list) -> None:
    """La version locale l'emporte : nouvelle révision qui descend des deux versions."""
    conn.execute("UPDATE vehicules SET sync_base_hash=?, "
                 "sync_version=MAX(sync_version, ?) + 1, updated_at=?, updated_by=COALESCE(NULLIF(?, ''), updated_by) "
                 "WHERE uuid=?", (superseded_base, int(remote_version or 0), _now(), poste_name, uuid))
    set_revision(conn, uuid, new_rev(), joined, L["hash"])
