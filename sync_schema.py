#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Migration du schéma pour la synchronisation multiposte.

- Sauvegarde automatique de la base avant toute migration.
- v1 : chaque véhicule reçoit un UUID stable et des colonnes de suivi.
- v2 : chaque type d'entretien reçoit un UUID (les types propres à un véhicule
  ne sont pas identifiables par leur nom : un véhicule peut en avoir deux
  du même nom).
- v3 : une suppression retient l'empreinte du dernier état commun du véhicule ;
  un conflit enregistre sa nature (modifié des deux côtés, supprimé...).
- v4 : révisions. Chaque état publié d'un véhicule (ou d'une suppression)
  reçoit un identifiant et garde la liste des révisions dont il descend ;
  nécessaire au-delà de deux postes.
- Des triggers SQLite incrémentent la version du véhicule à chaque écriture
  (pleins, entretiens, préconisations, types, liens de types), sauf pendant
  l'application d'une synchro (table sync_suspend non vide).
"""

from __future__ import annotations

import sqlite3
import uuid

from db_backup import backup_database

SCHEMA_VERSION = 4


class MigrationError(RuntimeError):
    """La migration n'a pas pu être appliquée ; la base n'a pas été modifiée."""


_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
_POSTE = "(SELECT value FROM sync_local WHERE key='poste_name')"
_ACTIVE = "NOT EXISTS (SELECT 1 FROM sync_suspend)"
_NEW_UUID = (
    "lower(hex(randomblob(4))) || '-' || lower(hex(randomblob(2))) || '-4' || "
    "substr(lower(hex(randomblob(2))), 2) || '-' || "
    "substr('89ab', 1 + (abs(random()) % 4), 1) || substr(lower(hex(randomblob(2))), 2) || '-' || "
    "lower(hex(randomblob(6)))"
)
_VEHICLE_FIELDS = ("nom", "marque", "modele", "motorisation", "energie",
                   "annee", "immatriculation", "photo_file")
_CHILD_TABLES = ("pleins", "entretiens", "preconisations", "vehicule_entretien_types")


def _bump(where: str) -> str:
    return ("UPDATE vehicules SET sync_version = sync_version + 1, "
            "updated_at = {now}, updated_by = {poste} WHERE {where};"
            .format(now=_NOW, poste=_POSTE, where=where))


def _trigger_sql() -> list:
    """Définitions des triggers (recréés à chaque démarrage)."""
    sql = []

    # Véhicules
    sql.append(
        "CREATE TRIGGER trg_sync_vehicules_uuid AFTER INSERT ON vehicules "
        "WHEN NEW.uuid IS NULL BEGIN "
        "UPDATE vehicules SET uuid = {} WHERE id = NEW.id; END".format(_NEW_UUID))
    sql.append(
        "CREATE TRIGGER trg_sync_entretien_types_uuid AFTER INSERT ON entretien_types "
        "WHEN NEW.uuid IS NULL BEGIN "
        "UPDATE entretien_types SET uuid = {} WHERE id = NEW.id; END".format(_NEW_UUID))
    sql.append(
        "CREATE TRIGGER trg_sync_vehicules_ins AFTER INSERT ON vehicules "
        "WHEN {} BEGIN {} END".format(_ACTIVE, _bump("id = NEW.id")))
    changed = " OR ".join("OLD.{0} IS NOT NEW.{0}".format(c) for c in _VEHICLE_FIELDS)
    sql.append(
        "CREATE TRIGGER trg_sync_vehicules_upd AFTER UPDATE OF {cols} ON vehicules "
        "WHEN {active} AND ({changed}) BEGIN {bump} END".format(
            cols=", ".join(_VEHICLE_FIELDS), active=_ACTIVE, changed=changed,
            bump=_bump("id = NEW.id")))
    sql.append(
        "CREATE TRIGGER trg_sync_vehicules_del AFTER DELETE ON vehicules "
        "WHEN {active} AND OLD.uuid IS NOT NULL BEGIN "
        "INSERT OR REPLACE INTO sync_tombstones(uuid, version, deleted_at, deleted_by, base_hash, rev, history) "
        "VALUES (OLD.uuid, OLD.sync_version + 1, {now}, {poste}, OLD.sync_base_hash, "
        "lower(hex(randomblob(8))), "
        "trim(COALESCE(OLD.sync_history, '') || ' ' || "
        "COALESCE(OLD.sync_rev, substr(OLD.sync_base_hash, 1, 16), ''))); END".format(
            active=_ACTIVE, now=_NOW, poste=_POSTE))

    # Tables rattachées à un véhicule
    for table in _CHILD_TABLES:
        sql.append(
            "CREATE TRIGGER trg_sync_{t}_ins AFTER INSERT ON {t} WHEN {a} BEGIN {b} END"
            .format(t=table, a=_ACTIVE, b=_bump("id = NEW.vehicule_id")))
        sql.append(
            "CREATE TRIGGER trg_sync_{t}_upd AFTER UPDATE ON {t} WHEN {a} BEGIN {b} END"
            .format(t=table, a=_ACTIVE, b=_bump("id IN (OLD.vehicule_id, NEW.vehicule_id)")))
        sql.append(
            "CREATE TRIGGER trg_sync_{t}_del AFTER DELETE ON {t} WHEN {a} BEGIN {b} END"
            .format(t=table, a=_ACTIVE, b=_bump("id = OLD.vehicule_id")))

    # Types d'entretien (propres à un véhicule ou globaux)
    sql.append(
        "CREATE TRIGGER trg_sync_entretien_types_ins AFTER INSERT ON entretien_types "
        "WHEN {a} BEGIN UPDATE entretien_types SET updated_at = {now} WHERE id = NEW.id; "
        "{b} END".format(a=_ACTIVE, now=_NOW, b=_bump("id = NEW.owner_vehicle_id")))
    linked = ("id IN (SELECT vehicule_id FROM vehicule_entretien_types WHERE type_id = NEW.id "
              "UNION SELECT vehicule_id FROM entretiens WHERE type_id = NEW.id "
              "UNION SELECT OLD.owner_vehicle_id UNION SELECT NEW.owner_vehicle_id)")
    # Toute colonne (y compris celles propres aux anciennes bases : description,
    # period_days...) ; la mise à jour interne de updated_at ne relance pas le trigger.
    sql.append(
        "CREATE TRIGGER trg_sync_entretien_types_upd AFTER UPDATE ON entretien_types "
        "WHEN {a} AND OLD.updated_at IS NEW.updated_at AND OLD.uuid IS NEW.uuid "
        "BEGIN UPDATE entretien_types SET updated_at = {now} WHERE id = NEW.id; "
        "{b} END".format(a=_ACTIVE, now=_NOW, b=_bump(linked)))
    # Les véhicules liés sont aussi touchés par les cascades (liens supprimés,
    # entretiens dont type_id passe à NULL).
    sql.append(
        "CREATE TRIGGER trg_sync_entretien_types_del AFTER DELETE ON entretien_types "
        "WHEN {a} BEGIN {b} END".format(a=_ACTIVE, b=_bump("id = OLD.owner_vehicle_id")))
    return sql


def _columns(conn: sqlite3.Connection, table: str) -> set:
    return {r[1] for r in conn.execute("PRAGMA table_info({})".format(table)).fetchall()}


def _has_user_data(conn: sqlite3.Connection) -> bool:
    for table in ("vehicules", "entretien_types"):
        try:
            if conn.execute("SELECT 1 FROM {} LIMIT 1".format(table)).fetchone():
                return True
        except sqlite3.DatabaseError:
            pass
    return False


def _migrate_v1(conn: sqlite3.Connection, poste_name: str) -> None:
    cols_v = _columns(conn, "vehicules")
    for name, decl in (("uuid", "TEXT"),
                       ("sync_version", "INTEGER NOT NULL DEFAULT 0"),
                       ("updated_at", "TEXT"),
                       ("updated_by", "TEXT"),
                       ("sync_base_hash", "TEXT")):
        if name not in cols_v:
            conn.execute("ALTER TABLE vehicules ADD COLUMN {} {}".format(name, decl))

    if "updated_at" not in _columns(conn, "entretien_types"):
        conn.execute("ALTER TABLE entretien_types ADD COLUMN updated_at TEXT")

    conn.execute("""CREATE TABLE IF NOT EXISTS sync_tombstones(
                        uuid TEXT PRIMARY KEY,
                        version INTEGER,
                        deleted_at TEXT,
                        deleted_by TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS sync_conflicts(
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        uuid TEXT NOT NULL,
                        remote_poste_uuid TEXT NOT NULL,
                        remote_poste_name TEXT,
                        remote_json TEXT NOT NULL,
                        detected_at TEXT,
                        UNIQUE(uuid, remote_poste_uuid))""")
    conn.execute("CREATE TABLE IF NOT EXISTS sync_suspend(x INTEGER)")
    conn.execute("CREATE TABLE IF NOT EXISTS sync_local(key TEXT PRIMARY KEY, value TEXT)")

    _fill_missing_uuids(conn)
    conn.execute("UPDATE vehicules SET updated_at = {} WHERE updated_at IS NULL".format(_NOW))
    conn.execute("UPDATE vehicules SET updated_by = ? WHERE updated_by IS NULL", (poste_name,))
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_vehicules_uuid ON vehicules(uuid)")


def _migrate_v2(conn: sqlite3.Connection) -> None:
    if "uuid" not in _columns(conn, "entretien_types"):
        conn.execute("ALTER TABLE entretien_types ADD COLUMN uuid TEXT")
    _fill_missing_uuids(conn)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_entretien_types_uuid ON entretien_types(uuid)")


def _migrate_v3(conn: sqlite3.Connection) -> None:
    if "base_hash" not in _columns(conn, "sync_tombstones"):
        conn.execute("ALTER TABLE sync_tombstones ADD COLUMN base_hash TEXT")
    if "kind" not in _columns(conn, "sync_conflicts"):
        conn.execute("ALTER TABLE sync_conflicts ADD COLUMN kind TEXT")


def _migrate_v4(conn: sqlite3.Connection) -> None:
    """Révisions : identifiant de l'état publié et lignée (synchro à plus de deux postes)."""
    cols_v = _columns(conn, "vehicules")
    for name in ("sync_rev", "sync_rev_hash", "sync_history"):
        if name not in cols_v:
            conn.execute("ALTER TABLE vehicules ADD COLUMN {} TEXT".format(name))
    cols_t = _columns(conn, "sync_tombstones")
    for name in ("rev", "history"):
        if name not in cols_t:
            conn.execute("ALTER TABLE sync_tombstones ADD COLUMN {} TEXT".format(name))


def _fill_missing_uuids(conn: sqlite3.Connection) -> None:
    for table in ("vehicules", "entretien_types"):
        if "uuid" not in _columns(conn, table):
            continue
        rows = conn.execute("SELECT id FROM {} WHERE uuid IS NULL".format(table)).fetchall()
        for (row_id,) in rows:
            conn.execute("UPDATE {} SET uuid=? WHERE id=?".format(table), (str(uuid.uuid4()), row_id))


def _drop_triggers(conn: sqlite3.Connection) -> None:
    names = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'trg_sync_%'")]
    for name in names:
        conn.execute("DROP TRIGGER IF EXISTS {}".format(name))


def _install_triggers(conn: sqlite3.Connection) -> None:
    _drop_triggers(conn)
    for stmt in _trigger_sql():
        conn.execute(stmt)


def migrate_sync_schema(db_path: str, poste_name: str) -> str | None:
    """Applique la migration si nécessaire et met à jour les triggers.

    Retourne le chemin de la sauvegarde créée avant migration (ou None).
    Lève MigrationError si la sauvegarde ou la migration échoue ; dans ce cas
    la base reste dans son état d'origine.
    """
    conn = sqlite3.connect(db_path, isolation_level=None)
    backup_path = None
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])

        if version < SCHEMA_VERSION and _has_user_data(conn):
            try:
                backup_path = backup_database(
                    conn, db_path, "garage-avant-migration-v{}".format(SCHEMA_VERSION))
            except Exception as exc:
                raise MigrationError(
                    "La sauvegarde automatique de la base a échoué. "
                    "La mise à jour de la base n'a pas été effectuée.\n"
                    "Détail : {}".format(exc)) from exc

        try:
            conn.execute("BEGIN IMMEDIATE")
            # Les triggers sont retirés pendant la migration (réinstallés à la fin) :
            # les mises à jour techniques ne comptent pas comme des modifications.
            _drop_triggers(conn)
            if version < 1:
                _migrate_v1(conn, poste_name)
            if version < 2:
                _migrate_v2(conn)
            if version < 3:
                _migrate_v3(conn)
            if version < 4:
                _migrate_v4(conn)
            # À chaque démarrage : nom du poste courant, triggers à jour,
            # véhicules éventuellement restés sans UUID.
            conn.execute("INSERT OR REPLACE INTO sync_local(key, value) VALUES ('poste_name', ?)",
                         (poste_name,))
            _fill_missing_uuids(conn)
            conn.execute("DELETE FROM sync_suspend")
            _install_triggers(conn)
            if version < SCHEMA_VERSION:
                conn.execute("PRAGMA user_version = {}".format(SCHEMA_VERSION))
            conn.execute("COMMIT")
        except Exception as exc:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise MigrationError(
                "La mise à jour de la base a échoué ; aucune modification n'a été appliquée.\n"
                "Détail : {}".format(exc)) from exc
    finally:
        conn.close()
    return backup_path


def set_local_poste_name(db_path: str, poste_name: str) -> None:
    """Nom du poste utilisé par les triggers (updated_by), après un renommage."""
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("INSERT OR REPLACE INTO sync_local(key, value) VALUES ('poste_name', ?)", (poste_name,))
        conn.commit()
    finally:
        conn.close()
