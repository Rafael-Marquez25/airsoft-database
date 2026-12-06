import os
import secrets
import sqlite3
import unicodedata
from contextlib import closing
from pathlib import Path

from flask import current_app, g


MIGRATIONS = (
    (
        "CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
        """CREATE TABLE profiles (
               id INTEGER PRIMARY KEY CHECK (id BETWEEN 1 AND 3), name TEXT NOT NULL
           )""",
        """CREATE TABLE items (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               profile_id INTEGER REFERENCES profiles(id),
               name TEXT NOT NULL, brand TEXT NOT NULL, model TEXT NOT NULL,
               color TEXT NOT NULL, location TEXT NOT NULL, location_updated_at TEXT,
               notes TEXT NOT NULL
           )""",
        "CREATE INDEX items_by_profile ON items(profile_id)",
        """CREATE TABLE tags (
               id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE
           )""",
        """CREATE TABLE item_tags (
               item_id INTEGER REFERENCES items(id) ON DELETE CASCADE,
               tag_id INTEGER REFERENCES tags(id) ON DELETE CASCADE,
               PRIMARY KEY (item_id, tag_id)
           )""",
        "CREATE INDEX items_by_tag ON item_tags(tag_id)",
        """CREATE TABLE photos (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
               image BLOB NOT NULL, thumbnail BLOB NOT NULL
           )""",
        "CREATE INDEX photos_by_item ON photos(item_id)",
        """CREATE TABLE checklist_steps (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               profile_id INTEGER NOT NULL REFERENCES profiles(id),
               phase TEXT NOT NULL CHECK (phase IN ('antes', 'despues')),
               label TEXT NOT NULL, position INTEGER NOT NULL,
               checked INTEGER NOT NULL DEFAULT 0 CHECK (checked IN (0, 1))
           )""",
        "CREATE INDEX checklist_order ON checklist_steps(profile_id, phase, position)",
        "CREATE TABLE links (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, url TEXT NOT NULL)",
        "INSERT INTO profiles (id, name) VALUES (1, 'Perfil 1'), (2, 'Perfil 2'), (3, 'Perfil 3')",
    ),
    (
        """ALTER TABLE items ADD COLUMN is_shared_item INTEGER NOT NULL DEFAULT 0
           CHECK (is_shared_item IN (0, 1) AND (is_shared_item = 0 OR profile_id IS NULL))""",
        """ALTER TABLE items ADD COLUMN is_replica INTEGER
           GENERATED ALWAYS AS (profile_id IS NULL AND is_shared_item = 0) VIRTUAL""",
        """CREATE TABLE replica_items (
               replica_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
               item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
               PRIMARY KEY (replica_id, item_id),
               CHECK (replica_id != item_id)
           )""",
        "CREATE INDEX replicas_by_item ON replica_items(item_id)",
    ),
    (
        # Preserve the replica links for the previous release in case deploy rolls back.
        """CREATE TABLE item_components (
               parent_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
               item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
               PRIMARY KEY (parent_id, item_id),
               CHECK (parent_id != item_id)
           )""",
        "CREATE INDEX component_parents_by_item ON item_components(item_id)",
        """CREATE VIEW item_relationships AS
           SELECT replica_id AS parent_id, item_id FROM replica_items
           UNION ALL SELECT parent_id, item_id FROM item_components""",
    ),
)


def fold(value):
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def database_path():
    return Path(os.environ.get("AIRSOFT_STATE_DIR", ".local")) / "inventory.sqlite3"


def connect(path, mode="rw"):
    connection = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode={mode}", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.create_function("fold", 1, fold, deterministic=True)
    return connection


def version(connection):
    return connection.execute("PRAGMA user_version").fetchone()[0]


def migrate(path):
    Path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(connect(path, "rwc")) as connection, connection:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("BEGIN IMMEDIATE")
        applied = version(connection)
        for number, statements in enumerate(MIGRATIONS[applied:], start=applied + 1):
            for statement in statements:
                connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {number}")
        connection.execute(
            "INSERT OR IGNORE INTO settings VALUES ('session_secret', ?)",
            (secrets.token_urlsafe(48),),
        )


def get_db():
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(_error):
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


def get_setting(connection, key):
    row = connection.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None
