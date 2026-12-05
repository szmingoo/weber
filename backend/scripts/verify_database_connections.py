"""Project database CRUD, encryption and read-only probes against local fixtures."""
from __future__ import annotations

import asyncio
import copy
import json
import secrets
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
from fastapi import FastAPI, HTTPException
from sqlalchemy import delete
from sqlalchemy.engine import make_url

from app.config import settings
from app.database import SessionLocal
from app.models import ProjectDatabaseConnection
from app.project_config.schemas import DatabaseProfile
from app.routers.project_config import router, require_project_config
from app.services.database_connections import decrypt_profiles, merge_profile, probe_database, public_profile


class ProfileTests(unittest.TestCase):
    def test_secret_keep_replace_clear_and_public_projection(self):
        previous = merge_profile(DatabaseProfile(host="localhost", password="secret"))
        kept = merge_profile(DatabaseProfile(host="localhost"), previous)
        self.assertEqual(kept["password"], "secret")
        self.assertEqual(merge_profile(DatabaseProfile(host="localhost", password="new"), previous)["password"], "new")
        self.assertEqual(merge_profile(DatabaseProfile(host="localhost", password=""), previous)["password"], "")
        public = public_profile(kept)
        self.assertNotIn("secret", json.dumps(public))
        self.assertTrue(public["password_configured"])

    def test_ssh_requires_complete_auth_and_verified_host(self):
        for ssh in [{"enabled": True}, {"enabled": True, "host": "ssh", "username": "user", "password": "secret"}]:
            with self.assertRaises(ValueError):
                merge_profile(DatabaseProfile(host="localhost", ssh=ssh))

    def test_tls_client_credentials_must_be_paired(self):
        with self.assertRaises(ValueError):
            merge_profile(DatabaseProfile(host="localhost", ssl={"enabled": True, "client_cert": "certificate"}))

    def test_mysql_auth_errors_do_not_expose_driver_secrets(self):
        import pymysql
        profile = merge_profile(DatabaseProfile(host="localhost"))
        with patch("pymysql.connect", side_effect=pymysql.OperationalError(1045, "secret-password")):
            result = probe_database("mysql", profile)
        self.assertFalse(result["ok"])
        self.assertNotIn("secret-password", json.dumps(result))
        self.assertIn("认证失败", result["message"])


class DatabaseApiTests(unittest.TestCase):
    def test_crud_encryption_environment_secret_reuse_and_real_postgres_probe(self):
        async def run():
            app = FastAPI()
            app.include_router(router)
            app.dependency_overrides[require_project_config] = lambda: None
            identifier = None
            prefix = "DB-QA-" + secrets.token_hex(5)
            url = make_url(settings.sync_database_url)
            secret = secrets.token_urlsafe(16)
            original = {"host": url.host, "port": url.port or 5432, "username": url.username, "password": secret, "database": url.database}
            payload = {"name": prefix, "database_type": "postgresql", "description": "temporary verification", "profiles": {"default": original}}
            try:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://local") as client:
                    created = await client.post("/api/project-config/database-connections", json=payload)
                    self.assertEqual(created.status_code, 201, created.text)
                    record = created.json()
                    identifier = record["id"]
                    self.assertNotIn(secret, created.text)
                    self.assertTrue(record["profiles"]["default"]["password_configured"])
                    async with SessionLocal() as db:
                        row = await db.get(ProjectDatabaseConnection, identifier)
                        self.assertNotIn(secret, row.profiles_encrypted)
                        self.assertEqual((await decrypt_profiles(db, row.profiles_encrypted))["default"]["password"], secret)
                    listed = (await client.get("/api/project-config/database-connections", params={"q": prefix})).json()
                    self.assertEqual(listed["total"], 1)
                    self.assertNotIn("profiles_encrypted", listed["items"][0])
                    self.assertEqual((await client.post("/api/project-config/database-connections", json={**payload, "name": prefix.lower()})).status_code, 409)
                    detail = await client.get(f"/api/project-config/database-connections/{identifier}")
                    self.assertEqual(detail.headers["cache-control"], "no-store")
                    update = {**payload, "profiles": record["profiles"], "version": record["version"]}
                    update["profiles"]["test"] = copy.deepcopy(record["profiles"]["default"])
                    updated = await client.put(f"/api/project-config/database-connections/{identifier}", json=update)
                    self.assertEqual(updated.status_code, 200, updated.text)
                    self.assertEqual((await client.put(f"/api/project-config/database-connections/{identifier}", json=update)).status_code, 409)
                    async with SessionLocal() as db:
                        profiles = await decrypt_profiles(db, (await db.get(ProjectDatabaseConnection, identifier)).profiles_encrypted)
                        self.assertEqual(profiles["default"]["password"], secret)
                        self.assertEqual(profiles["test"]["password"], secret)
                    update["version"] = updated.json()["version"]
                    update["profiles"]["default"]["password"] = url.password
                    update["profiles"]["test"] = {**updated.json()["profiles"]["default"], "inherit_secrets_from_default": True}
                    updated = await client.put(f"/api/project-config/database-connections/{identifier}", json=update)
                    self.assertEqual(updated.status_code, 200, updated.text)
                    async with SessionLocal() as db:
                        profiles = await decrypt_profiles(db, (await db.get(ProjectDatabaseConnection, identifier)).profiles_encrypted)
                        self.assertEqual(profiles["test"]["password"], url.password)
                    probe_payload = {"connection_id": identifier, "environment": "default", "database_type": "postgresql", "profile": updated.json()["profiles"]["default"]}
                    probed = await client.post("/api/project-config/database-connections/test", json=probe_payload)
                    self.assertTrue(probed.json()["ok"], probed.text)
                    # Deleting an environment leaves it inheriting the current default, not an old secret.
                    update["version"] = updated.json()["version"]
                    del update["profiles"]["test"]
                    update["profiles"]["default"]["password"] = ""
                    cleared = await client.put(f"/api/project-config/database-connections/{identifier}", json=update)
                    self.assertFalse(cleared.json()["profiles"]["default"]["password_configured"])
                    self.assertNotIn("test", cleared.json()["profiles"])
                    self.assertEqual((await client.delete(f"/api/project-config/database-connections/{identifier}")).status_code, 204)
                    self.assertEqual((await client.get(f"/api/project-config/database-connections/{identifier}")).status_code, 404)
                    self.assertEqual((await client.get("/api/project-config/database-connections", params={"q": prefix})).json()["total"], 0)
            finally:
                if identifier is not None:
                    async with SessionLocal() as db:
                        await db.execute(delete(ProjectDatabaseConnection).where(ProjectDatabaseConnection.id == identifier))
                        await db.commit()
        asyncio.run(run())

    def test_unauthenticated_requests_are_rejected(self):
        async def run():
            app = FastAPI()
            app.include_router(router)
            with patch("app.routers.project_config.current_user", return_value=None), patch("app.routers.project_config.settings") as configured:
                configured.auth_enabled = True
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://local") as client:
                    self.assertEqual((await client.get("/api/project-config/database-connections")).status_code, 401)
        asyncio.run(run())

    def test_module_permission_is_checked_for_regular_users(self):
        async def run():
            db = SimpleNamespace(scalar=AsyncMock(return_value=SimpleNamespace(role="user")), get=AsyncMock(return_value=SimpleNamespace(modules=[])))
            with patch("app.routers.project_config.current_user", return_value={"sub": "fixture"}), patch("app.routers.project_config.settings") as configured:
                configured.auth_enabled = True
                with self.assertRaises(HTTPException) as result:
                    await require_project_config(SimpleNamespace(), db)
                self.assertEqual(result.exception.status_code, 403)
                db.get.return_value = SimpleNamespace(modules=["/project-config"])
                await require_project_config(SimpleNamespace(), db)
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main(verbosity=2)
