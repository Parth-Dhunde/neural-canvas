"""B2 adapter against moto (real botocore), resource limits, lint rules and local-mode isolation."""

from __future__ import annotations

import asyncio
import hashlib
import re
import subprocess
import sys
import tracemalloc
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from app.cloud.settings import CloudSettings
from app.cloud.transfer import (
    CapacityError,
    ReceiveFailed,
    ReceiveRejected,
    TransferGate,
    receive_body,
)

BACKEND = Path(__file__).resolve().parents[2]
CLOUD = BACKEND / "app" / "cloud"


# ----------------------------------------------------------------------------- B2 adapter (moto)
@pytest.fixture
def b2(monkeypatch):
    moto = pytest.importorskip("moto")
    import boto3

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with moto.mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="nc-test")
        s3.put_bucket_versioning(Bucket="nc-test", VersioningConfiguration={"Status": "Enabled"})
        from app.cloud.storage import B2ObjectStore

        settings = CloudSettings(B2_ENDPOINT="https://s3.us-east-1.amazonaws.com", B2_REGION="us-east-1",
                                 B2_BUCKET="nc-test", B2_KEY_ID="testing", B2_APPLICATION_KEY="testing")
        yield B2ObjectStore(settings), s3


def test_b2_store_put_list_head_delete_presign(b2, tmp_path):
    store, s3 = b2
    path = tmp_path / "f"
    path.write_bytes(b"\xff\xd8\xff" + b"1" * 997)
    key = "jobs/job_000001/7/attempts/abc/a.jpg"
    v1 = store.put_object(key, path, 1000, "image/jpeg", {"nc-attempt": "abc"}, 60)
    v2 = store.put_object(key, path, 1000, "image/jpeg", {"nc-attempt": "abc"}, 60)
    versions = store.list_versions(key)
    assert {v.version_id for v in versions} == {v1, v2} and all(v.size == 1000 for v in versions)
    assert store.head_version(key, v1)["nc-attempt"] == "abc"
    url = store.presign_get(key, v1, 60, "a.jpg", "image/jpeg")
    query = parse_qs(urlparse(url).query)
    assert query["versionId"] == [v1] and query["X-Amz-Expires"] == ["60"]
    assert "attachment" in query["response-content-disposition"][0]
    with pytest.raises(ValueError):
        store.presign_get(key, "", 60, "a.jpg", "image/jpeg")
    store.delete_version(key, v2)
    assert [v.version_id for v in store.list_versions(key)] == [v1]
    assert not [v for v in store.scan() if v.is_delete_marker]  # never deletes by name
    assert len(store.scan()) == 1


def test_b2_store_does_not_retry_puts():
    from app.cloud.storage import B2ObjectStore

    settings = CloudSettings(B2_ENDPOINT="https://s3.example.invalid", B2_REGION="r", B2_BUCKET="b",
                             B2_KEY_ID="k", B2_APPLICATION_KEY="s")
    client = B2ObjectStore(settings)._new_client(pool=1)
    assert client.meta.config.retries["total_max_attempts"] == 1  # no hidden SDK retry
    assert client.meta.config.request_checksum_calculation == "when_required"


# ----------------------------------------------------------------------------- transfer limits
def chunks(data: bytes, size: int = 1024 * 1024, delay: float = 0.0):
    async def gen():
        for start in range(0, len(data), size):
            if delay:
                await asyncio.sleep(delay)
            yield data[start : start + size]
    return gen()


def test_receive_streams_without_buffering(tmp_path):
    data = b"glTF" + bytes(100 * 1024 * 1024 - 4)
    digest = hashlib.sha256(data).hexdigest()
    tracemalloc.start()
    asyncio.run(receive_body(chunks(data), tmp_path / "f.part", len(data), digest, "model/gltf-binary"))
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    # The test's own 100 MB buffer is allocated before tracing; receiving adds < 32 MB.
    assert peak < 32 * 1024 * 1024
    assert (tmp_path / "f.part").stat().st_size == len(data)


def test_receive_rejects_and_fails_correctly(tmp_path):
    good = b"\xff\xd8\xff" + b"x" * 1000
    h = hashlib.sha256(good).hexdigest()
    with pytest.raises(ReceiveRejected, match="SHA-256"):
        asyncio.run(receive_body(chunks(good[:-1] + b"y"), tmp_path / "a", len(good), h, "image/jpeg"))
    with pytest.raises(ReceiveRejected, match="larger"):
        asyncio.run(receive_body(chunks(good + b"z"), tmp_path / "b", len(good), h, "image/jpeg"))
    with pytest.raises(ReceiveFailed, match="interrupted"):
        asyncio.run(receive_body(chunks(good[:500]), tmp_path / "c", len(good), h, "image/jpeg"))
    png = b"\x89PNG\r\n\x1a\n" + b"p" * 100
    with pytest.raises(ReceiveRejected, match="type"):
        asyncio.run(receive_body(chunks(png), tmp_path / "d", len(png), hashlib.sha256(png).hexdigest(), "image/jpeg"))


def test_receive_idle_timeout(tmp_path, monkeypatch):
    import app.cloud.transfer as transfer

    monkeypatch.setattr(transfer, "IDLE_TIMEOUT_SECONDS", 0.05)
    data = b"\xff\xd8\xff" + b"x" * 3000
    with pytest.raises(ReceiveFailed, match="stalled"):
        asyncio.run(receive_body(chunks(data, size=1000, delay=0.2), tmp_path / "f", len(data),
                                 hashlib.sha256(data).hexdigest(), "image/jpeg"))


def test_receive_disk_full_is_a_retryable_failure(tmp_path, monkeypatch):
    import app.cloud.transfer as transfer

    def full(handle, digest, chunk):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(transfer, "_write_and_hash", full)
    data = b"\xff\xd8\xff" + b"x" * 100
    with pytest.raises(ReceiveFailed) as exc:
        asyncio.run(receive_body(chunks(data), tmp_path / "f", len(data), hashlib.sha256(data).hexdigest(), "image/jpeg"))
    assert exc.value.status == 507


def test_gate_limits_concurrency_and_disk_and_cleans_up(tmp_path):
    gate = TransferGate(root=tmp_path / "t", max_concurrent=2, disk_budget=512 * 1024**2, disk_reserve=256 * 1024**2)
    gate.reset()
    a = gate.acquire(100 * 1024**2)
    b = gate.acquire(100 * 1024**2)
    with pytest.raises(CapacityError):
        gate.acquire(1)  # third concurrent transfer
    gate.release(a)
    with pytest.raises(CapacityError):
        gate.acquire(200 * 1024**2)  # 100 + 200 MiB > 512 − 256 MiB
    gate.path_for(b).write_bytes(b"x")
    gate.release(b)
    assert not gate.path_for(b).exists()
    # A crashed process leaves files: a restart (reset) removes the whole folder
    stale_dir = tmp_path / "t" / "oldboot"
    stale_dir.mkdir()
    (stale_dir / "dead.part").write_bytes(b"x")
    gate.reset()
    assert not stale_dir.exists()


# ----------------------------------------------------------------------------- lint rules
FORBIDDEN = re.compile(
    r"generate_presigned_post|['\"]put_object['\"]\s*,|copy_object|CopyObject|create_multipart_upload|"
    r"upload_part|complete_multipart_upload|upload_file|upload_fileobj"
)


def test_only_the_storage_module_writes_to_b2():
    for path in CLOUD.rglob("*.py"):
        text = path.read_text()
        assert not FORBIDDEN.search(text), f"forbidden S3 call in {path}"
        # probe_b2.py is the owner's live-check tool; it writes only under probe/.
        if path.name not in ("storage.py", "probe_b2.py"):
            assert "put_object(" not in text or path.name == "writer.py", path
            assert ".delete_object(" not in text, path
    storage = (CLOUD / "storage.py").read_text()
    assert storage.count(".put_object(") == 1
    assert "delete_object(Bucket=self._bucket, Key=key, VersionId=version_id)" in storage
    assert '"get_object"' in storage and '"put_object"' not in storage  # presigned reads only


def test_local_app_never_imports_cloud_code():
    code = "import sys; import app.main; print(any(m.startswith('app.cloud') for m in sys.modules))"
    result = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False"


def test_cloud_api_does_not_import_the_pipeline_or_engines():
    code = ("import sys; import app.cloud.main, app.cloud.api; "
            "print(sorted(m for m in sys.modules if m.startswith(('app.pipeline', 'app.engines', 'app.services', 'app.api'))))")
    result = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]"
