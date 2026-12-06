import sqlite3
from functools import wraps
from urllib.parse import urlsplit

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash

from .db import fold, get_db, get_setting
from .forms import get_profile, text_field


bp = Blueprint("admin", __name__)


def require_admin(view):
    @wraps(view)
    def protected(*args, **kwargs):
        entered = session.get("admin_version")
        if not entered or entered != get_setting(get_db(), "admin_session_version"):
            if request.method == "GET":
                return redirect(url_for("admin.login"))
            abort(403)
        return view(*args, **kwargs)

    return protected


@bp.route("/administracion/entrar", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        connection = get_db()
        credentials = dict(connection.execute(
            "SELECT key, value FROM settings WHERE key IN ('admin_password_hash', 'admin_session_version')"
        ))
        password = request.form.get("password", "")
        if not credentials:
            error = "Configura la contraseña desde la Raspberry con el instalador."
        elif len(password) <= 256 and check_password_hash(credentials["admin_password_hash"], password):
            session.clear()
            session["admin_version"] = credentials["admin_session_version"]
            session.permanent = True
            return redirect(url_for("admin.panel"), code=303)
        else:
            error = "La contraseña es incorrecta."
    return render_template("login.html", error=error, section="admin"), 401 if error else 200


@bp.post("/administracion/salir")
def logout():
    session.clear()
    return redirect(url_for("inventory.catalog"), code=303)


def links():
    return get_db().execute("SELECT id, title, url FROM links ORDER BY fold(title), id").fetchall()


@bp.get("/enlaces")
def useful_links():
    return render_template("links.html", links=links(), section="links")


@bp.get("/administracion")
@require_admin
def panel():
    tags = get_db().execute(
        """SELECT tags.id, tags.name, count(item_tags.item_id) AS usage FROM tags
           LEFT JOIN item_tags ON tags.id = item_tags.tag_id GROUP BY tags.id ORDER BY tags.name_key"""
    ).fetchall()
    return render_template("admin.html", section="admin", tags=tags, links=links())


@bp.post("/administracion/perfiles/<int:profile_id>")
@require_admin
def rename_profile(profile_id):
    get_profile(profile_id)
    connection = get_db()
    try:
        name = text_field("name", "el nombre del perfil", 60)
        with connection:
            connection.execute("UPDATE profiles SET name = ? WHERE id = ?", (name, profile_id))
    except ValueError as error:
        flash(str(error), "error")
    else:
        flash("Nombre guardado.", "success")
    return redirect(url_for("admin.panel", _anchor="perfiles"), code=303)


@bp.post("/administracion/etiquetas")
@bp.post("/administracion/etiquetas/<int:tag_id>")
@require_admin
def save_tag(tag_id=None):
    connection = get_db()
    try:
        name = text_field("name", "el nombre de la etiqueta", 48)
        name_key = fold(name)
        if not name_key:
            raise ValueError("Escribe un nombre de etiqueta válido.")
        with connection:
            if tag_id is None:
                connection.execute("INSERT INTO tags (name, name_key) VALUES (?, ?)", (name, name_key))
            else:
                cursor = connection.execute("UPDATE tags SET name = ?, name_key = ? WHERE id = ?", (name, name_key, tag_id))
                if not cursor.rowcount:
                    abort(404)
    except ValueError as error:
        flash(str(error), "error")
    except sqlite3.IntegrityError:
        flash("Ya existe una etiqueta con ese nombre.", "error")
    else:
        flash("Etiqueta guardada.", "success")
    return redirect(url_for("admin.panel", _anchor="etiquetas"), code=303)


@bp.post("/administracion/etiquetas/<int:tag_id>/eliminar")
@require_admin
def delete_tag(tag_id):
    connection = get_db()
    with connection:
        cursor = connection.execute("DELETE FROM tags WHERE id = ?", (tag_id,))
        if not cursor.rowcount:
            abort(404)
    flash("Etiqueta eliminada.", "success")
    return redirect(url_for("admin.panel", _anchor="etiquetas"), code=303)


def validated_url(value):
    try:
        parsed = urlsplit(value)
        if parsed.scheme in ("http", "https") and parsed.hostname and parsed.username is None:
            if not any(char.isspace() or ord(char) < 32 or char == "\\" for char in value):
                return value
    except ValueError:
        pass
    raise ValueError("Escribe un enlace válido que empiece por https:// o http://.")


@bp.post("/administracion/enlaces")
@bp.post("/administracion/enlaces/<int:link_id>")
@require_admin
def save_link(link_id=None):
    connection = get_db()
    try:
        title = text_field("title", "el título", 100)
        url = validated_url(text_field("url", "la dirección web", 2048))
        with connection:
            if link_id is None:
                connection.execute("INSERT INTO links (title, url) VALUES (?, ?)", (title, url))
            else:
                cursor = connection.execute("UPDATE links SET title = ?, url = ? WHERE id = ?", (title, url, link_id))
                if not cursor.rowcount:
                    abort(404)
    except ValueError as error:
        flash(str(error), "error")
    else:
        flash("Enlace guardado.", "success")
    return redirect(url_for("admin.panel", _anchor="enlaces"), code=303)


@bp.post("/administracion/enlaces/<int:link_id>/eliminar")
@require_admin
def delete_link(link_id):
    connection = get_db()
    with connection:
        cursor = connection.execute("DELETE FROM links WHERE id = ?", (link_id,))
        if not cursor.rowcount:
            abort(404)
    flash("Enlace eliminado.", "success")
    return redirect(url_for("admin.panel", _anchor="enlaces"), code=303)
