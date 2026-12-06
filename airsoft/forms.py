from flask import abort, request

from .db import get_db


def text_field(key, label, limit, required=True):
    value = request.form.get(key, "").strip()
    if required and not value:
        raise ValueError(f"Escribe {label}.")
    if len(value) > limit:
        raise ValueError(f"El campo «{label}» admite hasta {limit} caracteres.")
    return value


def get_profile(profile_id):
    profile = get_db().execute("SELECT id, name FROM profiles WHERE id = ?", (profile_id,)).fetchone()
    if profile is None:
        abort(404)
    return profile
