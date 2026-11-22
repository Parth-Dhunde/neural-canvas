"""Cloud API configuration, read from environment variables only (never from files in Git).

Every value is validated before the API starts; a partially configured deployment refuses to
start rather than running with missing protections.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
ORIGIN = re.compile(r"^https://[A-Za-z0-9.-]+(:\d+)?$|^http://(localhost|127\.0\.0\.1)(:\d+)?$")


class CloudConfigError(RuntimeError):
    """Raised when cloud mode is not enabled or its configuration is invalid."""


class CloudSettings(BaseSettings):
    # No env_file: deployed configuration comes from the platform's environment variables.
    model_config = SettingsConfigDict(extra="ignore")

    cloud_mode: str = Field(default="", alias="CLOUD_MODE")
    database_url: SecretStr = Field(default=SecretStr(""), alias="DATABASE_URL")
    b2_endpoint: str = Field(default="", alias="B2_ENDPOINT")
    b2_region: str = Field(default="", alias="B2_REGION")
    b2_bucket: str = Field(default="", alias="B2_BUCKET")
    b2_key_id: SecretStr = Field(default=SecretStr(""), alias="B2_KEY_ID")
    b2_application_key: SecretStr = Field(default=SecretStr(""), alias="B2_APPLICATION_KEY")
    owner_token_sha256: str = Field(default="", alias="OWNER_TOKEN_SHA256")
    # Comma-separated; two entries allow rotating the worker token without downtime.
    worker_token_sha256: str = Field(default="", alias="WORKER_TOKEN_SHA256")
    transfer_allowed_origin: str = Field(default="", alias="TRANSFER_ALLOWED_ORIGIN")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    # Resource limits (Revision 7 §5). Not secrets; defaults match the approved design.
    transfer_tmp_dir: Path = Field(default=Path("/tmp/nc-transfer"), alias="TRANSFER_TMP_DIR")
    max_concurrent_transfers: int = Field(default=2, ge=1, le=8, alias="MAX_CONCURRENT_TRANSFERS")
    temp_disk_budget_bytes: int = Field(default=512 * 1024**2, ge=64 * 1024**2, alias="TEMP_DISK_BUDGET_BYTES")
    temp_disk_reserve_bytes: int = Field(default=256 * 1024**2, ge=0, alias="TEMP_DISK_RESERVE_BYTES")
    db_pool_max: int = Field(default=3, ge=1, le=4, alias="DB_POOL_MAX")
    reconcile_interval_seconds: int = Field(default=60, ge=5, le=3600, alias="RECONCILE_INTERVAL_SECONDS")

    @property
    def owner_hashes(self) -> list[str]:
        return [self.owner_token_sha256.strip().lower()] if self.owner_token_sha256.strip() else []

    @property
    def worker_hashes(self) -> list[str]:
        return [part.strip().lower() for part in self.worker_token_sha256.split(",") if part.strip()]


def validate_cloud_settings(settings: CloudSettings) -> list[str]:
    """Return a list of problems; empty means the configuration is complete and consistent."""
    problems: list[str] = []
    if settings.cloud_mode != "1":
        problems.append("CLOUD_MODE must be 1 to run the cloud API")
    url = settings.database_url.get_secret_value()
    if not url.startswith(("postgresql://", "postgres://")):
        problems.append("DATABASE_URL must be a postgresql:// URL")
    for name, value in (
        ("B2_ENDPOINT", settings.b2_endpoint),
        ("B2_REGION", settings.b2_region),
        ("B2_BUCKET", settings.b2_bucket),
        ("B2_KEY_ID", settings.b2_key_id.get_secret_value()),
        ("B2_APPLICATION_KEY", settings.b2_application_key.get_secret_value()),
    ):
        if not value.strip():
            problems.append(f"{name} is required")
    if settings.b2_endpoint and not (settings.b2_endpoint.startswith("https://")
                                     or re.match(r"^http://127\.0\.0\.1:\d+$", settings.b2_endpoint)):
        problems.append("B2_ENDPOINT must be an https:// URL (http://127.0.0.1 only for local tests)")
    if not settings.owner_hashes or not all(SHA256_HEX.match(h) for h in settings.owner_hashes):
        problems.append("OWNER_TOKEN_SHA256 must be a 64-character lowercase hex SHA-256")
    worker = settings.worker_hashes
    if not worker or len(worker) > 2 or not all(SHA256_HEX.match(h) for h in worker):
        problems.append("WORKER_TOKEN_SHA256 must be one or two comma-separated SHA-256 hex values")
    if set(worker) & set(settings.owner_hashes):
        problems.append("The worker token must differ from the owner token")
    if not ORIGIN.match(settings.transfer_allowed_origin.strip()):
        problems.append("TRANSFER_ALLOWED_ORIGIN must be an https origin, e.g. https://example.vercel.app")
    if settings.temp_disk_reserve_bytes >= settings.temp_disk_budget_bytes:
        problems.append("TEMP_DISK_RESERVE_BYTES must be smaller than TEMP_DISK_BUDGET_BYTES")
    return problems


def require_valid(settings: CloudSettings) -> CloudSettings:
    problems = validate_cloud_settings(settings)
    if problems:
        raise CloudConfigError("Cloud API refused to start: " + "; ".join(problems))
    return settings


@lru_cache
def get_cloud_settings() -> CloudSettings:
    return CloudSettings()
