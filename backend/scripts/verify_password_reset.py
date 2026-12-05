"""Phone-only password recovery and per-account session revocation on local fixtures."""
import asyncio
import json
import secrets
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx
from sqlalchemy import delete, select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.auth import _b64, _sign, hash_password, issue_session, verify_password
from app.config import settings
from app.database import SessionLocal, SyncSessionLocal
from app.main import app
from app.models import PlatformUser


async def main():
    assert settings.auth_enabled
    fixture_ids = []
    original = "Original-reset-test-password"
    new_password = " new password 123 "
    suffix = ''.join(secrets.choice('abcdefghijklmnopqrstuvwxyz') for _ in range(10))
    names = ["ResetQa" + suffix, "OtherQa" + suffix]
    phones = ["139" + f"{secrets.randbelow(100_000_000):08d}", "138" + f"{secrets.randbelow(100_000_000):08d}"]
    unknown = "137" + f"{secrets.randbelow(100_000_000):08d}"
    try:
        async with SessionLocal() as db:
            while await db.scalar(select(PlatformUser.id).where(PlatformUser.phone == unknown)):
                unknown = "137" + f"{secrets.randbelow(100_000_000):08d}"
            users = [PlatformUser(username=name, phone=phone, password_hash=hash_password(original), created_at=datetime.now()) for name, phone in zip(names, phones)]
            db.add_all(users); await db.flush()
            fixture_ids = [user.id for user in users]
            await db.commit()
        legacy_data = _b64(json.dumps({"sub": names[0], "iat": int(time.time()), "exp": int(time.time()) + 3600}).encode())
        legacy_token = legacy_data + "." + _sign(legacy_data)
        transport = httpx.ASGITransport(app)
        old_cookie = {"Cookie": f"{settings.auth_cookie_name}={issue_session(names[0])}"}
        legacy_cookie = {"Cookie": f"{settings.auth_cookie_name}={legacy_token}"}
        other_cookie = {"Cookie": f"{settings.auth_cookie_name}={issue_session(names[1])}"}
        async with httpx.AsyncClient(transport=transport, base_url="http://local") as anonymous:
            assert (await anonymous.get("/api/auth/me", headers=legacy_cookie)).status_code == 200
            assert (await anonymous.get("/api/dashboard/stats", headers=old_cookie)).status_code == 200
            for payload, status in [
                ({"phone": "invalid", "new_password": new_password}, 422),
                ({"phone": phones[0], "new_password": "123"}, 422),
                ({"phone": phones[0], "new_password": "a" * 65}, 422),
                ({"phone": unknown, "new_password": new_password}, 404),
            ]:
                response = await anonymous.post("/api/auth/reset-password", json=payload)
                assert response.status_code == status, response.text
            with SyncSessionLocal() as db:
                row = db.get(PlatformUser, fixture_ids[0])
                assert row.auth_version == 0 and verify_password(original, row.password_hash)
            reset = await anonymous.post("/api/auth/reset-password", json={"phone": " " + phones[0] + " ", "new_password": new_password})
            assert reset.status_code == 204, reset.text
            assert "set-cookie" not in reset.headers
            for cookie in [old_cookie, legacy_cookie]:
                assert (await anonymous.get("/api/auth/me", headers=cookie)).status_code == 401
                assert (await anonymous.get("/api/dashboard/stats", headers=cookie)).status_code == 401
            assert (await anonymous.get("/api/auth/me", headers=other_cookie)).status_code == 200
            assert (await anonymous.get("/api/dashboard/stats", headers=other_cookie)).status_code == 200
            with SyncSessionLocal() as db:
                row = db.get(PlatformUser, fixture_ids[0])
                assert row.auth_version == 1 and new_password != row.password_hash
                assert verify_password(new_password, row.password_hash) and not verify_password(original, row.password_hash)
            async with httpx.AsyncClient(transport=transport, base_url="http://local") as browser:
                for identifier in [names[0], phones[0]]:
                    rejected = await browser.post("/api/auth/login", json={"username": identifier, "password": original})
                    assert rejected.status_code == 401
                    accepted = await browser.post("/api/auth/login", json={"username": identifier, "password": new_password})
                    assert accepted.status_code == 200, accepted.text
                    assert (await browser.get("/api/auth/me")).status_code == 200
                # Concurrent resets increment the version atomically and revoke version-one cookies.
                responses = await asyncio.gather(*[
                    anonymous.post("/api/auth/reset-password", json={"phone": phones[0], "new_password": password})
                    for password in ["Concurrent-password-A", "Concurrent-password-B"]
                ])
                assert all(response.status_code == 204 for response in responses)
                assert (await browser.get("/api/auth/me")).status_code == 401
                with SyncSessionLocal() as db:
                    row = db.get(PlatformUser, fixture_ids[0])
                    assert row.auth_version == 3
                    assert any(verify_password(password, row.password_hash) for password in ["Concurrent-password-A", "Concurrent-password-B"])
                assert (await anonymous.get("/api/auth/me", headers=other_cookie)).status_code == 200
    finally:
        if fixture_ids:
            with SyncSessionLocal() as db:
                db.execute(delete(PlatformUser).where(PlatformUser.id.in_(fixture_ids)))
                db.commit()
    print("PASS public phone-only reset, password validation, old/new passwords, legacy/new session revocation, unaffected accounts and concurrent resets")


if __name__ == "__main__":
    asyncio.run(main())
