from __future__ import annotations

from typing import Protocol

from pm_path_arb.common.security import ApiCredentials


class AuthCredentialStore(Protocol):
    def load(self) -> ApiCredentials | None:
        ...

    def save(self, credentials: ApiCredentials) -> None:
        ...

    def clear(self) -> None:
        ...
