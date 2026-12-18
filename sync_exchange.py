#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Dossier d'échange de la synchronisation multiposte.

Organisation :
    <racine>/garage/.garage-echange      fichier témoin (dossier activé)
    <racine>/garage/<poste>.json         écrit uniquement par ce poste
    <racine>/garage/photos/<id>.png      photos nommées d'après leur contenu

Règles :
- la racine n'est jamais créée (sur le Mac, un partage démonté laisserait
  sinon un dossier local à la place de /Volumes/Synchro) ;
- le dossier n'est utilisable que s'il contient le fichier témoin ;
- toutes les écritures passent par un fichier temporaire puis un renommage ;
- les fichiers illisibles ou étrangers sont ignorés sans erreur.
"""

from __future__ import annotations

import errno
import json
import os
import re
import shutil
import time
from datetime import datetime, timezone

from vehicle_photo_store import photo_name_for_file

EXCHANGE_SUBDIR = "garage"
MARKER_NAME = ".garage-echange"
PHOTOS_SUBDIR = "photos"
EXCHANGE_FORMAT = 1
STALE_TMP_SECONDS = 3600

_PHOTO_ID_RE = re.compile(r"^[0-9a-f]{16}$")


class ExchangeUnavailable(OSError):
    """Dossier d'échange absent, non activé ou inaccessible."""


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def exchange_dir(root: str) -> str:
    return os.path.join(root, EXCHANGE_SUBDIR)


def is_available(root) -> bool:
    """Vrai si la racine existe et contient un dossier d'échange activé."""
    if not root:
        return False
    try:
        return os.path.isdir(root) and os.path.isfile(os.path.join(exchange_dir(root), MARKER_NAME))
    except OSError:
        return False


def activate(root: str) -> str:
    """Crée garage/ et le fichier témoin dans une racine existante."""
    if not root or not os.path.isdir(root):
        raise ExchangeUnavailable(errno.ENOENT, "Le dossier choisi est introuvable.")
    d = exchange_dir(root)
    os.makedirs(os.path.join(d, PHOTOS_SUBDIR), exist_ok=True)
    marker = os.path.join(d, MARKER_NAME)
    if not os.path.isfile(marker):
        with open(marker, "w", encoding="utf-8") as f:
            f.write("Dossier d'échange de Garage. Ne pas modifier.\n")
    return d


def safe_file_name(poste_name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(poste_name or "").lower()).strip("-")
    return slug or "poste"


def is_ignored_name(name: str) -> bool:
    """Fichiers à ne jamais lire : Mac (._*, .DS_Store), temporaires, conflits Syncthing."""
    return (name.startswith(".") or name.endswith(".tmp") or ".sync-conflict-" in name
            or not name.endswith(".json"))


# ---------------------------------------------------------------- écriture

def _fsync_dir(path: str) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _replace(tmp: str, dst: str) -> None:
    """Renommage atomique ; repli si le partage refuse d'écraser la cible (SMB)."""
    try:
        os.replace(tmp, dst)
        return
    except OSError as exc:
        if not os.path.exists(dst) or exc.errno not in (errno.EEXIST, errno.EPERM, errno.EACCES, errno.EBUSY):
            raise
    os.remove(dst)
    os.rename(tmp, dst)


def atomic_write_bytes(dst: str, data: bytes) -> None:
    d = os.path.dirname(dst)
    tmp = os.path.join(d, "." + os.path.basename(dst) + ".tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        _replace(tmp, dst)
        _fsync_dir(d)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def atomic_copy(src: str, dst: str) -> None:
    d = os.path.dirname(dst)
    tmp = os.path.join(d, "." + os.path.basename(dst) + ".tmp")
    try:
        shutil.copyfile(src, tmp)
        with open(tmp, "rb+") as f:
            os.fsync(f.fileno())
        _replace(tmp, dst)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def cleanup_stale_tmp(root: str, max_age: float = STALE_TMP_SECONDS) -> int:
    """Supprime les temporaires abandonnés (écriture interrompue)."""
    removed = 0
    now = time.time()
    d = exchange_dir(root)
    for folder in (d, os.path.join(d, PHOTOS_SUBDIR)):
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for e in entries:
            if not (e.name.startswith(".") and e.name.endswith(".tmp")):
                continue
            try:
                if e.is_file(follow_symlinks=False) and now - e.stat().st_mtime > max_age:
                    os.remove(e.path)
                    removed += 1
            except OSError:
                pass
    return removed


def _payload_key(payload: dict) -> str:
    """Contenu comparable (sans la date de génération)."""
    rest = {k: v for k, v in payload.items() if k != "generated_at"}
    return json.dumps(rest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def write_own_file(root: str, poste_uuid: str, poste_name: str, payload: dict) -> bool:
    """Écrit <poste>.json si son contenu a changé. Retourne True si écrit.

    payload : vehicles, global_types, tombstones, app_version.
    Les anciens fichiers de ce poste (renommé) sont supprimés.
    """
    if not is_available(root):
        raise ExchangeUnavailable(errno.ENOENT, "Dossier d'échange indisponible.")
    d = exchange_dir(root)
    name = safe_file_name(poste_name) + ".json"
    path = os.path.join(d, name)
    existing = read_exchange_file(path)
    if existing is not None and existing.get("poste_uuid") != poste_uuid:
        # Un autre poste porte déjà ce nom : ne jamais écraser son fichier.
        name = "{}-{}.json".format(safe_file_name(poste_name), str(poste_uuid)[:8])
        path = os.path.join(d, name)
        existing = read_exchange_file(path)

    full = {
        "format": EXCHANGE_FORMAT,
        "poste_uuid": poste_uuid,
        "poste_name": poste_name,
        "generated_at": utc_now(),
    }
    full.update(payload)
    full["complete"] = True

    written = False
    if existing is None or _payload_key(existing) != _payload_key(full):
        atomic_write_bytes(path, json.dumps(full, ensure_ascii=False, indent=1).encode("utf-8"))
        written = True

    # Fichiers laissés par un ancien nom de ce même poste.
    for other in _list_json(d):
        if other == name:
            continue
        data = read_exchange_file(os.path.join(d, other))
        if data is not None and data.get("poste_uuid") == poste_uuid:
            try:
                os.remove(os.path.join(d, other))
            except OSError:
                pass
    return written


# ---------------------------------------------------------------- lecture

def _list_json(d: str) -> list:
    try:
        return sorted(n for n in os.listdir(d) if not is_ignored_name(n))
    except OSError:
        return []


def read_exchange_file(path: str):
    """Contenu d'un fichier de poste, ou None s'il est absent, incomplet ou invalide."""
    try:
        with open(path, "rb") as f:
            data = json.loads(f.read().decode("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("format") != EXCHANGE_FORMAT or data.get("complete") is not True:
        return None
    if not data.get("poste_uuid") or not isinstance(data.get("vehicles"), list):
        return None
    if not isinstance(data.get("global_types", []), list) or not isinstance(data.get("tombstones", []), list):
        return None
    return data


def read_remote_files(root: str, own_poste_uuid: str) -> list:
    """Fichiers des autres postes (un par UUID de poste, le plus récent)."""
    if not is_available(root):
        raise ExchangeUnavailable(errno.ENOENT, "Dossier d'échange indisponible.")
    d = exchange_dir(root)
    by_poste = {}
    for name in _list_json(d):
        data = read_exchange_file(os.path.join(d, name))
        if data is None or data["poste_uuid"] == own_poste_uuid:
            continue
        data["_file"] = name
        prev = by_poste.get(data["poste_uuid"])
        if prev is None or str(data.get("generated_at") or "") > str(prev.get("generated_at") or ""):
            by_poste[data["poste_uuid"]] = data
    return [by_poste[k] for k in sorted(by_poste)]


# ---------------------------------------------------------------- photos

def photo_path(root: str, photo_id: str) -> str:
    if not _PHOTO_ID_RE.match(str(photo_id or "")):
        raise ValueError("Identifiant de photo invalide.")
    return os.path.join(exchange_dir(root), PHOTOS_SUBDIR, "{}.png".format(photo_id))


def has_photo(root: str, photo_id: str) -> bool:
    try:
        return os.path.isfile(photo_path(root, photo_id))
    except (OSError, ValueError):
        return False


def publish_photo(root: str, photo_id: str, src_path: str) -> bool:
    """Copie la photo locale dans le dossier d'échange si elle n'y est pas."""
    dst = photo_path(root, photo_id)
    if os.path.isfile(dst):
        return False
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    atomic_copy(src_path, dst)
    return True


def fetch_photo(root: str, photo_id: str, local_dir: str) -> str | None:
    """Copie la photo d'échange vers local_dir sous P<id>.png ; None si absente."""
    src = photo_path(root, photo_id)
    name = "P{}.png".format(photo_id)
    dst = os.path.join(local_dir, name)
    if os.path.isfile(dst):
        return name
    if not os.path.isfile(src):
        return None
    os.makedirs(local_dir, exist_ok=True)
    atomic_copy(src, dst)
    if photo_name_for_file(dst) != name:  # contenu incomplet ou altéré
        try:
            os.remove(dst)
        except OSError:
            pass
        return None
    return name
