import io
import warnings
from collections import defaultdict

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for
from PIL import Image, ImageOps

from .db import fold, get_db
from .forms import get_profile, text_field


bp = Blueprint("inventory", __name__)
ITEM_FIELDS = (
    ("name", "nombre", 120),
    ("brand", "marca", 100),
    ("model", "modelo exacto", 120),
    ("color", "color", 100),
    ("location", "última ubicación conocida", 160),
    ("notes", "notas", 3000),
)
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 32_000_000


def all_tags():
    return get_db().execute("SELECT id, name FROM tags ORDER BY name_key, id").fetchall()


def tags_for_items():
    grouped = defaultdict(list)
    rows = get_db().execute(
        """SELECT item_tags.item_id, tags.id, tags.name FROM item_tags
           JOIN tags ON tags.id = item_tags.tag_id ORDER BY tags.name_key, tags.id"""
    )
    for tag in rows:
        grouped[tag["item_id"]].append(tag)
    return grouped


def get_item(item_id):
    item = get_db().execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if item is None:
        abort(404)
    return item


def render_catalog(section, title, profile=None):
    query = request.args.get("q", "").strip()[:160]
    tag_id = request.args.get("tag", type=int)
    conditions = []
    parameters = []
    if section == "replicas":
        conditions.append("items.profile_id IS NULL")
    if profile:
        conditions.append("items.profile_id = ?")
        parameters.append(profile["id"])
    if tag_id is not None:
        conditions.append("EXISTS (SELECT 1 FROM item_tags WHERE item_id = items.id AND tag_id = ?)")
        parameters.append(tag_id)
    for word in fold(query).split():
        conditions.append(
            """(instr(fold(items.name || ' ' || items.brand || ' ' || items.model || ' ' ||
                          items.color || ' ' || items.location || ' ' || items.notes), ?) > 0
                OR EXISTS (SELECT 1 FROM item_tags JOIN tags ON tags.id = item_tags.tag_id
                           WHERE item_id = items.id AND instr(tags.name_key, ?) > 0))"""
        )
        parameters.extend((word, word))

    where = "WHERE " + " AND ".join(conditions) if conditions else ""
    items = get_db().execute(
        f"""SELECT items.id, items.profile_id, items.name, items.brand, items.model, items.color,
                  items.location, profiles.name AS owner,
                  (SELECT min(id) FROM photos WHERE item_id = items.id) AS cover
             FROM items LEFT JOIN profiles ON profiles.id = items.profile_id
             {where} ORDER BY fold(items.name), items.id""",
        parameters,
    ).fetchall()
    return render_template(
        "catalog.html", section=section, title=title, profile=profile, items=items,
        query=query, selected_tag=tag_id, tags=all_tags(), item_tags=tags_for_items(),
    )


@bp.get("/")
def catalog():
    return render_catalog("global", "Inventario")


@bp.get("/replicas")
def replicas():
    return render_catalog("replicas", "Réplicas compartidas")


@bp.get("/perfiles/<int:profile_id>")
def profile(profile_id):
    owner = get_profile(profile_id)
    return render_catalog("perfil", owner["name"], owner)


def item_values():
    return {key: request.form.get(key, "").strip()[:limit] for key, _, limit in ITEM_FIELDS}


def edit_form(item=None, profile=None):
    item_id = item["id"] if item else None
    tags = all_tags()
    selected = {tag["id"] for tag in tags_for_items().get(item_id, [])}
    values = dict(item) if item else {}
    error = None
    if request.method == "POST":
        values = item_values()
        selected = set(request.form.getlist("tag", type=int))
        try:
            values = {
                key: text_field(key, label, limit, required=(key == "name"))
                for key, label, limit in ITEM_FIELDS
            }
        except ValueError as exc:
            error = str(exc)
        else:
            connection = get_db()
            with connection:
                if item_id is None:
                    cursor = connection.execute(
                        """INSERT INTO items
                           (profile_id, name, brand, model, color, location, notes, location_updated_at)
                           VALUES (:profile_id, :name, :brand, :model, :color, :location, :notes,
                                   CASE WHEN :location != '' THEN strftime('%Y-%m-%dT%H:%M:%SZ', 'now') END)""",
                        {**values, "profile_id": profile["id"] if profile else None},
                    )
                    item_id = cursor.lastrowid
                else:
                    cursor = connection.execute(
                        """UPDATE items SET name = :name, brand = :brand, model = :model, color = :color,
                                  location = :location, notes = :notes,
                                  location_updated_at = CASE
                                      WHEN :location = '' THEN NULL
                                      WHEN :location != location THEN strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                                      ELSE location_updated_at END
                           WHERE id = :id""",
                        {**values, "id": item_id},
                    )
                    if not cursor.rowcount:
                        abort(404)
                    connection.execute("DELETE FROM item_tags WHERE item_id = ?", (item_id,))
                connection.executemany(
                    "INSERT INTO item_tags SELECT ?, id FROM tags WHERE id = ?",
                    ((item_id, tag_id) for tag_id in selected),
                )
            flash("Ficha guardada.", "success")
            return redirect(url_for("inventory.detail", item_id=item_id), code=303)

    return render_template(
        "item_form.html", item=item, profile=profile, fields=ITEM_FIELDS, values=values,
        tags=tags, selected=selected, error=error, section="perfil" if profile else "replicas",
    ), 400 if error else 200


@bp.route("/replicas/nueva", methods=["GET", "POST"])
def new_replica():
    return edit_form()


@bp.route("/perfiles/<int:profile_id>/equipo/nuevo", methods=["GET", "POST"])
def new_equipment(profile_id):
    return edit_form(profile=get_profile(profile_id))


@bp.get("/fichas/<int:item_id>")
def detail(item_id):
    item = get_item(item_id)
    owner = get_profile(item["profile_id"]) if item["profile_id"] else None
    photos = get_db().execute("SELECT id FROM photos WHERE item_id = ? ORDER BY id", (item_id,)).fetchall()
    return render_template(
        "item.html", item=item, profile=owner, photos=photos, tags=tags_for_items().get(item_id, []),
        section="perfil" if owner else "replicas",
    )


@bp.route("/fichas/<int:item_id>/editar", methods=["GET", "POST"])
def edit(item_id):
    item = get_item(item_id)
    owner = get_profile(item["profile_id"]) if item["profile_id"] else None
    return edit_form(item=item, profile=owner)


@bp.post("/fichas/<int:item_id>/eliminar")
def delete(item_id):
    connection = get_db()
    with connection:
        item = connection.execute("DELETE FROM items WHERE id = ? RETURNING profile_id", (item_id,)).fetchone()
        if item is None:
            abort(404)
    flash("Ficha eliminada.", "success")
    destination = url_for("inventory.profile", profile_id=item["profile_id"]) if item["profile_id"] else url_for("inventory.replicas")
    return redirect(destination, code=303)


def make_images(upload):
    if not upload or not upload.filename:
        raise ValueError("Elige una imagen JPEG, PNG o WebP.")
    content = upload.stream.read(MAX_IMAGE_BYTES + 1)
    if len(content) > MAX_IMAGE_BYTES:
        raise ValueError("Cada foto admite hasta 10 MiB.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(content), formats=("JPEG", "PNG", "WEBP")) as source:
                if source.width * source.height > MAX_IMAGE_PIXELS:
                    raise ValueError("La foto admite hasta 32 megapíxeles.")
                source.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
                image = ImageOps.exif_transpose(source)
                if image.mode not in ("RGB", "RGBA"):
                    image = image.convert("RGBA" if "transparency" in image.info or "A" in image.getbands() else "RGB")
                output = io.BytesIO()
                image.save(output, "WEBP", quality=88)
                image.thumbnail((480, 480), Image.Resampling.LANCZOS)
                thumb = io.BytesIO()
                image.save(thumb, "WEBP", quality=83)
                return output.getvalue(), thumb.getvalue()
    except (OSError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ValueError("Usa una foto válida en formato JPEG, PNG o WebP.") from exc


@bp.post("/fichas/<int:item_id>/fotos")
def upload_photo(item_id):
    if get_item(item_id)["profile_id"] is not None:
        abort(404)
    try:
        image, thumbnail = make_images(request.files.get("photo"))
    except ValueError as error:
        flash(str(error), "error")
    else:
        connection = get_db()
        with connection:
            cursor = connection.execute(
                """INSERT INTO photos (item_id, image, thumbnail)
                   SELECT id, ?, ? FROM items WHERE id = ? AND profile_id IS NULL""",
                (image, thumbnail, item_id),
            )
            if not cursor.rowcount:
                abort(404)
        flash("Foto añadida.", "success")
    return redirect(url_for("inventory.detail", item_id=item_id, _anchor="fotos"), code=303)


@bp.get("/fichas/<int:item_id>/fotos/<int:photo_id>")
@bp.get("/fichas/<int:item_id>/fotos/<int:photo_id>/miniatura", defaults={"thumbnail": True})
def photo(item_id, photo_id, thumbnail=False):
    column = "thumbnail" if thumbnail else "image"
    row = get_db().execute(f"SELECT {column} FROM photos WHERE item_id = ? AND id = ?", (item_id, photo_id)).fetchone()
    if row is None:
        abort(404)
    return send_file(io.BytesIO(row[column]), mimetype="image/webp", max_age=0)


@bp.post("/fichas/<int:item_id>/fotos/<int:photo_id>/eliminar")
def delete_photo(item_id, photo_id):
    connection = get_db()
    with connection:
        cursor = connection.execute("DELETE FROM photos WHERE item_id = ? AND id = ?", (item_id, photo_id))
        if not cursor.rowcount:
            abort(404)
    flash("Foto eliminada.", "success")
    return redirect(url_for("inventory.detail", item_id=item_id, _anchor="fotos"), code=303)
