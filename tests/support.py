# -*- coding: utf-8 -*-
"""Outils communs : base temporaire au schéma d'origine (v5.0.0)."""

import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

import app_paths
import database

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE_DB = os.path.join(ROOT, "data", "garage_empty.db")


class TempDbTestCase(unittest.TestCase):
    """Chaque test dispose de sa propre copie de la base modèle."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="garage-test-", dir=app_paths.USER_DIR
                                       if os.path.isdir(app_paths.USER_DIR) else None)
        self.db_path = os.path.join(self.tmpdir, "garage.db")
        shutil.copy(TEMPLATE_DB, self.db_path)
        patcher = mock.patch.object(database, "DB_FILE", self.db_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.tmpdir, True)

    def connect(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def query(self, sql, params=()):
        conn = self.connect()
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def execute(self, sql, params=()):
        conn = self.connect()
        try:
            cur = conn.execute(sql, params)
            conn.commit()
            return cur.lastrowid
        finally:
            conn.close()

    def backups(self):
        d = os.path.join(self.tmpdir, "backups")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []
