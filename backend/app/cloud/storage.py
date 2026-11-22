"""Object storage for the cloud API. Render is the only writer to B2.

Only this module calls ``put_object`` / ``delete_object``; a lint test enforces that, and that
there is no presigned PUT, server-side copy, multipart upload or delete-by-name anywhere.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from app.cloud.settings import CloudSettings


@dataclass(frozen=True)
class VersionInfo:
    key: str
    version_id: str
    size: int
    last_modified: datetime
    is_delete_marker: bool = False


class DefiniteWriteFailure(Exception):
    """B2 answered with a client error (4xx): the write was refused."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(f"B2 refused the write: {status} {code}")
        self.status = status
        self.code = code


class AmbiguousWriteFailure(Exception):
    """The outcome is unknown (timeout, connection reset, 5xx). Never release on this."""


class ObjectStore(Protocol):
    def put_object(self, key: str, path: Path, size: int, content_type: str,
                   metadata: dict[str, str], deadline_seconds: float) -> str: ...

    def list_versions(self, key: str) -> list[VersionInfo]: ...

    def head_version(self, key: str, version_id: str) -> dict[str, str] | None: ...

    def delete_version(self, key: str, version_id: str) -> None: ...

    def presign_get(self, key: str, version_id: str, ttl_seconds: int, filename: str,
                    content_type: str) -> str: ...

    def scan(self) -> list[VersionInfo]: ...


class _DeadlineReader:
    """File wrapper that aborts the upload once the local send deadline passes."""

    def __init__(self, path: Path, deadline: float) -> None:
        self._file = path.open("rb")
        self._deadline = deadline
        self.sent = 0

    def read(self, size: int = -1) -> bytes:
        if time.monotonic() > self._deadline:
            raise TimeoutError("local send deadline passed")
        chunk = self._file.read(size)
        self.sent += len(chunk)
        return chunk

    def seek(self, offset: int, whence: int = 0) -> int:
        return self._file.seek(offset, whence)

    def tell(self) -> int:
        return self._file.tell()

    def close(self) -> None:
        self._file.close()


class B2ObjectStore:
    """Backblaze B2 through its S3-compatible API (boto3)."""

    def __init__(self, settings: CloudSettings) -> None:
        self._settings = settings
        self._bucket = settings.b2_bucket
        self._client = self._new_client(pool=4)

    def _new_client(self, *, pool: int):
        import boto3
        from botocore.config import Config

        config = Config(
            region_name=self._settings.b2_region,
            signature_version="s3v4",
            retries={"total_max_attempts": 1, "mode": "standard"},  # SDK retries would add versions
            connect_timeout=5,
            read_timeout=30,
            max_pool_connections=pool,
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        )
        return boto3.client(
            "s3",
            endpoint_url=self._settings.b2_endpoint,
            aws_access_key_id=self._settings.b2_key_id.get_secret_value(),
            aws_secret_access_key=self._settings.b2_application_key.get_secret_value(),
            config=config,
        )

    def put_object(self, key, path, size, content_type, metadata, deadline_seconds) -> str:
        from botocore.exceptions import ClientError

        # One client per attempt (one connection) so closing it proves this attempt stopped.
        client = self._new_client(pool=1)
        body = _DeadlineReader(path, time.monotonic() + deadline_seconds)
        try:
            response = client.put_object(
                Bucket=self._bucket, Key=key, Body=body, ContentLength=size,
                ContentType=content_type, Metadata=metadata,
            )
        except ClientError as exc:
            status = int(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0))
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if 400 <= status < 500 and status not in (408, 429):
                raise DefiniteWriteFailure(status, code) from exc
            raise AmbiguousWriteFailure(f"{status} {code}") from exc
        except Exception as exc:  # timeouts, resets, local deadline
            raise AmbiguousWriteFailure(type(exc).__name__) from exc
        finally:
            body.close()
            client.close()
        version = response.get("VersionId")
        if not version:
            raise AmbiguousWriteFailure("B2 returned no VersionId")
        return version

    def list_versions(self, key: str) -> list[VersionInfo]:
        versions: list[VersionInfo] = []
        kwargs = {"Bucket": self._bucket, "Prefix": key}
        while True:
            page = self._client.list_object_versions(**kwargs)
            for item in page.get("Versions", []):
                if item["Key"] == key:
                    versions.append(VersionInfo(key, item["VersionId"], int(item["Size"]), item["LastModified"]))
            for item in page.get("DeleteMarkers", []):
                if item["Key"] == key:
                    versions.append(VersionInfo(key, item["VersionId"], 0, item["LastModified"], True))
            if not page.get("IsTruncated"):
                return versions
            kwargs["KeyMarker"] = page["NextKeyMarker"]
            kwargs["VersionIdMarker"] = page["NextVersionIdMarker"]

    def head_version(self, key: str, version_id: str) -> dict[str, str] | None:
        from botocore.exceptions import ClientError

        try:
            response = self._client.head_object(Bucket=self._bucket, Key=key, VersionId=version_id)
        except ClientError:
            return None
        meta = {k.lower(): v for k, v in (response.get("Metadata") or {}).items()}
        meta["__size"] = str(response.get("ContentLength", ""))
        return meta

    def delete_version(self, key: str, version_id: str) -> None:
        # Always by version: deleting by name would only add a hide marker.
        self._client.delete_object(Bucket=self._bucket, Key=key, VersionId=version_id)

    def presign_get(self, key, version_id, ttl_seconds, filename, content_type) -> str:
        if not version_id:
            raise ValueError("presigned reads must be version-pinned")
        return self._client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self._bucket, "Key": key, "VersionId": version_id,
                "ResponseContentDisposition": f'attachment; filename="{filename}"',
                "ResponseContentType": content_type,
                "ResponseCacheControl": "private, max-age=3600",
            },
            ExpiresIn=ttl_seconds,
        )

    def scan(self) -> list[VersionInfo]:
        versions: list[VersionInfo] = []
        paginator = self._client.get_paginator("list_object_versions")
        for page in paginator.paginate(Bucket=self._bucket):
            for item in page.get("Versions", []):
                versions.append(VersionInfo(item["Key"], item["VersionId"], int(item["Size"]), item["LastModified"]))
            for item in page.get("DeleteMarkers", []):
                versions.append(VersionInfo(item["Key"], item["VersionId"], 0, item["LastModified"], True))
        uploads = self._client.get_paginator("list_multipart_uploads")
        for page in uploads.paginate(Bucket=self._bucket):
            for upload in page.get("Uploads", []):
                parts = self._client.list_parts(Bucket=self._bucket, Key=upload["Key"], UploadId=upload["UploadId"])
                size = sum(int(p["Size"]) for p in parts.get("Parts", []))
                versions.append(VersionInfo(f"multipart:{upload['Key']}", upload["UploadId"], size, upload["Initiated"]))
        return versions
