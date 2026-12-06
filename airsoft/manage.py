import argparse
import getpass
import os
import secrets
import sqlite3
import warnings
from contextlib import closing
from pathlib import Path

from werkzeug.security import generate_password_hash

from .db import MIGRATIONS, connect, database_path, get_setting, migrate, version


def set_password(path):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        password = getpass.getpass("Nueva contraseña de Administración (mínimo 12 caracteres): ")
        if not 12 <= len(password) <= 256:
            raise ValueError("La contraseña debe tener entre 12 y 256 caracteres.")
        if password != getpass.getpass("Repite la contraseña: "):
            raise ValueError("Las contraseñas no coinciden.")

    password_hash = generate_password_hash(password, method="pbkdf2:sha256:600000")
    with closing(connect(path)) as connection, connection:
        connection.executemany(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (("admin_password_hash", password_hash), ("admin_session_version", secrets.token_urlsafe(32))),
        )


def backup(path, destination):
    destination = Path(destination)
    fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        with closing(connect(path, "ro")) as source, closing(sqlite3.connect(destination)) as output:
            source.backup(output)
            output.execute("PRAGMA journal_mode = DELETE")
            if output.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("La copia de SQLite no supera la comprobación de integridad.")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description="Mantenimiento de Airsoft Database")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("migrate", "has-admin", "set-admin-password", "schema-version", "database-version"):
        commands.add_parser(name)
    commands.add_parser("backup").add_argument("destination")
    args = parser.parse_args()
    path = database_path()

    try:
        if args.command == "migrate":
            migrate(path)
        elif args.command == "has-admin":
            with closing(connect(path, "ro")) as connection:
                return 0 if get_setting(connection, "admin_password_hash") else 1
        elif args.command == "set-admin-password":
            set_password(path)
        elif args.command == "schema-version":
            print(len(MIGRATIONS))
        elif args.command == "database-version":
            with closing(connect(path, "ro")) as connection:
                print(version(connection))
        elif args.command == "backup":
            backup(path, args.destination)
    except (getpass.GetPassWarning, EOFError):
        parser.exit(2, "Se necesita un terminal interactivo para configurar la contraseña.\n")
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(2, f"{error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
