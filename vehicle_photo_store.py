#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Enregistrement des photos véhicule sous un nom indépendant de l'ID SQLite.

Les photos sont nommées d'après leur contenu : P<16 hexa du SHA-256>.png.
Le même nom désigne donc la même image sur tous les postes, ce qui évite
qu'une photo en écrase une autre lors d'une synchronisation.
Les anciens noms V<ID>.png restent valables.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile

# Noms de fichiers créés par Garage (seuls candidats au nettoyage des orphelines).
GARAGE_PHOTO_RE = re.compile(r"^(V\d+|P[0-9a-f]{16})\.png$")

ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp"}


def photo_name_for_file(path: str) -> str:
    """Nom de stockage d'un fichier PNG d'après son contenu."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return "P{}.png".format(h.hexdigest()[:16])


def store_vehicle_photo(src_path: str, photos_dir: str) -> str:
    """Convertit l'image en PNG dans photos_dir et retourne le nom stocké en base."""
    ext_l = os.path.splitext(os.path.basename(src_path))[1].lower()
    if ext_l not in ALLOWED_EXTENSIONS:
        raise ValueError("Format non supporté. Veuillez choisir une image PNG, JPG/JPEG ou BMP.")

    os.makedirs(photos_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".photo-", suffix=".png", dir=photos_dir)
    os.close(fd)
    try:
        try:
            # Pillow est déjà utilisé dans l'application (Image/ImageTk).
            from PIL import Image, ImageOps  # type: ignore
            img = Image.open(src_path)
            # Corrige l'orientation EXIF (souvent utile pour les JPG)
            try:
                img = ImageOps.exif_transpose(img)
            except Exception:
                pass
            img = img.convert("RGBA")
            img.save(tmp_path, format="PNG", optimize=True)
        except Exception:
            # Repli minimal : si ce n'est pas un PNG, Tkinter ne pourra pas le lire.
            if ext_l != ".png":
                raise ValueError("Impossible de convertir l'image. Veuillez installer Pillow ou utiliser un PNG.")
            shutil.copyfile(src_path, tmp_path)

        out_name = photo_name_for_file(tmp_path)
        os.replace(tmp_path, os.path.join(photos_dir, out_name))
        return out_name
    except Exception:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise
