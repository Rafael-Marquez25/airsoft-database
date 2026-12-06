from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from .db import get_db
from .forms import get_profile, text_field


bp = Blueprint("checklists", __name__)
PHASES = {"antes": "Antes de salir", "despues": "Al volver"}


@bp.get("/perfiles/<int:profile_id>/checklists")
@bp.get("/perfiles/<int:profile_id>/checklists/<phase>")
def show(profile_id, phase="antes"):
    owner = get_profile(profile_id)
    if phase not in PHASES:
        abort(404)
    steps = get_db().execute(
        """SELECT id, label, checked FROM checklist_steps
           WHERE profile_id = ? AND phase = ? ORDER BY position""",
        (profile_id, phase),
    ).fetchall()
    return render_template(
        "checklists.html", profile=owner, section="perfil", phase=phase,
        phases=PHASES, steps=steps, completed=sum(step["checked"] for step in steps),
    )


@bp.post("/perfiles/<int:profile_id>/checklists/<phase>")
def update(profile_id, phase):
    get_profile(profile_id)
    if phase not in PHASES:
        abort(404)
    connection = get_db()
    scope = (profile_id, phase)
    action = request.form.get("action")
    step_id = request.form.get("step_id", type=int)
    destination = url_for("checklists.show", profile_id=profile_id, phase=phase)

    try:
        label = text_field("label", "el nombre del paso", 160) if action in ("add", "rename") else None
    except ValueError as error:
        flash(str(error), "error")
        return redirect(destination, code=303)

    with connection:
        if action == "add":
            connection.execute(
                """INSERT INTO checklist_steps (profile_id, phase, label, position)
                   SELECT ?, ?, ?, coalesce(max(position), 0) + 1 FROM checklist_steps
                   WHERE profile_id = ? AND phase = ?""",
                (*scope, label, *scope),
            )
        elif action == "reset":
            connection.execute("UPDATE checklist_steps SET checked = 0 WHERE profile_id = ? AND phase = ?", scope)
        elif action == "move":
            move_step(connection, scope, step_id, request.form.get("direction"))
        else:
            where = "WHERE profile_id = ? AND phase = ? AND id = ?"
            if action == "rename":
                cursor = connection.execute(f"UPDATE checklist_steps SET label = ? {where}", (label, *scope, step_id))
            elif action == "toggle":
                checked = request.form.get("checked", type=int)
                if checked not in (0, 1):
                    abort(400, description="El estado del paso no es válido.")
                cursor = connection.execute(f"UPDATE checklist_steps SET checked = ? {where}", (checked, *scope, step_id))
            elif action == "delete":
                cursor = connection.execute(f"DELETE FROM checklist_steps {where}", (*scope, step_id))
            else:
                abort(400, description="Acción de checklist desconocida.")
            if not cursor.rowcount:
                abort(404)
    return redirect(destination, code=303)


def move_step(connection, scope, step_id, direction):
    if direction not in ("up", "down"):
        abort(400, description="Elige una dirección para mover el paso.")
    connection.execute("BEGIN IMMEDIATE")
    step = connection.execute(
        "SELECT position FROM checklist_steps WHERE profile_id = ? AND phase = ? AND id = ?",
        (*scope, step_id),
    ).fetchone()
    if step is None:
        abort(404)
    operator, order = ("<", "DESC") if direction == "up" else (">", "ASC")
    neighbor = connection.execute(
        f"""SELECT id, position FROM checklist_steps WHERE profile_id = ? AND phase = ?
            AND position {operator} ? ORDER BY position {order} LIMIT 1""",
        (*scope, step["position"]),
    ).fetchone()
    if neighbor:
        connection.executemany(
            "UPDATE checklist_steps SET position = ? WHERE id = ?",
            ((neighbor["position"], step_id), (step["position"], neighbor["id"])),
        )
