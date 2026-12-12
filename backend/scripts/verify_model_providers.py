"""Test provider settings with isolated in-memory settings and mocked Harness.

Does not replace the platform's active model or send requests to paid APIs.
"""
import asyncio
import copy
import secrets
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from sqlalchemy import delete

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.auth import issue_session
from app.config import settings
from app.database import SyncSessionLocal
from app.main import app
from app.models import PlatformUser
from app.requirement_review.ai import ReviewError, model_configuration
from app.services.harness_workspace import HarnessWorkspaceError
from app.services.model_providers import harness_model_config, inference_options, normalized_model, provider_of
from app.services.platform_runtime_settings import decrypt_secret, encrypt_secret
from app.services.schedule_timing import shanghai_now


async def verify():
    suffix = secrets.token_hex(4)
    with SyncSessionLocal() as db:
        user = PlatformUser(username=f"ModelQa{suffix}", phone="137" + f"{secrets.randbelow(100_000_000):08d}", password_hash="unused-test", role="admin", created_at=shanghai_now())
        db.add(user); db.commit(); user_id, username = user.id, user.username
    store = {"base_url": "http://host.docker.internal:1234/v1", "model": "minicpm-v-4.6", "api_key_encrypted": encrypt_secret("qa-local-only")}
    text_store = {}
    slots = {"model": store, "text_model": text_store}

    async def read(db, key):
        return copy.deepcopy(slots.get(key, {}))

    async def write(db, key, value):
        slots[key].clear()
        slots[key].update(copy.deepcopy(value))
    try:
        headers = {"Cookie": f"{settings.auth_cookie_name}={issue_session(username)}"}
        sync = AsyncMock(return_value={"ok": True})
        with patch("app.routers.settings.read_setting", side_effect=read), patch("app.routers.settings.write_setting", side_effect=write), patch("app.routers.settings.apply_harness_model_config", sync):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://local", headers=headers) as client:
                model = (await client.get("/api/settings/runtime")).json()["model"]
                assert model["provider"] == "local" and model["context_window"] == 32768
                assert "qa-local-only" not in str(model)
                # Cross-origin changes cannot forward the previous provider's credential.
                base = {"provider": "deepseek", "base_url": "https://api.deepseek.com", "model": "deepseek-flash"}
                invalid = await client.put("/api/settings/runtime/model", json=base)
                assert invalid.status_code == 422 and not sync.called
                assert store["model"] == "minicpm-v-4.6"
                response = await client.put("/api/settings/runtime/model", json={**base, "api_key": "qa-deepseek-only"})
                assert response.status_code == 200, response.text
                assert "qa-deepseek-only" not in response.text
                assert decrypt_secret(store["api_key_encrypted"]) == "qa-deepseek-only"
                assert sync.call_args.args[0]["api_key"] == "qa-deepseek-only"
                assert sync.call_args.args[0]["context_window"] == 1048576
                assert sync.call_args.args[0]["input_modalities"] == ["text", "image"]
                # Same service may retain its key; Pro must not inherit a vision capability.
                response = await client.put("/api/settings/runtime/model", json={**base, "model": "deepseek-v4-pro"})
                assert response.status_code == 200 and sync.call_args.args[0]["input_modalities"] == ["text"]
                qwen = {"provider": "qwen", "base_url": "https://work.cn-beijing.maas.aliyuncs.com/compatible-mode/v1", "model": "qwen-plus"}
                assert (await client.put("/api/settings/runtime/model", json=qwen)).status_code == 422
                response = await client.put("/api/settings/runtime/model", json={**qwen, "api_key": "qa-qwen-only", "context_window": 131072, "max_tokens": 8192})
                assert response.status_code == 200 and sync.call_args.args[0]["api_key"] == "qa-qwen-only"
                local = {"provider": "local", "base_url": "http://host.docker.internal:1234/v1/chat/completions", "model": "minicpm-v-4.6", "context_window": 32768, "max_tokens": 8192}
                response = await client.put("/api/settings/runtime/model", json=local)
                assert response.status_code == 200 and not response.json()["model"]["api_key_configured"]
                assert store["base_url"].endswith("/v1") and store["api_key_encrypted"] is None
                assert sync.call_args.args[0]["api_key"] == "no-auth"
                assert (await client.put("/api/settings/runtime/model", json={**local, "context_window": 4096, "max_tokens": 8192})).status_code == 422
                assert (await client.put("/api/settings/runtime/model", json={**local, "base_url": "http://user:pass@example.com/v1"})).status_code == 422
                assert (await client.put("/api/settings/runtime/model", json={**local, "base_url": "http://example.com/v1?token=anything"})).status_code == 422
                probe = AsyncMock(return_value={"ok": False, "message": "failed", "elapsed_ms": 12})
                vision_payload = {"provider": "custom", "base_url": "http://local-model/v1", "model": "custom-vision"}
                text_payload = {**local, "model": "local-text"}
                test_url = "/api/settings/runtime/model/test"
                text_test_url = "/api/settings/runtime/text_model/test?save=true"
                with patch("app.routers.settings.probe_model_connection", probe), patch(
                    "app.services.platform_runtime_settings.read_setting_sync", side_effect=lambda db, key: slots[key],
                ):
                    sync.reset_mock()
                    previous = copy.deepcopy(store)
                    failed = (await client.post(f"{test_url}?save=true", json=vision_payload)).json()
                    assert not failed["ok"] and store == previous and not sync.called

                    probe.return_value = {"ok": True, "message": "passed", "elapsed_ms": 5}
                    assert (await client.post(test_url, json=vision_payload)).json()["ok"]
                    assert store == previous and not sync.called
                    verified = (await client.post(f"{test_url}?save=true", json=vision_payload)).json()
                    assert verified["ok"] and verified["applied"] and verified["model"]["model"] == "custom-vision"
                    assert probe.call_args.kwargs["vision"] and store["supports_images"]
                    assert sync.call_args.args[0]["input_modalities"] == ["text", "image"]
                    assert model_configuration()[0]["model"] == "custom-vision"
                    assert model_configuration(requires_vision=True)[0]["model"] == "custom-vision"

                    verified = (await client.post(text_test_url, json=text_payload)).json()
                    assert verified["ok"] and verified["applied"] and text_store["model"] == "local-text"
                    assert not probe.call_args.kwargs["vision"]
                    assert sync.call_args.args[0]["text_model"]["model"] == "local-text"
                    assert model_configuration()[0]["model"] == "local-text"
                    assert model_configuration(requires_vision=True)[0]["model"] == "custom-vision"

                    store.clear()
                    sync.side_effect = HarnessWorkspaceError
                    partial = (await client.post(text_test_url, json=text_payload)).json()
                    assert partial["ok"] and not partial["applied"] and partial["model"]["model"] == "local-text"
                    harness_payload = sync.call_args.args[0]
                    assert harness_payload["model"] == "local-text" and harness_payload["input_modalities"] == ["text"]
                    assert "text_model" not in harness_payload
                    assert model_configuration()[0]["model"] == "local-text"
                    try:
                        model_configuration(requires_vision=True)
                    except ReviewError as exc:
                        assert "多模态模型" in str(exc)
                    else:
                        raise AssertionError("Image requests require a configured vision model")
                    text_store.clear()
                    try:
                        model_configuration()
                    except ReviewError:
                        pass
                    else:
                        raise AssertionError("Text requests require at least one configured model")
        assert provider_of({"base_url": "https://api.deepseek.com/v1"}) == "deepseek"
        assert normalized_model({"base_url": "http://localhost:1234/v1", "model": "qwen-local"})["provider"] == "local"
        assert inference_options({"provider": "local", "base_url": "http://localhost:1234/v1", "model": "qwen-plus"}) == {}
        assert harness_model_config({"provider": "custom", "base_url": "http://local-model:8080/v1", "model": "test-model"}, "")["api_key"] == "no-auth"
        print("PASS provider settings, encrypted keys, verified saves, and single/dual-model routing")
    finally:
        with SyncSessionLocal() as db:
            db.execute(delete(PlatformUser).where(PlatformUser.id == user_id)); db.commit()


if __name__ == "__main__":
    asyncio.run(verify())
    print("All provider checks passed; active platform configuration unchanged")
