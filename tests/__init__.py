# -*- coding: utf-8 -*-
"""Tests de Garage.

Lancement depuis la racine du dépôt :
    python3 -m unittest discover -s tests -t .

Ce fichier isole les données AVANT tout import de l'application :
les tests ne touchent jamais la base réelle.
"""

import os
import sys
import tempfile

_TEST_DATA_HOME = tempfile.mkdtemp(prefix="garage-tests-")
os.environ["XDG_DATA_HOME"] = _TEST_DATA_HOME   # Linux
os.environ["HOME"] = _TEST_DATA_HOME            # macOS (~/Library/Application Support)
os.environ["APPDATA"] = _TEST_DATA_HOME         # Windows

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import app_paths  # noqa: E402

if not os.path.realpath(app_paths.USER_DIR).startswith(os.path.realpath(_TEST_DATA_HOME)):
    raise RuntimeError("Isolation des tests impossible : dossier de données inattendu.")
