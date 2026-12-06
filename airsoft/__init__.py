import os
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime
from hmac import compare_digest
from zoneinfo import ZoneInfo

from flask import Flask, abort, render_template, request, session

from . import admin, checklists, db, inventory


def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


def create_app(config=None):
    app = Flask(__name__)
    app.config.from_mapping(
        DATABASE=db.database_path(),
        MAX_CONTENT_LENGTH=12 * 1024 * 1024,
        SESSION_COOKIE_NAME="airsoft_session",
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("AIRSOFT_SECURE_COOKIES") == "1",
        PERMANENT_SESSION_LIFETIME=8 * 60 * 60,
    )
    if config:
        app.config.update(config)
    with closing(db.connect(app.config["DATABASE"])) as connection:
        app.secret_key = db.get_setting(connection, "session_secret")
    if not app.secret_key:
        raise RuntimeError("Inicializa la base de datos con python3 -m airsoft.manage migrate.")

    app.register_blueprint(inventory.bp)
    app.register_blueprint(checklists.bp)
    app.register_blueprint(admin.bp)
    app.teardown_appcontext(db.close_db)

    @app.before_request
    def check_csrf():
        if request.method == "POST":
            expected = session.get("csrf_token", "")
            received = request.form.get("csrf_token", "")
            if not expected or not compare_digest(expected.encode(), received.encode()):
                abort(400, description="El formulario ha caducado. Recarga la página y vuelve a intentarlo.")

    @app.after_request
    def response_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        if response.mimetype == "text/html":
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.context_processor
    def navigation():
        profiles = db.get_db().execute("SELECT id, name FROM profiles ORDER BY id").fetchall()
        return {"profiles": profiles, "csrf_token": csrf_token}

    @app.template_filter("local_date")
    def local_date(value):
        recorded = datetime.fromisoformat(value)
        return recorded.astimezone(ZoneInfo("Europe/Madrid")).strftime("%d/%m/%Y")

    @app.get("/healthz")
    def health():
        try:
            connection = db.get_db()
            if db.version(connection) >= len(db.MIGRATIONS):
                total = connection.execute("SELECT count(*) FROM profiles").fetchone()[0]
                if total == 3 and db.get_setting(connection, "admin_password_hash"):
                    return {"status": "ok"}
        except sqlite3.Error:
            app.logger.exception("No se pudo consultar la base de datos")
        return {"status": "unavailable"}, 503

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def error_page(error):
        messages = {
            400: error.description,
            403: "Entra en Administración para cambiar esta configuración.",
            404: "No se encuentra la página o la ficha solicitada.",
            413: "La solicitud es demasiado grande. Puedes subir una foto de hasta 10 MiB cada vez.",
        }
        return render_template("error.html", message=messages[error.code], code=error.code), error.code

    return app
