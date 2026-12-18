#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Paquet de synchronisation d'un véhicule : sérialisation, empreinte, application.

Un paquet contient tout ce qui décrit un véhicule (fiche, pleins, entretiens,
préconisations, types propres, liens de types), sans aucun identifiant entier
local. Son empreinte (SHA-256 du JSON canonique) est identique sur tous les
postes pour un même contenu :
- nombres normalisés (arrondis à 6 décimales, entier si valeur entière) ;
- textes en Unicode NFC ;
- listes triées ;
- exclus : id, sync_version, updated_at, updated_by, sync_base_hash, les
  révisions et photo_file (la photo est représentée par l'empreinte de son
  contenu).

Révisions : chaque état publié d'un véhicule porte un identifiant (rev) et la
liste des révisions dont il descend (history). Un poste n'adopte une version
reçue que si elle descend de la sienne ; deux versions dont aucune ne descend
de l'autre forment un conflit. Contrairement aux empreintes, un identifiant de
révision n'est jamais réutilisé : revenir à un contenu antérieur crée une
nouvelle révision.

Les colonnes anciennes non utilisées par l'application (photo_filename,
description, period_days, custom_name, notes, period_*_override) ne sont pas
transportées.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import secrets
import sqlite3
import unicodedata

BUNDLE_FORMAT = 1

VEHICLE_FIELDS = ("nom", "marque", "modele", "motorisation", "energie", "annee", "immatriculation")
TYPE_FIELDS = ("nom", "period_km", "period_months", "is_active")
PLEIN_FIELDS = ("date_iso", "km", "litres", "prix_litre", "total", "lieu")
ENTRETIEN_FIELDS = ("intervention", "date_iso", "km", "cout", "details", "kind",
                    "performed_by", "battery_voltage")
PRECO_FIELDS = ("texte", "created_at")

_P_NAME_RE = re.compile(r"^P([0-9a-f]{16})\.png$")
_REV_RE = re.compile(r"^[0-9a-f]{16}$")

HISTORY_MAX = 200   # révisions ancestrales conservées par véhicule


class BundleError(RuntimeError):
    """Paquet invalide ou application impossible (rien n'est modifié)."""


# ---------------------------------------------------------------- normalisation

def norm_value(v):
    """Valeur canonique pour le hachage et le transport."""
    if v is None:
        return None
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if not math.isfinite(v):
            return None
        f = round(v, 6)
        if f == 0:
            return 0
        return int(f) if f.is_integer() else f
    if isinstance(v, str):
        return unicodedata.normalize("NFC", v)
    if isinstance(v, bytes):
        return v.hex()
    return unicodedata.normalize("NFC", str(v))


def name_key(name) -> str:
    """Clé de comparaison des noms de types globaux."""
    return unicodedata.normalize("NFC", str(name or "")).strip().casefold()


def canonical_json(data) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def bundle_hash(data: dict) -> str:
    return hashlib.sha256(canonical_json(data).encode("utf-8")).hexdigest()


def _sorted_items(items: list) -> list:
    return sorted(items, key=canonical_json)


def _pick(row, fields) -> dict:
    return {f: norm_value(row[f]) for f in fields}


# ---------------------------------------------------------------- photos

_photo_cache: dict = {}


def photo_id_for(photo_file, photos_dir: str):
    """Empreinte courte (16 hexa) du contenu de la photo, ou None si absente.

    Les noms P<empreinte>.png portent déjà l'empreinte : aucun calcul.
    """
    if not photo_file:
        return None
    name = os.path.basename(str(photo_file).replace("\\", "/"))
    m = _P_NAME_RE.match(name)
    if m:
        return m.group(1)
    path = os.path.join(photos_dir, name)
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (path, st.st_size, st.st_mtime_ns)
    cached = _photo_cache.get(key)
    if cached:
        return cached
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    pid = h.hexdigest()[:16]
    _photo_cache[key] = pid
    return pid


def photo_file_name(photo_id) -> str | None:
    return "P{}.png".format(photo_id) if photo_id else None


# ---------------------------------------------------------------- révisions

def new_rev() -> str:
    return secrets.token_hex(8)


def _is_rev(v) -> bool:
    return isinstance(v, str) and bool(_REV_RE.match(v))


def parse_history(value) -> list:
    """Lignée (de la plus ancienne à la plus récente) depuis le texte stocké ou une liste."""
    items = value.split() if isinstance(value, str) else (value if isinstance(value, list) else [])
    return [r for r in items if _is_rev(r)]


def merge_history(*parts) -> list:
    """Concatène des lignées sans doublon (dernière occurrence gardée), bornée."""
    out = []
    for part in parts:
        for r in (part if isinstance(part, list) else [part]):
            if _is_rev(r):
                if r in out:
                    out.remove(r)
                out.append(r)
    return out[-HISTORY_MAX:]


def history_text(revs: list) -> str:
    return " ".join(merge_history(revs))


def tombstone_default_rev(tomb) -> str:
    """Révision d'une suppression enregistrée avant les révisions (identique sur tous les postes)."""
    marker = "suppression:{}:{}".format(tomb.get("deleted_at") or "", tomb.get("deleted_by") or "")
    return hashlib.sha256(marker.encode("utf-8")).hexdigest()[:16]


def record_revision(rec: dict):
    """(rev, lignée) d'un enregistrement reçu ; déduits des empreintes pour un poste en 5.1.x."""
    rev = rec.get("rev")
    if _is_rev(rev):
        return rev, parse_history(rec.get("history"))
    h, base = rec.get("hash") or "", rec.get("base_hash")
    hist = [base[:16]] if isinstance(base, str) and base and base != h else []
    return h[:16], hist


def tombstone_revision(tomb: dict):
    rev = tomb.get("rev")
    if _is_rev(rev):
        return rev, parse_history(tomb.get("history"))
    base = tomb.get("base_hash")
    return tombstone_default_rev(tomb), ([base[:16]] if isinstance(base, str) and base else [])


def refresh_revisions(conn: sqlite3.Connection, photos_dir: str) -> int:
    """Donne une nouvelle révision à chaque véhicule modifié ici depuis sa dernière révision.

    Premier passage (base migrée) : la révision est déduite de l'état commun
    connu, ou du contenu, pour que deux postes identiques aient la même.
    Retourne le nombre de véhicules et de suppressions mis à jour.
    """
    updates, tomb_updates = [], []
    for r in conn.execute("SELECT id, sync_rev, sync_rev_hash, sync_history, sync_base_hash FROM vehicules"):
        h = vehicle_hash(conn, r["id"], photos_dir)
        rev, rev_hash, hist = r["sync_rev"], r["sync_rev_hash"], parse_history(r["sync_history"])
        if not _is_rev(rev) or not rev_hash:
            base = r["sync_base_hash"]
            rev_hash = base or h
            rev = rev_hash[:16]
        if h != rev_hash:
            hist, rev, rev_hash = merge_history(hist, rev), new_rev(), h
        if (rev, rev_hash, history_text(hist)) != (r["sync_rev"], r["sync_rev_hash"], r["sync_history"] or ""):
            updates.append((rev, rev_hash, history_text(hist), r["id"]))
    for t in conn.execute("SELECT * FROM sync_tombstones WHERE rev IS NULL"):
        rev, hist = tombstone_revision(dict(t))
        tomb_updates.append((rev, history_text(hist), t["uuid"]))
    if updates or tomb_updates:
        with sync_transaction(conn):
            conn.executemany("UPDATE vehicules SET sync_rev=?, sync_rev_hash=?, sync_history=? WHERE id=?", updates)
            conn.executemany("UPDATE sync_tombstones SET rev=?, history=? WHERE uuid=?", tomb_updates)
    return len(updates) + len(tomb_updates)


def set_revision(conn: sqlite3.Connection, vehicle_uuid: str, rev: str, history: list, rev_hash: str) -> None:
    conn.execute("UPDATE vehicules SET sync_rev=?, sync_history=?, sync_rev_hash=? WHERE uuid=?",
                 (rev, history_text(history), rev_hash, vehicle_uuid))


# ---------------------------------------------------------------- connexion

def connect(db_path: str) -> sqlite3.Connection:
    """Connexion en mode transaction explicite (isolation_level=None)."""
    conn = sqlite3.connect(db_path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextlib.contextmanager
def sync_transaction(conn: sqlite3.Connection):
    """Transaction unique, triggers de suivi suspendus ; tout ou rien."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("INSERT INTO sync_suspend(x) VALUES (1)")
        yield conn
        conn.execute("DELETE FROM sync_suspend")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


# ---------------------------------------------------------------- export

def _type_ref(type_row, owner_id: int):
    if type_row is None:
        return None
    if type_row["owner_vehicle_id"] is not None and int(type_row["owner_vehicle_id"]) == int(owner_id):
        return {"own": type_row["uuid"]}
    # Type global (ou, cas anormal, propre à un autre véhicule) : par nom.
    return {"global": norm_value(type_row["nom"])}


def build_vehicle_data(conn: sqlite3.Connection, vehicle_id: int, photos_dir: str) -> dict:
    """Contenu canonique d'un véhicule (ce qui est haché et transporté)."""
    v = conn.execute("SELECT * FROM vehicules WHERE id=?", (int(vehicle_id),)).fetchone()
    if v is None:
        raise BundleError("Véhicule introuvable.")
    vid = int(v["id"])

    types_by_id = {int(r["id"]): r for r in conn.execute(
        "SELECT id, uuid, nom, owner_vehicle_id, period_km, period_months, is_active FROM entretien_types")}

    own_types = [dict(_pick(t, TYPE_FIELDS), uuid=t["uuid"]) for t in types_by_id.values()
                 if t["owner_vehicle_id"] is not None and int(t["owner_vehicle_id"]) == vid]

    def ref(type_id):
        if type_id is None:
            return None
        return _type_ref(types_by_id.get(int(type_id)), vid)

    links = [{"type": ref(r["type_id"]), "enabled": norm_value(r["enabled"])}
             for r in conn.execute("SELECT type_id, enabled FROM vehicule_entretien_types "
                                   "WHERE vehicule_id=?", (vid,))]
    links = [l for l in links if l["type"] is not None]

    pleins = [_pick(r, PLEIN_FIELDS) for r in conn.execute(
        "SELECT * FROM pleins WHERE vehicule_id=?", (vid,))]
    entretiens = [dict(_pick(r, ENTRETIEN_FIELDS), type=ref(r["type_id"])) for r in conn.execute(
        "SELECT * FROM entretiens WHERE vehicule_id=?", (vid,))]
    precos = [_pick(r, PRECO_FIELDS) for r in conn.execute(
        "SELECT * FROM preconisations WHERE vehicule_id=?", (vid,))]

    return {
        "format": BUNDLE_FORMAT,
        "uuid": v["uuid"],
        "vehicle": _pick(v, VEHICLE_FIELDS),
        "photo": photo_id_for(v["photo_file"], photos_dir),
        "types": sorted(own_types, key=lambda t: t["uuid"] or ""),
        "links": _sorted_items(links),
        "pleins": _sorted_items(pleins),
        "entretiens": _sorted_items(entretiens),
        "preconisations": _sorted_items(precos),
    }


def vehicle_hash(conn: sqlite3.Connection, vehicle_id: int, photos_dir: str) -> str:
    return bundle_hash(build_vehicle_data(conn, vehicle_id, photos_dir))


def export_vehicle_record(conn: sqlite3.Connection, vehicle_id: int, photos_dir: str) -> dict:
    """Enregistrement complet pour le fichier d'échange."""
    v = conn.execute("SELECT uuid, sync_version, updated_at, updated_by, sync_base_hash, "
                     "sync_rev, sync_rev_hash, sync_history FROM vehicules WHERE id=?",
                     (int(vehicle_id),)).fetchone()
    if v is None:
        raise BundleError("Véhicule introuvable.")
    data = build_vehicle_data(conn, vehicle_id, photos_dir)
    h = bundle_hash(data)
    rec = {
        "uuid": v["uuid"],
        "version": int(v["sync_version"] or 0),
        "updated_at": v["updated_at"],
        "updated_by": v["updated_by"],
        "hash": h,
        "base_hash": v["sync_base_hash"],
        "data": data,
    }
    # La révision n'est publiée que si elle correspond bien à ce contenu
    # (voir refresh_revisions) ; sinon le champ est absent.
    if _is_rev(v["sync_rev"]) and v["sync_rev_hash"] == h:
        rec["rev"] = v["sync_rev"]
        rec["history"] = parse_history(v["sync_history"])
    return rec


def export_all_vehicle_records(conn: sqlite3.Connection, photos_dir: str) -> list:
    ids = [r[0] for r in conn.execute("SELECT id FROM vehicules ORDER BY uuid")]
    return [export_vehicle_record(conn, vid, photos_dir) for vid in ids]


def export_global_types(conn: sqlite3.Connection) -> list:
    rows = conn.execute("SELECT nom, period_km, period_months, is_active, updated_at "
                        "FROM entretien_types WHERE owner_vehicle_id IS NULL ORDER BY id")
    out, seen = [], set()
    for r in rows:
        k = name_key(r["nom"])
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(dict(_pick(r, TYPE_FIELDS), updated_at=r["updated_at"]))
    return sorted(out, key=lambda t: name_key(t["nom"]))


def export_tombstones(conn: sqlite3.Connection) -> list:
    out = []
    for r in conn.execute("SELECT uuid, version, deleted_at, deleted_by, base_hash, rev, history "
                          "FROM sync_tombstones ORDER BY uuid"):
        t = dict(r)
        t["rev"], hist = tombstone_revision(t)
        t["history"] = hist
        out.append(t)
    return out


# ---------------------------------------------------------------- validation

def validate_record(record) -> None:
    """Contrôle la structure d'un enregistrement distant et son empreinte."""
    try:
        data = record["data"]
        if data.get("format") != BUNDLE_FORMAT:
            raise BundleError("Format de paquet non pris en charge.")
        if not record["uuid"] or data["uuid"] != record["uuid"]:
            raise BundleError("UUID incohérent.")
        for key in ("types", "links", "pleins", "entretiens", "preconisations"):
            if not isinstance(data[key], list):
                raise BundleError("Paquet incomplet.")
        if not isinstance(data["vehicle"], dict):
            raise BundleError("Paquet incomplet.")
    except (KeyError, TypeError, AttributeError) as exc:
        raise BundleError("Paquet incomplet.") from exc
    if bundle_hash(data) != record.get("hash"):
        raise BundleError("Empreinte du paquet incorrecte.")


# ---------------------------------------------------------------- application

def _find_global_type(conn: sqlite3.Connection, nom):
    k = name_key(nom)
    for r in conn.execute("SELECT id, nom FROM entretien_types WHERE owner_vehicle_id IS NULL ORDER BY id"):
        if name_key(r["nom"]) == k:
            return int(r["id"])
    return None


def _resolve_global_type(conn: sqlite3.Connection, nom) -> int:
    tid = _find_global_type(conn, nom)
    if tid is None:
        cur = conn.execute("INSERT INTO entretien_types(nom, owner_vehicle_id, is_active) "
                           "VALUES (?, NULL, 1)", (nom,))
        tid = int(cur.lastrowid)
    return tid


def merge_global_types(conn: sqlite3.Connection, remote_types: list, dry_run: bool = False) -> int:
    """Fusion par nom ; en cas de différence, la modification la plus récente gagne.

    À appeler dans sync_transaction() (sauf dry_run : aucune écriture, le
    résultat indique seulement s'il y aurait des changements).
    Retourne le nombre de types créés ou modifiés.
    """
    changed = 0
    for t in remote_types or []:
        nom = t.get("nom")
        if not name_key(nom):
            continue
        values = {f: norm_value(t.get(f)) for f in TYPE_FIELDS}
        remote_at = t.get("updated_at")
        tid = _find_global_type(conn, nom)
        if tid is None:
            changed += 1
            if dry_run:
                continue
            conn.execute("INSERT INTO entretien_types(nom, owner_vehicle_id, period_km, period_months, "
                         "is_active, updated_at) VALUES (?, NULL, ?, ?, ?, ?)",
                         (values["nom"], values["period_km"], values["period_months"],
                          1 if values["is_active"] is None else values["is_active"], remote_at))
            continue
        local = conn.execute("SELECT nom, period_km, period_months, is_active, updated_at "
                             "FROM entretien_types WHERE id=?", (tid,)).fetchone()
        if _pick(local, TYPE_FIELDS) == values:
            continue
        local_at = local["updated_at"]
        if remote_at and (local_at is None or str(remote_at) > str(local_at)):
            changed += 1
            if dry_run:
                continue
            conn.execute("UPDATE entretien_types SET nom=?, period_km=?, period_months=?, is_active=?, "
                         "updated_at=? WHERE id=?",
                         (values["nom"], values["period_km"], values["period_months"],
                          values["is_active"], remote_at, tid))
    return changed


def apply_vehicle_record(conn: sqlite3.Connection, record: dict, photos_dir: str,
                         photo_file: str | None = None) -> int:
    """Remplace en bloc le véhicule local de même UUID (ou le crée).

    À appeler dans sync_transaction(). Les identifiants entiers des pleins,
    entretiens, préconisations et types propres sont renumérotés ; l'id local
    du véhicule est conservé s'il existait. Après application, l'empreinte
    locale est recalculée et doit être égale à celle du paquet : sinon
    BundleError (et la transaction est annulée).
    Retourne l'id local du véhicule.
    """
    validate_record(record)
    data = record["data"]
    vuuid = record["uuid"]
    fields = {f: data["vehicle"].get(f) for f in VEHICLE_FIELDS}

    existing = conn.execute("SELECT id, photo_file, sync_version FROM vehicules WHERE uuid=?",
                            (vuuid,)).fetchone()

    if photo_file is None:
        photo_file = photo_file_name(data.get("photo"))
        if existing is not None and data.get("photo") and \
                photo_id_for(existing["photo_file"], photos_dir) == data.get("photo"):
            photo_file = existing["photo_file"]  # même image, déjà présente

    version = int(record.get("version") or 0)
    if existing is not None:
        vid = int(existing["id"])
        version = max(version, int(existing["sync_version"] or 0))
        conn.execute("UPDATE vehicules SET {}, photo_file=? WHERE id=?".format(
            ", ".join("{}=?".format(f) for f in VEHICLE_FIELDS)),
            tuple(fields[f] for f in VEHICLE_FIELDS) + (photo_file, vid))
        for table in ("pleins", "entretiens", "preconisations", "vehicule_entretien_types"):
            conn.execute("DELETE FROM {} WHERE vehicule_id=?".format(table), (vid,))
        conn.execute("DELETE FROM entretien_types WHERE owner_vehicle_id=?", (vid,))
    else:
        cur = conn.execute("INSERT INTO vehicules(uuid, {}, photo_file) VALUES (?, {}, ?)".format(
            ", ".join(VEHICLE_FIELDS), ", ".join("?" for _ in VEHICLE_FIELDS)),
            (vuuid,) + tuple(fields[f] for f in VEHICLE_FIELDS) + (photo_file,))
        vid = int(cur.lastrowid)

    # Types propres (UUID conservé). Un UUID déjà pris ailleurs est anormal.
    own_ids = {}
    for t in data["types"]:
        tuuid = t.get("uuid")
        if not tuuid:
            raise BundleError("Type d'entretien sans identifiant.")
        clash = conn.execute("SELECT owner_vehicle_id FROM entretien_types WHERE uuid=?", (tuuid,)).fetchone()
        if clash is not None:
            raise BundleError("Type d'entretien déjà rattaché à un autre véhicule.")
        cur = conn.execute("INSERT INTO entretien_types(uuid, nom, owner_vehicle_id, period_km, "
                           "period_months, is_active) VALUES (?, ?, ?, ?, ?, ?)",
                           (tuuid, t.get("nom"), vid, t.get("period_km"), t.get("period_months"),
                            t.get("is_active")))
        own_ids[tuuid] = int(cur.lastrowid)

    def resolve(ref):
        if ref is None:
            return None
        if "own" in ref:
            if ref["own"] not in own_ids:
                raise BundleError("Référence de type inconnue.")
            return own_ids[ref["own"]]
        return _resolve_global_type(conn, ref["global"])

    for l in data["links"]:
        conn.execute("INSERT OR REPLACE INTO vehicule_entretien_types(vehicule_id, type_id, enabled) "
                     "VALUES (?, ?, ?)", (vid, resolve(l["type"]), l.get("enabled")))
    for p in data["pleins"]:
        conn.execute("INSERT INTO pleins(vehicule_id, {}) VALUES (?, {})".format(
            ", ".join(PLEIN_FIELDS), ", ".join("?" for _ in PLEIN_FIELDS)),
            (vid,) + tuple(p.get(f) for f in PLEIN_FIELDS))
    for e in data["entretiens"]:
        conn.execute("INSERT INTO entretiens(vehicule_id, type_id, {}) VALUES (?, ?, {})".format(
            ", ".join(ENTRETIEN_FIELDS), ", ".join("?" for _ in ENTRETIEN_FIELDS)),
            (vid, resolve(e.get("type"))) + tuple(e.get(f) for f in ENTRETIEN_FIELDS))
    for p in data["preconisations"]:
        conn.execute("INSERT INTO preconisations(vehicule_id, {}) VALUES (?, {})".format(
            ", ".join(PRECO_FIELDS), ", ".join("?" for _ in PRECO_FIELDS)),
            (vid,) + tuple(p.get(f) for f in PRECO_FIELDS))

    if vehicle_hash(conn, vid, photos_dir) != record["hash"]:
        raise BundleError("Le véhicule appliqué ne correspond pas au paquet reçu.")

    rev, hist = record_revision(record)
    conn.execute("UPDATE vehicules SET sync_version=?, updated_at=?, updated_by=?, sync_base_hash=?, "
                 "sync_rev=?, sync_history=?, sync_rev_hash=? WHERE id=?",
                 (version, record.get("updated_at"), record.get("updated_by"), record["hash"],
                  rev, history_text(hist), record["hash"], vid))
    conn.execute("DELETE FROM sync_tombstones WHERE uuid=?", (vuuid,))
    return vid


def set_base_hash(conn: sqlite3.Connection, vehicle_uuid: str, base_hash: str | None) -> None:
    """Mémorise l'empreinte du dernier état commun (sans toucher la version)."""
    conn.execute("UPDATE vehicules SET sync_base_hash=? WHERE uuid=?", (base_hash, vehicle_uuid))


def clone_record_as_new_vehicle(record: dict, name_suffix: str) -> dict:
    """Copie d'un enregistrement sous de nouveaux UUID (choix « conserver les deux »).

    Le véhicule et ses types propres reçoivent de nouveaux identifiants ; le
    suffixe est ajouté au nom du véhicule. Le résultat est un nouvel
    enregistrement valide (empreinte recalculée, version remise à zéro).
    """
    import copy
    import uuid as uuid_mod

    validate_record(record)
    data = copy.deepcopy(record["data"])
    new_uuid = str(uuid_mod.uuid4())
    type_map = {t["uuid"]: str(uuid_mod.uuid4()) for t in data["types"]}

    def remap(ref):
        if ref and "own" in ref:
            return {"own": type_map[ref["own"]]}
        return ref

    data["uuid"] = new_uuid
    nom = data["vehicle"].get("nom") or ""
    data["vehicle"]["nom"] = norm_value((nom + " " + name_suffix).strip())
    data["types"] = sorted((dict(t, uuid=type_map[t["uuid"]]) for t in data["types"]),
                           key=lambda t: t["uuid"])
    data["links"] = _sorted_items([dict(l, type=remap(l["type"])) for l in data["links"]])
    data["entretiens"] = _sorted_items([dict(e, type=remap(e.get("type"))) for e in data["entretiens"]])
    return {
        "uuid": new_uuid,
        "version": 0,
        "updated_at": record.get("updated_at"),
        "updated_by": record.get("updated_by"),
        "hash": bundle_hash(data),
        "base_hash": None,
        "rev": new_rev(),
        "history": [],
        "data": data,
    }
