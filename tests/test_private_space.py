import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient

from app import app, _private_sessions, _private_auth_failures
from database.db import (
    init_db,
    get_or_create_series,
    get_all_series,
    create_folder,
    delete_folder,
    get_all_folders_with_items,
    has_private_password,
    set_private_password,
    verify_private_password,
    clear_private_password,
    set_series_private,
    set_folder_private,
)


class TestPrivateSpace(unittest.TestCase):
    def setUp(self):
        self.temp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = self.temp_db.name
        self.temp_db.close()
        self.prev_db_env = os.environ.get("MANHUA_DB_PATH")
        os.environ["MANHUA_DB_PATH"] = self.db_path

        def _test_get_connection(db_path=None):
            conn = sqlite3.connect(self.db_path, timeout=15.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 10000")
            return conn

        self._conn_patcher = patch("database.db.get_connection", side_effect=_test_get_connection)
        self._conn_patcher.start()

        init_db(self.db_path)
        _private_sessions.clear()
        _private_auth_failures["count"] = 0
        _private_auth_failures["locked_until"] = 0.0

        self.s1 = get_or_create_series(slug="public-manga", title="Public Manga", engine="madara", db_path=self.db_path)
        self.s2 = get_or_create_series(slug="secret-manhua", title="Secret Manhua", engine="hitomi", db_path=self.db_path)
        self.s3 = get_or_create_series(slug="group-manhua", title="Group Manhua", engine="madara", db_path=self.db_path)

    def tearDown(self):
        _private_sessions.clear()
        self._conn_patcher.stop()
        if self.prev_db_env is None:
            os.environ.pop("MANHUA_DB_PATH", None)
        else:
            os.environ["MANHUA_DB_PATH"] = self.prev_db_env
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def test_db_password_and_privacy_isolation(self):
        self.assertFalse(has_private_password(self.db_path))
        set_private_password("mysecret123", self.db_path)
        self.assertTrue(has_private_password(self.db_path))
        self.assertTrue(verify_private_password("mysecret123", self.db_path))
        self.assertFalse(verify_private_password("wrong", self.db_path))

        # Move individual series to Private Space
        self.assertTrue(set_series_private(self.s2, True, self.db_path))
        public_ids = {s["id"] for s in get_all_series(self.db_path, private_only=False)}
        private_ids = {s["id"] for s in get_all_series(self.db_path, private_only=True)}
        self.assertEqual(public_ids, {self.s1, self.s3})
        self.assertEqual(private_ids, {self.s2})

        # Create a private group and dissolve it: member must stay private
        priv_folder_id = create_folder(name="Private Group", series_ids=[self.s3], is_private=1, db_path=self.db_path)
        self.assertEqual(len(get_all_folders_with_items(self.db_path, private_only=False)), 0)
        self.assertEqual(len(get_all_folders_with_items(self.db_path, private_only=True)), 1)

        self.assertTrue(delete_folder(priv_folder_id, self.db_path))
        private_ids_after = {s["id"] for s in get_all_series(self.db_path, private_only=True)}
        self.assertIn(self.s3, private_ids_after)

        clear_private_password(self.db_path)
        self.assertFalse(has_private_password(self.db_path))

    def test_api_gating_and_group_flow(self):
        client = TestClient(app)

        # 1. Non-numeric PIN must be rejected; numeric PIN succeeds
        bad = client.post("/api/private-space/setup", json={"password": "abcd"})
        self.assertEqual(bad.status_code, 400)

        res = client.post("/api/private-space/setup", json={"password": "1234"})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["unlocked"])

        # 2. Move individual series s2 and folder containing s3 to Private Space
        res = client.post(f"/api/private-space/series/{self.s2}")
        self.assertEqual(res.status_code, 200)

        f_res = client.post("/api/library/folders", json={"name": "Secret Group", "series_ids": [self.s3], "is_private": False})
        self.assertEqual(f_res.status_code, 200)
        folder_id = f_res.json()["folder"]["id"]

        res = client.post(f"/api/private-space/folders/{folder_id}")
        self.assertEqual(res.status_code, 200)

        # Public library must only show s1 and 0 public folders
        pub_lib = client.get("/api/library").json()
        self.assertEqual({s["id"] for s in pub_lib["series"]}, {self.s1})
        self.assertEqual(len(pub_lib["folders"]), 0)

        # Private library shows s2, s3 and Secret Group
        priv_lib = client.get("/api/private-space/library").json()
        self.assertEqual({s["id"] for s in priv_lib["series"]}, {self.s2, self.s3})
        self.assertEqual(len(priv_lib["folders"]), 1)

        # Settings must not leak hash/salt
        settings_res = client.get("/api/settings").json()
        self.assertNotIn("private_space_password_hash", settings_res["settings"])
        self.assertNotIn("private_space_salt", settings_res["settings"])

        # OPDS must exclude private series
        opds_cat = client.get("/opds/v1.2/catalog")
        self.assertEqual(opds_cat.status_code, 200)
        self.assertIn("Public Manga", opds_cat.text)
        self.assertNotIn("Secret Manhua", opds_cat.text)
        self.assertEqual(client.get(f"/opds/v1.2/series/{self.s2}").status_code, 404)

        # 3. Lock Private Space -> private endpoints must return 403
        self.assertEqual(client.post("/api/private-space/lock").status_code, 200)
        self.assertEqual(client.get("/api/private-space/library").status_code, 403)
        self.assertEqual(client.get(f"/api/library/{self.s2}").status_code, 403)
        self.assertEqual(client.get(f"/api/library/folders/{folder_id}").status_code, 403)
        self.assertEqual(client.get(f"/api/series/{self.s2}/cover").status_code, 403)
        self.assertEqual(client.get(f"/api/series/{self.s2}/sources").status_code, 403)
        self.assertEqual(client.post(f"/api/series/{self.s2}/toggle-update").status_code, 403)
        self.assertEqual(client.post(f"/api/series/{self.s2}/refresh-metadata").status_code, 403)
        self.assertEqual(client.post(f"/api/library/{self.s2}/check-update").status_code, 403)

        # 4. Wrong password fails, correct password unlocks
        self.assertEqual(client.post("/api/private-space/unlock", json={"password": "0000"}).status_code, 401)
        self.assertEqual(client.post("/api/private-space/unlock", json={"password": "1234"}).status_code, 200)
        self.assertEqual(client.get(f"/api/library/{self.s2}").status_code, 200)

        # 5. Change PIN using old PIN
        self.assertEqual(
            client.post("/api/private-space/change-password", json={"current_password": "1234", "new_password": "abcd"}).status_code,
            400,
        )
        self.assertEqual(
            client.post("/api/private-space/change-password", json={"current_password": "1234", "new_password": "5678"}).status_code,
            200,
        )
        self.assertEqual(client.post("/api/private-space/lock").status_code, 200)
        self.assertEqual(client.post("/api/private-space/unlock", json={"password": "5678"}).status_code, 200)

        # 6. Disable Private Space -> restores all items to Main Library
        self.assertEqual(client.post("/api/private-space/disable", json={"password": "5678"}).status_code, 200)
        pub_after = client.get("/api/library").json()
        self.assertEqual({s["id"] for s in pub_after["series"]}, {self.s1, self.s2, self.s3})

    def test_forgot_pin_wipe_vault_and_reset(self):
        client = TestClient(app)
        self.assertEqual(client.post("/api/private-space/setup", json={"password": "1234"}).status_code, 200)
        self.assertEqual(client.post(f"/api/private-space/series/{self.s2}").status_code, 200)
        f_res = client.post("/api/library/folders", json={"name": "Vault Group", "series_ids": [self.s3], "is_private": True})
        self.assertEqual(f_res.status_code, 200)

        # Lock and simulate forgotten PIN
        self.assertEqual(client.post("/api/private-space/lock").status_code, 200)
        self.assertEqual(client.post("/api/private-space/reset-wipe", json={"confirm": False}).status_code, 400)

        # Confirm wipe + set new numeric PIN
        wipe_res = client.post("/api/private-space/reset-wipe", json={"confirm": True, "new_password": "9999"})
        self.assertEqual(wipe_res.status_code, 200)
        wipe_data = wipe_res.json()
        self.assertTrue(wipe_data["unlocked"])
        self.assertEqual(wipe_data["deleted_series"], 2)

        # Private space is now empty, public library still has s1, and new PIN 9999 works
        priv_lib = client.get("/api/private-space/library").json()
        self.assertEqual(len(priv_lib["series"]), 0)
        self.assertEqual(len(priv_lib["folders"]), 0)

        pub_lib = client.get("/api/library").json()
        self.assertEqual({s["id"] for s in pub_lib["series"]}, {self.s1})

        self.assertEqual(client.post("/api/private-space/lock").status_code, 200)
        self.assertEqual(client.post("/api/private-space/unlock", json={"password": "9999"}).status_code, 200)


if __name__ == "__main__":
    unittest.main()
