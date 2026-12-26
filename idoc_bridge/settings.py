"""All settings, read from the environment. .env.example lists them."""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path

ROOT = Path(__file__).parent.parent


@dataclass(frozen=True)
class Settings:
    database: str = "var/bridge.db"
    mapping_file: str = str(ROOT / "config" / "mapping.toml")
    ui: str = str(ROOT / "ui" / "dist")

    partner: str = "IDOCBRIDGE"  # the partner number the ERP knows this bridge by
    erp_partner: str = "ERPCLNT800"  # the partner number and client of the ERP, for goods movements
    erp_client: str = "800"
    erp_url: str = "http://127.0.0.1:8321"
    erp_token: str = field(default="", repr=False)
    warehouse_url: str = "http://127.0.0.1:8322"
    warehouse_token: str = field(default="", repr=False)

    workers: int = 4
    timeout_seconds: float = 5.0  # for one request
    lease_seconds: float = 30.0  # after this long, a worker that has not finished is taken for dead
    retry_base_seconds: float = 2.0  # doubles with every attempt
    retry_most_seconds: float = 300.0
    attempts: int = 6  # then the message goes to the dead letters
    most_bytes: int = 2_000_000  # for one transmission
    allowed_hosts: tuple[str, ...] = ("127.0.0.1", "localhost")

    def __post_init__(self) -> None:
        if self.lease_seconds <= self.timeout_seconds:
            raise ValueError("BRIDGE_LEASE_SECONDS must be longer than BRIDGE_TIMEOUT_SECONDS")
        if self.attempts < 1 or self.workers < 0:
            raise ValueError("BRIDGE_ATTEMPTS must be at least 1 and BRIDGE_WORKERS not negative")


def load() -> Settings:
    settings = Settings()
    names = {
        "BRIDGE_DB": "database",
        "BRIDGE_MAPPING_FILE": "mapping_file",
        "BRIDGE_UI": "ui",
        "BRIDGE_PARTNER": "partner",
        "ERP_PARTNER": "erp_partner",
        "ERP_CLIENT": "erp_client",
        "ERP_URL": "erp_url",
        "ERP_TOKEN": "erp_token",
        "WAREHOUSE_URL": "warehouse_url",
        "WAREHOUSE_TOKEN": "warehouse_token",
        "BRIDGE_WORKERS": "workers",
        "BRIDGE_TIMEOUT_SECONDS": "timeout_seconds",
        "BRIDGE_LEASE_SECONDS": "lease_seconds",
        "BRIDGE_RETRY_BASE_SECONDS": "retry_base_seconds",
        "BRIDGE_RETRY_MOST_SECONDS": "retry_most_seconds",
        "BRIDGE_ATTEMPTS": "attempts",
        "BRIDGE_MOST_BYTES": "most_bytes",
        "BRIDGE_ALLOWED_HOSTS": "allowed_hosts",
    }
    given: dict[str, object] = {}
    for variable, name in names.items():
        if text := os.environ.get(variable, ""):
            default = getattr(settings, name)
            try:
                given[name] = tuple(text.split(",")) if isinstance(default, tuple) else type(default)(text)
            except ValueError:
                raise SystemExit(f"{variable} is not a {type(default).__name__}: {text}") from None
    return replace(settings, **given)  # type: ignore[arg-type]
