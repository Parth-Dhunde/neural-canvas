"""Live checks of the B2 behaviour the design depends on (run by the owner, with approval).

    B2_ENDPOINT=... B2_REGION=... B2_BUCKET=... B2_KEY_ID=... B2_APPLICATION_KEY=... \
        python -m app.cloud.probe_b2 [--cap-test]

Writes only under ``probe/<random>/`` and deletes every version it created. Checks:
1. PutObject returns a VersionId; HEAD by version returns custom metadata.
2. Two writes to one key create two versions; ListObjectVersions lists both with sizes.
3. A presigned GET pinned to the first version returns the first version's bytes.
4. DeleteObject by VersionId removes that version without adding a hide marker.
5. The client makes exactly one attempt (no SDK retries).
6. (--cap-test) S3 PutObject with ``X-Bz-Test-Mode: force_cap_exceeded``: status and code.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import uuid
from pathlib import Path

import httpx

from app.cloud.settings import CloudSettings
from app.cloud.storage import B2ObjectStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cloud.probe_b2")
    parser.add_argument("--cap-test", action="store_true")
    args = parser.parse_args(argv)
    settings = CloudSettings()
    if not all([settings.b2_endpoint, settings.b2_bucket, settings.b2_key_id.get_secret_value()]):
        print("Set B2_ENDPOINT, B2_REGION, B2_BUCKET, B2_KEY_ID and B2_APPLICATION_KEY.", file=sys.stderr)
        return 2
    store = B2ObjectStore(settings)
    key = f"probe/{uuid.uuid4().hex}/probe.bin"
    results: list[tuple[str, bool, str]] = []
    created: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        first, second = Path(tmp, "a"), Path(tmp, "b")
        first.write_bytes(b"first-version-" + uuid.uuid4().bytes)
        second.write_bytes(b"second-version-" + uuid.uuid4().bytes)
        try:
            v1 = store.put_object(key, first, first.stat().st_size, "application/octet-stream", {"nc-attempt": "probe-1"}, 60)
            created.append(v1)
            meta = store.head_version(key, v1) or {}
            results.append(("PutObject returns VersionId; HEAD returns metadata", meta.get("nc-attempt") == "probe-1", v1))
            v2 = store.put_object(key, second, second.stat().st_size, "application/octet-stream", {"nc-attempt": "probe-2"}, 60)
            created.append(v2)
            listed = store.list_versions(key)
            sizes = {v.version_id: v.size for v in listed}
            results.append(("Two writes make two listed versions with sizes",
                            sizes.get(v1) == first.stat().st_size and sizes.get(v2) == second.stat().st_size, str(sizes)))
            url = store.presign_get(key, v1, 60, "probe.bin", "application/octet-stream")
            body = httpx.get(url, timeout=30).content
            results.append(("Presigned GET is pinned to the requested version", body == first.read_bytes(), f"{len(body)} bytes"))
            store.delete_version(key, v2)
            created.remove(v2)
            after = store.list_versions(key)
            results.append(("Delete by version removes it with no hide marker",
                            [v.version_id for v in after] == [v1] and not any(v.is_delete_marker for v in after),
                            str([(v.version_id, v.is_delete_marker) for v in after])))
            retries = store._new_client(pool=1).meta.config.retries
            results.append(("Client makes a single attempt (no SDK retries)", retries.get("total_max_attempts") == 1, str(retries)))
            if args.cap_test:
                client = store._new_client(pool=1)
                client.meta.events.register("before-sign.s3.PutObject",
                                            lambda request, **_: request.headers.__setitem__("X-Bz-Test-Mode", "force_cap_exceeded"))
                try:
                    client.put_object(Bucket=settings.b2_bucket, Key=key + ".cap", Body=b"x")
                    results.append(("Cap test header refuses S3 PutObject", False, "write was accepted"))
                except Exception as exc:  # record exactly what B2 returned
                    response = getattr(exc, "response", {}) or {}
                    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
                    code = response.get("Error", {}).get("Code")
                    results.append(("Cap test header refuses S3 PutObject", status == 403, f"{status} {code}"))
                for v in store.list_versions(key + ".cap"):
                    store.delete_version(key + ".cap", v.version_id)
        finally:
            for version in created:
                store.delete_version(key, version)
    width = max(len(name) for name, _, _ in results)
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'}  {name:<{width}}  {detail}")
    print(f"Leftover versions under the probe key: {len(store.list_versions(key))}")
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
