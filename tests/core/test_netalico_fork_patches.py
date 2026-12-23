"""Guards for the Netalico fork's patches, so an upstream merge that drops one fails CI.

Covers: WORKSPACE_MCP_OAUTH_PROXY_ENABLE_CIMD, MissingOnInvalidKeyWrapper (the
Firestore invalid-key guard), the 30-day external-provider session cap and the
deployed commit on /health.
"""

import json
from types import SimpleNamespace

import pytest
from key_value.aio.errors import InvalidKeyError

import core.server as server_module
from auth import external_oauth_provider
from core.storage import MissingOnInvalidKeyWrapper


def _configure_with_fake_provider(monkeypatch):
    captured = {}

    class FakeGoogleProvider:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.client_registration_options = None
            self._default_scope_str = ""

    monkeypatch.setattr(server_module, "get_transport_mode", lambda: "streamable-http")
    monkeypatch.setattr(server_module, "WorkspaceGoogleProvider", FakeGoogleProvider)
    monkeypatch.setattr(server_module, "set_auth_provider", lambda provider: None)
    monkeypatch.setattr(server_module, "_auth_provider", server_module._auth_provider)
    monkeypatch.setattr(server_module.server, "auth", server_module.server.auth)
    monkeypatch.delenv("WORKSPACE_MCP_OAUTH_PROXY_STORAGE_BACKEND", raising=False)
    monkeypatch.delenv("WORKSPACE_MCP_OAUTH_PROXY_VALKEY_HOST", raising=False)
    monkeypatch.setattr(
        "auth.oauth_config.get_oauth_config",
        lambda: SimpleNamespace(
            is_oauth21_enabled=lambda: True,
            is_configured=lambda: True,
            is_public_client=lambda: False,
            is_external_oauth21_provider=lambda: False,
            client_id="client-id",
            client_secret="client-secret",
            get_oauth_base_url=lambda: "https://workspace-mcp.example.test",
            redirect_path="/oauth2callback",
        ),
    )
    server_module.configure_server_for_http()
    return captured


@pytest.mark.parametrize(
    ("env_value", "expected"),
    [(None, True), ("true", True), ("false", False), ("0", False)],
)
def test_enable_cimd_env_reaches_google_provider(monkeypatch, env_value, expected):
    if env_value is None:
        monkeypatch.delenv("WORKSPACE_MCP_OAUTH_PROXY_ENABLE_CIMD", raising=False)
    else:
        monkeypatch.setenv("WORKSPACE_MCP_OAUTH_PROXY_ENABLE_CIMD", env_value)

    captured = _configure_with_fake_provider(monkeypatch)

    assert captured["enable_cimd"] is expected


class _RejectingStore:
    """Inner store that refuses one key the way Firestore's sanitizer does."""

    def __init__(self):
        self.data = {"ok": {"v": 1}}

    def _check(self, key):
        if key.startswith("S_"):
            raise InvalidKeyError(key)

    async def get(self, key, *, collection=None):
        self._check(key)
        return self.data.get(key)

    async def get_many(self, keys, *, collection=None):
        for key in keys:
            self._check(key)
        return [self.data.get(key) for key in keys]

    async def ttl(self, key, *, collection=None):
        self._check(key)
        return (self.data.get(key), None)

    async def delete(self, key, *, collection=None):
        self._check(key)
        return self.data.pop(key, None) is not None


@pytest.mark.asyncio
async def test_missing_on_invalid_key_wrapper_reads_unstorable_keys_as_absent():
    store = MissingOnInvalidKeyWrapper(key_value=_RejectingStore())

    assert await store.get("S_bad") is None
    assert await store.get("ok") == {"v": 1}
    assert await store.get_many(["ok", "S_bad"]) == [{"v": 1}, None]
    assert await store.ttl("S_bad") == (None, None)
    assert await store.delete("S_bad") is False


def test_external_provider_session_cap_is_thirty_days():
    assert external_oauth_provider._MAX_SESSION_TIME == 30 * 24 * 60 * 60


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content", "expected"), [("abc123\n", "abc123"), ("\n", None), (None, None)]
)
async def test_health_reports_the_deployed_commit(
    monkeypatch, tmp_path, content, expected
):
    path = tmp_path / "DEPLOYED_COMMIT"
    if content is not None:
        path.write_text(content)
    monkeypatch.setattr(server_module, "_DEPLOYED_COMMIT_FILE", path)

    response = await server_module.health_check(None)

    assert response.status_code == 200
    assert json.loads(response.body)["commit"] == expected
