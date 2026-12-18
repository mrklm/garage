#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Préférences propres à chaque poste (hors base de données).

Le fichier garage-settings.json n'est jamais inclus dans l'export zip :
l'identité du poste (UUID) ne doit pas être copiée d'une machine à l'autre.
"""

from __future__ import annotations

import json
import os
import re
import socket
import uuid
from datetime import datetime

import app_paths

SETTINGS_FILENAME = "garage-settings.json"
SETTINGS_FORMAT = 1


def settings_path() -> str:
    return os.path.join(app_paths.USER_DIR, SETTINGS_FILENAME)


def default_poste_name() -> str:
    """Nom lisible par défaut, dérivé du nom de la machine."""
    try:
        host = socket.gethostname().split(".")[0]
    except Exception:
        host = ""
    slug = re.sub(r"[^a-z0-9]+", "-", host.lower()).strip("-")
    return slug or "poste"


def _defaults() -> dict:
    return {
        "format": SETTINGS_FORMAT,
        "poste_uuid": str(uuid.uuid4()),
        "poste_name": default_poste_name(),
        "exchange_dir": None,
        "last_sync": None,
    }


def save_settings(data: dict, path: str | None = None) -> None:
    """Écriture atomique : fichier temporaire, fsync, puis renommage."""
    path = path or settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def load_settings(path: str | None = None) -> dict:
    """Charge les préférences ; crée l'identité du poste au premier appel.

    Un fichier illisible est mis de côté (renommé) puis recréé.
    """
    path = path or settings_path()
    data = None
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("format inattendu")
        except Exception:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            try:
                os.replace(path, "{}.illisible-{}".format(path, stamp))
            except OSError:
                pass
            data = None

    changed = data is None
    data = data or {}
    for key, value in _defaults().items():
        if key not in data or (key in ("poste_uuid", "poste_name") and not data.get(key)):
            data[key] = value
            changed = True

    if changed:
        try:
            save_settings(data, path)
        except OSError:
            pass  # l'appli continue ; l'enregistrement sera retenté plus tard
    return data


def get_poste_identity(path: str | None = None) -> tuple[str, str]:
    """Retourne (poste_uuid, poste_name)."""
    data = load_settings(path)
    return str(data["poste_uuid"]), str(data["poste_name"])
