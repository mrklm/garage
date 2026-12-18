#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Sauvegardes horodatées de garage.db (API backup SQLite) avec rotation."""

from __future__ import annotations

import os
import re
import sqlite3
from datetime import datetime

DEFAULT_KEEP = 10


def backups_dir_for(db_path: str) -> str:
    """Dossier des sauvegardes, à côté de la base."""
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), "backups")


def _check_backup(path: str) -> None:
    conn = sqlite3.connect(path)
    try:
        row = conn.execute("PRAGMA quick_check").fetchone()
    finally:
        conn.close()
    if row is None or str(row[0]).lower() != "ok":
        raise RuntimeError("La sauvegarde créée est invalide.")


def _rotate(backups_dir: str, prefix: str, keep: int) -> None:
    pattern = re.compile(r"^" + re.escape(prefix) + r"-(\d{8}-\d{6})(?:-(\d{6}))?\.db$")
    try:
        found = []
        for name in os.listdir(backups_dir):
            m = pattern.match(name)
            if m:
                found.append(((m.group(1), int(m.group(2) or 0)), name))
    except OSError:
        return
    names = [name for _key, name in sorted(found)]
    for name in names[:-keep] if keep > 0 else names:
        try:
            os.remove(os.path.join(backups_dir, name))
        except OSError:
            pass


def backup_database(conn: sqlite3.Connection, db_path: str, prefix: str,
                    keep: int = DEFAULT_KEEP) -> str:
    """Copie la base ouverte par `conn` dans backups/<prefix>-<horodatage>.db.

    La copie est vérifiée (quick_check) puis seules les `keep` dernières
    sauvegardes de ce préfixe sont conservées. Lève une exception en cas d'échec :
    l'appelant ne doit alors rien modifier.
    """
    backups_dir = backups_dir_for(db_path)
    os.makedirs(backups_dir, exist_ok=True)

    # Horodatage à la microseconde : l'ordre des noms suit l'ordre de création.
    dst_path = ""
    while not dst_path or os.path.exists(dst_path):
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        dst_path = os.path.join(backups_dir, "{}-{}.db".format(prefix, stamp))

    tmp_path = dst_path + ".tmp"
    dst = sqlite3.connect(tmp_path)
    try:
        conn.backup(dst)
    finally:
        dst.close()
    try:
        _check_backup(tmp_path)
        os.replace(tmp_path, dst_path)
    except Exception:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise

    _rotate(backups_dir, prefix, keep)
    return dst_path
