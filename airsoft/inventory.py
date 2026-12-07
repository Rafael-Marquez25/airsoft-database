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
ITEM_ANCESTORS = """WITH RECURSIVE ancestors(id) AS (
    SELECT ?
    UNION
    SELECT item_relationships.parent_id FROM item_relationships
    JOIN ancestors ON ancestors.id = item_relationships.item_id
)"""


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


def relationship_table(parent):
    if parent["is_replica"]:
        return "replica_items", "replica_id"
    return "item_components", "parent_id"


def insert_relationship(connection, parent, item_id):
    table, parent_column = relationship_table(parent)
    connection.execute(
        f"""INSERT INTO {table} ({parent_column}, item_id) VALUES (?, ?)
            ON CONFLICT ({parent_column}, item_id) DO NOTHING""",
        (parent["id"], item_id),
    )


def catalog_destination(is_replica, profile_id):
    if is_replica:
        return "replicas", url_for("inventory.replicas")
    if profile_id is not None:
        return "perfil", url_for("inventory.profile", profile_id=profile_id)
    return "global", url_for("inventory.catalog")


def render_catalog(section, title, profile=None):
    query = request.args.get("q", "").strip()[:160]
    tag_id = request.args.get("tag", type=int)
    conditions = []
    parameters = []
    if section == "replicas":
        conditions.append("items.is_replica = 1")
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
        f"""SELECT items.id, items.is_replica, items.name, items.brand, items.model, items.color,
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


def edit_form(item=None, profile=None, *, is_replica=False, related_to=None):
    item_id = item["id"] if item else None
    if item:
        is_replica = item["is_replica"]
    profile_id = profile["id"] if profile else None
    choose_profile = item is None and not is_replica and profile is None
    selected_profile = ""
    if choose_profile:
        if request.method == "POST":
            selected_profile = request.form.get("profile_id", "")
        elif related_to and related_to["profile_id"] is not None:
            selected_profile = str(related_to["profile_id"])
    tags = all_tags()
    selected = {tag["id"] for tag in tags_for_items().get(item_id, [])}
    values = dict(item) if item else {}
    error = None
    if request.method == "POST":
        values = item_values()
        selected = set(request.form.getlist("tag", type=int))
        connection = get_db()
        try:
            values = {
                key: text_field(key, label, limit, required=(key == "name"))
                for key, label, limit in ITEM_FIELDS
            }
            if selected_profile:
                owner = connection.execute("SELECT id FROM profiles WHERE id = ?", (selected_profile,)).fetchone()
                if owner is None:
                    raise ValueError("Elige un perfil o selecciona Compartido.")
                profile_id = owner["id"]
        except ValueError as exc:
            error = str(exc)
        else:
            with connection:
                if item_id is None:
                    cursor = connection.execute(
                        """INSERT INTO items
                           (profile_id, is_shared_item, name, brand, model, color, location, notes, location_updated_at)
                           VALUES (:profile_id, :is_shared_item, :name, :brand, :model, :color, :location, :notes,
                                   CASE WHEN :location != '' THEN strftime('%Y-%m-%dT%H:%M:%SZ', 'now') END)""",
                        {**values, "profile_id": profile_id, "is_shared_item": not is_replica and profile_id is None},
                    )
                    item_id = cursor.lastrowid
                    if related_to:
                        parent = get_item(related_to["id"])
                        insert_relationship(connection, parent, item_id)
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
            if related_to:
                flash("Ítem relacionado añadido.", "success")
                return redirect(url_for("inventory.detail", item_id=related_to["id"], _anchor="items"), code=303)
            flash("Ficha guardada.", "success")
            return redirect(url_for("inventory.detail", item_id=item_id), code=303)

    section, back = catalog_destination(is_replica, profile["id"] if profile else None)
    back_label = profile["name"] if profile else "Réplicas compartidas" if is_replica else "Inventario"
    if item:
        back, back_label = url_for("inventory.detail", item_id=item_id), "Volver a la ficha"
    if related_to:
        back = url_for("inventory.detail", item_id=related_to["id"], _anchor="items")
        back_label = related_to["name"]
        section, _ = catalog_destination(related_to["is_replica"], related_to["profile_id"])
    return render_template(
        "item_form.html", item=item, profile=profile, fields=ITEM_FIELDS, values=values,
        tags=tags, selected=selected, error=error, section=section, back=back, back_label=back_label,
        is_replica=is_replica, related_to=related_to, choose_profile=choose_profile, selected_profile=selected_profile,
    ), 400 if error else 200


@bp.route("/items/nuevo", methods=["GET", "POST"])
def new_item():
    return edit_form()


@bp.route("/replicas/nueva", methods=["GET", "POST"])
def new_replica():
    return edit_form(is_replica=True)


@bp.route("/perfiles/<int:profile_id>/equipo/nuevo", methods=["GET", "POST"])
def new_equipment(profile_id):
    return edit_form(profile=get_profile(profile_id))


@bp.route("/fichas/<int:parent_id>/items/nuevo", methods=["GET", "POST"])
def new_related_item(parent_id):
    return edit_form(related_to=get_item(parent_id))


@bp.get("/fichas/<int:item_id>")
def detail(item_id):
    item = get_item(item_id)
    owner = get_profile(item["profile_id"]) if item["profile_id"] else None
    connection = get_db()
    photos = connection.execute("SELECT id FROM photos WHERE item_id = ? ORDER BY id", (item_id,)).fetchall()
    rows = connection.execute(
        f"""{ITEM_ANCESTORS}
            SELECT items.id, items.name, items.model, items.location, profiles.name AS owner,
                   item_relationships.item_id IS NOT NULL AS linked,
                   (SELECT min(id) FROM photos WHERE photos.item_id = item_relationships.item_id) AS cover
            FROM items LEFT JOIN profiles ON profiles.id = items.profile_id
            LEFT JOIN item_relationships ON item_relationships.item_id = items.id AND item_relationships.parent_id = ?
            WHERE items.is_replica = 0 AND items.id NOT IN (SELECT id FROM ancestors)
            ORDER BY fold(items.name), items.id""",
        (item_id, item_id),
    ).fetchall()
    related_items = [row for row in rows if row["linked"]]
    available_items = [row for row in rows if not row["linked"]]
    related_parents = connection.execute(
        """SELECT items.id, items.name FROM item_relationships
           JOIN items ON items.id = item_relationships.parent_id
           WHERE item_relationships.item_id = ? ORDER BY fold(items.name), items.id""",
        (item_id,),
    ).fetchall()
    section, back = catalog_destination(item["is_replica"], item["profile_id"])
    return render_template(
        "item.html", item=item, profile=owner, photos=photos, tags=tags_for_items().get(item_id, []),
        section=section, back=back, related_items=related_items, available_items=available_items,
        related_parents=related_parents,
    )


@bp.post("/fichas/<int:parent_id>/items/vincular")
def link_item(parent_id):
    item_id = request.form.get("item_id", "")
    connection = get_db()
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        parent = get_item(parent_id)
        item = connection.execute("SELECT id, is_replica FROM items WHERE id = ?", (item_id,)).fetchone()
        if item is None or item["is_replica"]:
            abort(400, description="Elige un ítem del inventario para vincularlo a esta ficha.")
        ancestor = connection.execute(
            f"{ITEM_ANCESTORS} SELECT 1 FROM ancestors WHERE id = ?", (parent_id, item["id"]),
        ).fetchone()
        if ancestor:
            abort(400, description="Ese vínculo crearía una relación circular.")
        insert_relationship(connection, parent, item["id"])
    flash("Ítem vinculado.", "success")
    return redirect(url_for("inventory.detail", item_id=parent_id, _anchor="items"), code=303)


@bp.post("/fichas/<int:parent_id>/items/<int:item_id>/desvincular")
def unlink_item(parent_id, item_id):
    table, parent_column = relationship_table(get_item(parent_id))
    connection = get_db()
    with connection:
        cursor = connection.execute(
            f"DELETE FROM {table} WHERE {parent_column} = ? AND item_id = ?", (parent_id, item_id),
        )
        if not cursor.rowcount:
            abort(404)
    flash("Vínculo eliminado.", "success")
    return redirect(url_for("inventory.detail", item_id=parent_id, _anchor="items"), code=303)


@bp.route("/fichas/<int:item_id>/editar", methods=["GET", "POST"])
def edit(item_id):
    item = get_item(item_id)
    owner = get_profile(item["profile_id"]) if item["profile_id"] else None
    return edit_form(item=item, profile=owner)


@bp.post("/fichas/<int:item_id>/eliminar")
def delete(item_id):
    connection = get_db()
    with connection:
        item = connection.execute("DELETE FROM items WHERE id = ? RETURNING profile_id, is_replica", (item_id,)).fetchone()
        if item is None:
            abort(404)
    flash("Ficha eliminada.", "success")
    _, destination = catalog_destination(item["is_replica"], item["profile_id"])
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
    get_item(item_id)
    try:
        image, thumbnail = make_images(request.files.get("photo"))
    except ValueError as error:
        flash(str(error), "error")
    else:
        connection = get_db()
        with connection:
            cursor = connection.execute(
                """INSERT INTO photos (item_id, image, thumbnail)
                   SELECT id, ?, ? FROM items WHERE id = ?""",
                (image, thumbnail, item_id),
            )
            if not cursor.rowcount:
                abort(404)
        flash("Foto añadida.", "success")
    return redirect(url_for("inventory.detail", item_id=item_id, _anchor="fotos"), code=303)


@bp.get("/fichas/<int:item_id>/fotos/<int:photo_id>", defaults={"thumbnail": False})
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
