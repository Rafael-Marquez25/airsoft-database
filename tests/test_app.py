import io
import re
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from airsoft import create_app, db
from airsoft.manage import backup, set_password


PASSWORD = "una contraseña de prueba"


class InventoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "inventory.sqlite3"
        db.migrate(self.path)
        with patch("airsoft.manage.getpass.getpass", side_effect=[PASSWORD, PASSWORD]):
            set_password(self.path)
        self.app = create_app({"DATABASE": self.path, "TESTING": True})
        self.client = self.app.test_client()

    def csrf(self, client):
        page = client.get("/administracion/entrar").get_data(as_text=True)
        return re.search(r'name="csrf_token" value="([^"]+)"', page)[1]

    def post(self, url, data=None, client=None):
        client = client or self.client
        return client.post(url, data={**(data or {}), "csrf_token": self.csrf(client)})

    def login(self):
        response = self.post("/administracion/entrar", {"password": PASSWORD})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.client.get("/administracion").status_code, 200)

    def add_item(self, name, profile=None, **fields):
        destination = f"/perfiles/{profile}/equipo/nuevo" if profile else "/replicas/nueva"
        response = self.post(destination, {"name": name, **fields})
        self.assertEqual(response.status_code, 303)
        return response.location

    def test_scoped_search_and_tag_filter(self):
        self.login()
        self.assertEqual(self.post("/administracion/etiquetas", {"name": "Óptica"}).status_code, 303)
        self.add_item("Réplica de prueba", brand="Marca A", model="A-123", color="Café", location="Armário", tag="1")
        self.add_item("Mis gafas", profile=1, model="V-20", color="Café", tag="1")
        self.add_item("Otras gafas", profile=2, color="Café")
        global_page = self.client.get("/?q=CAFE").get_data(as_text=True)
        for name in ("Réplica de prueba", "Mis gafas", "Otras gafas"):
            self.assertIn(name, global_page)
        scoped = self.client.get("/perfiles/1?q=cafe&tag=1").get_data(as_text=True)
        self.assertIn("Mis gafas", scoped)
        self.assertNotIn("Otras gafas", scoped)
        self.assertNotIn("Réplica de prueba", scoped)
        replica = self.client.get("/replicas?q=a-123+armario+optica&tag=1").get_data(as_text=True)
        self.assertIn("Réplica de prueba", replica)
        self.assertNotIn("Mis gafas", replica)
        self.assertEqual(self.client.get("/perfiles/9").status_code, 404)

    def test_item_entry_points_and_ownership(self):
        main = self.client.get("/").get_data(as_text=True)
        replicas = self.client.get("/replicas").get_data(as_text=True)
        self.assertIn('href="/items/nuevo"', main)
        self.assertNotIn('href="/replicas/nueva"', main)
        self.assertIn('href="/replicas/nueva"', replicas)
        self.assertNotIn('href="/items/nuevo"', replicas)

        shared = self.post("/items/nuevo", {"name": "Funda compartida", "color": "Verde"})
        personal = self.post("/items/nuevo", {"name": "Funda personal", "profile_id": "2"})
        self.assertEqual(shared.status_code, 303)
        self.assertEqual(personal.status_code, 303)
        self.assertEqual(self.post("/items/nuevo", {"name": "Perfil inexistente", "profile_id": "9"}).status_code, 400)
        main = self.client.get("/?q=funda").get_data(as_text=True)
        self.assertIn("Funda compartida", main)
        self.assertIn("Funda personal", main)
        self.assertIn("Ítem compartido", main)
        self.assertNotIn("Funda", self.client.get("/replicas").get_data(as_text=True))
        profile = self.client.get("/perfiles/2").get_data(as_text=True)
        self.assertIn("Funda personal", profile)
        self.assertNotIn("Funda compartida", profile)
        self.assertEqual(self.post(f"{shared.location}/eliminar").location, "/")

    def test_create_link_and_unlink_related_items(self):
        replica = self.add_item("Réplica de prueba")
        other = self.add_item("Otra réplica")
        accessory = self.add_item("Accesorio del perfil", profile=1)
        create = self.post(f"{replica}/items/nuevo", {"name": "Cargador de prueba", "location": "Cajón"})
        self.assertEqual(create.location, f"{replica}#items")
        page = self.client.get(replica).get_data(as_text=True)
        self.assertIn("Ítems relacionados", page)
        self.assertIn("Cargador de prueba", page)
        self.assertIn("Cajón", page)
        with closing(db.connect(self.path)) as connection:
            item_id = connection.execute("SELECT id FROM items WHERE name = 'Cargador de prueba'").fetchone()[0]
        linked = f"/fichas/{item_id}"
        self.assertIn("Vinculado a", self.client.get(linked).get_data(as_text=True))
        self.assertIn(f'href="{linked}#fotos"', page)
        self.assertIn('aria-label="Añadir foto de Cargador de prueba"', page)
        for color in ("olive", "gray"):
            photo = io.BytesIO()
            Image.new("RGB", (40, 30), color).save(photo, "PNG")
            photo.seek(0)
            saved = self.post(f"{linked}/fotos", {"photo": (photo, f"{color}.png")})
            self.assertEqual(saved.location, f"{linked}#fotos")
        gallery = self.client.get(linked).get_data(as_text=True)
        self.assertIn("Abrir foto 2 de Cargador de prueba", gallery)
        replica_page = self.client.get(replica).get_data(as_text=True)
        self.assertIn(f'src="{linked}/fotos/1/miniatura"', replica_page)
        self.assertIn('aria-label="Ver fotos de Cargador de prueba"', replica_page)
        self.assertEqual(self.client.get(f"{replica}/fotos/1").status_code, 404)
        self.assertIn("Cargador de prueba", self.client.get("/?q=cargador").get_data(as_text=True))
        self.assertEqual(self.post(f"{replica}/items/vincular", {"item_id": other.rsplit('/', 1)[1]}).status_code, 400)
        self.assertEqual(self.post(f"{replica}/items/vincular", {"item_id": accessory.rsplit('/', 1)[1]}).status_code, 303)
        self.assertIn("Accesorio del perfil", self.client.get(replica).get_data(as_text=True))
        for _ in range(2):
            self.assertEqual(self.post(f"{other}/items/vincular", {"item_id": item_id}).status_code, 303)
        with closing(db.connect(self.path)) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM replica_items WHERE item_id = ?", (item_id,)).fetchone()[0], 2)
        self.assertEqual(self.post(f"{replica}/items/{item_id}/desvincular").location, f"{replica}#items")
        self.assertNotIn("Quitar vínculo con Cargador de prueba", self.client.get(replica).get_data(as_text=True))
        self.assertIn("Quitar vínculo con Cargador de prueba", self.client.get(other).get_data(as_text=True))
        self.post(f"{other}/eliminar")
        page = self.client.get(linked).get_data(as_text=True)
        self.assertIn("Cargador de prueba", page)
        self.assertNotIn("Vinculado a", page)
        self.assertEqual(self.client.get(f"{linked}/fotos/1").mimetype, "image/webp")
        self.assertEqual(self.post(f"{linked}/fotos/1/eliminar").location, f"{linked}#fotos")
        self.assertEqual(self.client.get(f"{linked}/fotos/1").status_code, 404)
        self.assertEqual(self.client.get(f"{linked}/fotos/2").status_code, 200)
        self.assertIn("Accesorio del perfil", self.client.get("/perfiles/1").get_data(as_text=True))

    def test_nested_items_can_be_created_linked_and_unlinked_without_cycles(self):
        replica = self.add_item("Réplica de prueba")
        rail = self.add_item("Riel de prueba", profile=1)
        rail_id = int(rail.rsplit("/", 1)[1])
        self.assertEqual(self.post(f"{replica}/items/vincular", {"item_id": rail_id}).status_code, 303)
        form = self.client.get(f"{rail}/items/nuevo").get_data(as_text=True)
        self.assertIn('option value="1" selected', form)
        self.assertIn("El ítem se vinculará a Riel de prueba.", form)
        created = self.post(f"{rail}/items/nuevo", {"name": "Tornillos de prueba", "profile_id": "1"})
        self.assertEqual(created.location, f"{rail}#items")
        with closing(db.connect(self.path)) as connection:
            screws_id = connection.execute("SELECT id FROM items WHERE name = 'Tornillos de prueba'").fetchone()[0]
        screws = f"/fichas/{screws_id}"
        washer = self.post("/items/nuevo", {"name": "Arandela de prueba"}).location
        washer_id = int(washer.rsplit("/", 1)[1])
        for _ in range(2):
            self.assertEqual(self.post(f"{screws}/items/vincular", {"item_id": washer_id}).status_code, 303)

        self.assertIn("Quitar vínculo con Riel de prueba", self.client.get(replica).get_data(as_text=True))
        rail_page = self.client.get(rail).get_data(as_text=True)
        self.assertIn("Quitar vínculo con Tornillos de prueba", rail_page)
        self.assertNotIn("Quitar vínculo con Arandela de prueba", rail_page)
        self.assertIn(f'href="{replica}#items"', rail_page)
        self.assertIn(f'href="{rail}#items"', self.client.get(screws).get_data(as_text=True))
        washer_page = self.client.get(washer).get_data(as_text=True)
        self.assertIn(f'href="{screws}#items"', washer_page)
        self.assertNotIn(f'<option value="{rail_id}">', washer_page)
        for parent, target in ((washer, rail_id), (screws, screws_id)):
            response = self.post(f"{parent}/items/vincular", {"item_id": target})
            self.assertEqual(response.status_code, 400)
            self.assertIn("relación circular", response.get_data(as_text=True))

        self.assertEqual(self.post(f"{rail}/items/{screws_id}/desvincular").location, f"{rail}#items")
        self.assertNotIn("Quitar vínculo con Tornillos de prueba", self.client.get(rail).get_data(as_text=True))
        self.assertIn("Quitar vínculo con Arandela de prueba", self.client.get(screws).get_data(as_text=True))
        self.post(f"{screws}/eliminar")
        washer_page = self.client.get(washer).get_data(as_text=True)
        self.assertIn("Arandela de prueba", washer_page)
        self.assertNotIn(f'href="{screws}#items"', washer_page)

    def test_upgrade_preserves_existing_replica_links(self):
        original = self.path.with_name("existing-links.sqlite3")
        with patch.object(db, "MIGRATIONS", db.MIGRATIONS[:2]):
            db.migrate(original)
        with closing(db.connect(original)) as connection, connection:
            connection.executemany(
                "INSERT INTO items (name, is_shared_item, brand, model, color, location, notes) VALUES (?, ?, '', '', '', '', '')",
                (("Réplica anterior", 0), ("Riel anterior", 1)),
            )
            connection.execute("INSERT INTO replica_items (replica_id, item_id) VALUES (1, 2)")
        db.migrate(original)
        db.migrate(original)
        client = create_app({"DATABASE": original, "TESTING": True}).test_client()
        self.assertIn("Quitar vínculo con Riel anterior", client.get("/fichas/1").get_data(as_text=True))
        self.assertIn('href="/fichas/1#items"', client.get("/fichas/2").get_data(as_text=True))
        created = self.post("/fichas/2/items/nuevo", {"name": "Tornillos nuevos"}, client=client)
        self.assertEqual(created.location, "/fichas/2#items")
        self.assertIn("Quitar vínculo con Tornillos nuevos", client.get("/fichas/2").get_data(as_text=True))

    def test_existing_database_keeps_replicas_equipment_and_photos(self):
        original = self.path.with_name("legacy.sqlite3")
        with patch.object(db, "MIGRATIONS", db.MIGRATIONS[:1]):
            db.migrate(original)
        with closing(db.connect(original)) as connection, connection:
            connection.executemany(
                "INSERT INTO items (profile_id, name, brand, model, color, location, notes) VALUES (?, ?, '', '', '', '', '')",
                ((None, "Réplica anterior"), (1, "Gafas anteriores")),
            )
            connection.execute("INSERT INTO photos (item_id, image, thumbnail) VALUES (1, ?, ?)", (b"photo", b"thumb"))
        db.migrate(original)
        db.migrate(original)
        client = create_app({"DATABASE": original, "TESTING": True}).test_client()
        replicas = client.get("/replicas").get_data(as_text=True)
        self.assertIn("Réplica anterior", replicas)
        self.assertNotIn("Gafas anteriores", replicas)
        self.assertIn("Gafas anteriores", client.get("/perfiles/1").get_data(as_text=True))
        self.assertEqual(client.get("/fichas/1/fotos/1").data, b"photo")

    def test_edit_location_changes_only_when_location_changes(self):
        url = self.add_item("Máscara", profile=1, location="Caja")
        with closing(db.connect(self.path)) as connection, connection:
            connection.execute("UPDATE items SET location_updated_at = '2024-01-02T10:00:00Z'")
        self.post(f"{url}/editar", {"name": "Máscara renovada", "location": "Caja", "color": "Ocre"})
        self.assertIn("02/01/2024", self.client.get(url).get_data(as_text=True))
        self.post(f"{url}/editar", {"name": "Máscara renovada", "location": "Mochila"})
        page = self.client.get(url).get_data(as_text=True)
        self.assertIn("Mochila", page)
        self.assertNotIn("02/01/2024", page)
        self.post(f"{url}/editar", {"name": "Máscara renovada", "location": ""})
        self.assertNotIn("Actualizada el", self.client.get(url).get_data(as_text=True))
        self.assertEqual(self.post(f"{url}/eliminar").location, "/perfiles/1")
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_replica_gallery_validates_images_and_keeps_each_photo(self):
        item = self.add_item("Réplica con fotos")
        source = Image.new("RGB", (40, 20), "darkcyan")
        exif = source.getexif()
        exif[274] = 6
        for index in range(2):
            jpeg = io.BytesIO()
            source.save(jpeg, "JPEG", exif=exif)
            jpeg.seek(0)
            self.assertEqual(self.post(f"{item}/fotos", {"photo": (jpeg, f"foto{index}.jpg")}).status_code, 303)
        gallery = self.client.get(item).get_data(as_text=True)
        self.assertIn('dialog id="photo-viewer"', gallery)
        self.assertIn(f'href="{item}/fotos/1" data-photo-alt=', gallery)
        self.assertIn('src="/static/photo-viewer.js"', gallery)
        self.assertNotIn('target="_blank"', gallery)
        corrupted = self.post(f"{item}/fotos", {"photo": (io.BytesIO(b"invalid"), "foto.jpg")})
        self.assertIn("foto válida", self.client.get(corrupted.location).get_data(as_text=True))
        self.assertEqual(self.client.get(f"{item}/fotos/3").status_code, 404)
        photo = self.client.get(f"{item}/fotos/1")
        self.assertEqual(photo.mimetype, "image/webp")
        self.assertEqual(Image.open(io.BytesIO(photo.data)).size, (20, 40))
        thumb = self.client.get(f"{item}/fotos/2/miniatura")
        self.assertEqual(thumb.status_code, 200)
        self.post(f"{item}/fotos/1/eliminar")
        self.assertEqual(self.client.get(f"{item}/fotos/1").status_code, 404)
        self.assertEqual(self.client.get(f"{item}/fotos/2").status_code, 200)
        self.post(f"{item}/eliminar")
        self.assertEqual(self.client.get(f"{item}/fotos/2").status_code, 404)

    def test_checklists_stay_separate_and_reset_preserves_order(self):
        before = "/perfiles/1/checklists/antes"
        after = "/perfiles/1/checklists/despues"
        other = "/perfiles/2/checklists/antes"
        for url, label in ((before, "Preparar la bolsa"), (before, "Revisar el equipo"),
                           (after, "Recoger todo"), (other, "Preparativos de otro perfil")):
            self.assertEqual(self.post(url, {"action": "add", "label": label}).status_code, 303)
        self.post(before, {"action": "move", "step_id": 2, "direction": "up"})
        self.post(before, {"action": "rename", "step_id": 2, "label": "Revisar la lista"})
        self.post(before, {"action": "toggle", "step_id": 1, "checked": 1})
        self.post(after, {"action": "toggle", "step_id": 3, "checked": 1})
        self.assertEqual(self.post(other, {"action": "delete", "step_id": 1}).status_code, 404)
        self.post(before, {"action": "reset"})
        page = self.client.get(before).get_data(as_text=True)
        self.assertIn("0 de 2 pasos completados", page)
        self.assertLess(page.index("Revisar la lista"), page.index("Preparar la bolsa"))
        self.assertNotIn("Recoger todo", page)
        self.assertIn("1 de 1 paso completado", self.client.get(after).get_data(as_text=True))
        self.assertIn("Preparativos de otro perfil", self.client.get(other).get_data(as_text=True))
        self.post(before, {"action": "delete", "step_id": 2})
        self.assertNotIn("Revisar la lista", self.client.get(before).get_data(as_text=True))

    def test_admin_permissions_tag_cleanup_and_link_validation(self):
        visitor = self.app.test_client()
        self.assertEqual(visitor.get("/administracion").status_code, 302)
        self.assertEqual(self.post("/administracion/etiquetas", {"name": "Azul"}, visitor).status_code, 403)
        self.assertEqual(self.client.post("/replicas/nueva", data={"name": "Sin token"}).status_code, 400)
        self.assertEqual(self.post("/administracion/entrar", {"password": "errónea"}).status_code, 401)
        self.login()
        self.post("/administracion/perfiles/1", {"name": "Rafa"})
        self.assertIn("Rafa", visitor.get("/perfiles/1").get_data(as_text=True))
        self.post("/administracion/etiquetas", {"name": "Azul"})
        item = self.add_item("Ficha con etiqueta", tag="1")
        self.post("/administracion/etiquetas/1", {"name": "Azul marino"})
        self.assertIn("Azul marino", visitor.get(item).get_data(as_text=True))
        self.post("/administracion/etiquetas/1/eliminar")
        self.assertNotIn("Azul marino", visitor.get(item).get_data(as_text=True))
        self.post("/administracion/enlaces", {"title": "Inválido", "url": "javascript:alert(1)"})
        self.post("/administracion/enlaces", {"title": "Tienda", "url": "https://example.com"})
        self.post("/administracion/enlaces/1", {"title": "Tienda habitual", "url": "https://example.com/catalogo"})
        page = visitor.get("/enlaces").get_data(as_text=True)
        self.assertIn("Tienda habitual", page)
        self.assertNotIn("javascript:", page)
        self.post("/administracion/enlaces/1/eliminar")
        self.assertNotIn("Tienda habitual", visitor.get("/enlaces").get_data(as_text=True))
        with patch("airsoft.manage.getpass.getpass", side_effect=["otra contraseña segura"] * 2):
            set_password(self.path)
        self.assertEqual(self.client.get("/administracion").status_code, 302)

    def test_backup_copies_photos_and_migration_is_repeatable_and_atomic(self):
        url = self.add_item("Réplica respaldada")
        photo = io.BytesIO()
        Image.new("RGB", (12, 12)).save(photo, "PNG")
        photo.seek(0)
        self.post(f"{url}/fotos", {"photo": (photo, "replica.png")})
        copy = self.path.with_name("backup.sqlite3")
        backup(self.path, copy)
        with self.assertRaises(FileExistsError):
            backup(self.path, copy)
        restored = create_app({"DATABASE": copy, "TESTING": True}).test_client()
        self.assertEqual(restored.get("/healthz").status_code, 200)
        self.assertIn("Réplica respaldada", restored.get(url).get_data(as_text=True))
        self.assertEqual(restored.get(f"{url}/fotos/1").status_code, 200)

        failing = ("ALTER TABLE items ADD COLUMN temporary TEXT", "INVALID STATEMENT")
        with patch.object(db, "MIGRATIONS", (*db.MIGRATIONS, failing)):
            with self.assertRaises(sqlite3.OperationalError):
                db.migrate(self.path)
        migration = ("ALTER TABLE items ADD COLUMN temporary TEXT",)
        with patch.object(db, "MIGRATIONS", (*db.MIGRATIONS, migration)):
            db.migrate(self.path)
            db.migrate(self.path)
            self.assertEqual(self.client.get("/healthz").status_code, 200)
        self.assertEqual(self.client.get(f"{url}/fotos/1").status_code, 200)
        self.assertIn("Réplica respaldada", self.client.get(url).get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
