from __future__ import annotations

import json
from pathlib import Path

from pydantic import SecretStr

from pm_path_arb.common.security import ApiCredentials
from pm_path_arb.common.time import utc_now
from pm_path_arb.config.settings import EnvSettings


def _credentials_from_env_settings(settings: EnvSettings) -> ApiCredentials | None:
    if (
        settings.polymarket_api_key
        and settings.polymarket_api_secret is not None
        and settings.polymarket_api_passphrase is not None
    ):
        return ApiCredentials(
            key=settings.polymarket_api_key,
            secret=settings.polymarket_api_secret,
            passphrase=settings.polymarket_api_passphrase,
            created_at=utc_now(),
        )
    return None


class InMemoryAuthCredentialStore:
    def __init__(self, initial: ApiCredentials | None = None) -> None:
        self._credentials = initial

    @classmethod
    def from_env_settings(cls, settings: EnvSettings) -> "InMemoryAuthCredentialStore":
        return cls(_credentials_from_env_settings(settings))

    def load(self) -> ApiCredentials | None:
        return self._credentials

    def save(self, credentials: ApiCredentials) -> None:
        self._credentials = credentials

    def clear(self) -> None:
        self._credentials = None


class FileAuthCredentialStore:
    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)

    @classmethod
    def from_env_settings(cls, settings: EnvSettings) -> "FileAuthCredentialStore":
        if not settings.polymarket_api_credentials_json:
            raise ValueError("POLYMARKET_API_CREDENTIALS_JSON is required for file credential storage")

        store = cls(settings.polymarket_api_credentials_json)
        if store.load() is None:
            credentials = _credentials_from_env_settings(settings)
            if credentials is not None:
                store.save(credentials)
        return store

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> ApiCredentials | None:
        if not self._path.exists():
            return None

        payload = json.loads(self._path.read_text(encoding="utf-8"))
        return ApiCredentials(
            key=str(payload["key"]),
            secret=SecretStr(str(payload["secret"])),
            passphrase=SecretStr(str(payload["passphrase"])),
            created_at=payload["created_at"],
        )

    def save(self, credentials: ApiCredentials) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "key": credentials.key,
            "secret": credentials.secret.get_secret_value(),
            "passphrase": credentials.passphrase.get_secret_value(),
            "created_at": credentials.created_at.isoformat(),
        }
        self._path.write_text(
            json.dumps(payload, indent=2, sort_keys=True),
            encoding="utf-8",
        )

    def clear(self) -> None:
        if self._path.exists():
            self._path.unlink()
