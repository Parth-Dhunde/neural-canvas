"""Workstation status for the UI: online / waiting / offline / error, and hardware telemetry."""

from __future__ import annotations

import asyncio

from app.cloud import CODE_VERSION
from app.cloud.queue import WORKER_CONTACT_INTERVAL_SECONDS, WORKER_ONLINE_WINDOW_SECONDS
from app.cloud.worker import runner
from app.cloud.worker.runner import CloudWorker

from test_cloud_api import cloud, owner_headers, worker_headers  # noqa: F401
from test_cloud_worker import FakeBridge, make_api, owner_get, stack  # noqa: F401

HARDWARE = {"status": "CPU 7% · GPU 0%", "gpu": "NVIDIA GeForce RTX 2050 · 0% · VRAM 0/4.0 GB",
            "driver": "610.43.02", "cuda": "13.3", "memory": "5.8/15.4 GB RAM · 0/4.0 GB VRAM",
            "temperature": "N/A"}


def hello(client, view):
    r = client.post("/api/worker/v1/hello", json={"worker_id": "gpu1", "version": CODE_VERSION, "system_view": view},
                    headers=worker_headers())
    assert r.status_code == 200, r.text


def status(client) -> dict:
    return client.get("/api/cloud/worker", headers=owner_headers()).json()


def test_no_worker_yet_is_offline_without_hardware(cloud):  # noqa: F811
    s = status(cloud)
    assert (s["online"], s["state"], s["hardware"], s["last_seen"]) == (False, "offline", None, None)
    assert s["stale_after_seconds"] == WORKER_ONLINE_WINDOW_SECONDS


def test_online_worker_reports_real_hardware_only(cloud):  # noqa: F811
    hello(cloud, {"hardware": {**HARDWARE, "secret_path": "/home/x", "gpu": HARDWARE["gpu"]},
                  "worker_state": {"status": "ok", "message": None}})
    s = status(cloud)
    assert s["online"] and s["state"] == "online" and s["message"] is None
    assert s["hardware"] == {**HARDWARE, "temperature": None}  # "N/A" is missing, not a value
    assert "secret_path" not in s["hardware"]


def test_hardware_fields_are_bounded_and_optional(cloud):  # noqa: F811
    hello(cloud, {"hardware": {"gpu": "x" * 500, "driver": "", "cuda": 12}})
    hw = status(cloud)["hardware"]
    assert len(hw["gpu"]) == 120 and hw["driver"] is None and hw["cuda"] is None and hw["memory"] is None
    hello(cloud, {"hardware": {"gpu": "N/A", "driver": "N/A"}})
    assert status(cloud)["hardware"] is None  # nothing valid reported


def test_stale_heartbeat_is_offline_and_shows_no_stale_values(cloud):  # noqa: F811
    hello(cloud, {"hardware": HARDWARE, "worker_state": {"status": "error", "message": "disk full"}})
    cloud.owner_conn.execute("UPDATE neuralcanvas.worker_status SET last_seen = now() - interval '10 minutes'")
    s = status(cloud)
    assert (s["online"], s["state"], s["hardware"], s["message"]) == (False, "offline", None, None)
    assert s["last_seen"] is not None


def test_waiting_and_error_states_are_reported(cloud):  # noqa: F811
    hello(cloud, {"worker_state": {"status": "waiting", "message": "A local job is using the GPU."}})
    assert (status(cloud)["state"], status(cloud)["message"]) == ("waiting", "A local job is using the GPU.")
    hello(cloud, {"worker_state": {"status": "error", "message": "Less than 10 GB free"}})
    assert status(cloud)["state"] == "error"
    hello(cloud, {"worker_state": {"status": "bogus"}})  # unknown states are not errors
    assert status(cloud)["state"] == "online"


def test_claim_and_heartbeat_keep_the_worker_online(cloud):  # noqa: F811
    hello(cloud, {"hardware": HARDWARE})
    cloud.owner_conn.execute("UPDATE neuralcanvas.worker_status SET last_seen = now() - interval '10 minutes'")
    cloud.post("/api/worker/v1/claim", json={"worker_id": "gpu1"}, headers=worker_headers())  # idle poll
    s = status(cloud)
    assert s["online"] and s["hardware"]["driver"] == "610.43.02"  # the stored view is kept


def test_stale_threshold_matches_the_worker_contact_intervals():
    assert WORKER_ONLINE_WINDOW_SECONDS == 4 * WORKER_CONTACT_INTERVAL_SECONDS
    for interval in (runner.POLL_SECONDS, runner.HEARTBEAT_SECONDS, runner.HELLO_REFRESH_SECONDS):
        assert interval <= WORKER_CONTACT_INTERVAL_SECONDS


# ----------------------------------------------------------------------------- the worker side
class HardwareBridge(FakeBridge):
    def __init__(self, root, hardware):
        super().__init__(root)
        self.hardware = hardware

    async def system_view(self):
        return {**await super().system_view(), "hardware": self.hardware}


class CountingAPI:
    def __init__(self, api):
        self.api = api
        self.hellos: list[dict | None] = []

    def __getattr__(self, name):
        return getattr(self.api, name)

    async def hello(self, view):
        self.hellos.append(view)
        return await self.api.hello(view)


def test_worker_reports_hardware_and_reconnects_with_fresh_telemetry(stack):  # noqa: F811
    async def scenario():
        api = make_api(stack)
        bridge = HardwareBridge(stack["root"], HARDWARE)
        await CloudWorker(api, bridge, local_backend_url=None, min_free_bytes=0).run(once=True)
        s = (await owner_get(stack, "/api/cloud/worker")).json()
        assert s["state"] == "online" and s["hardware"]["gpu"].startswith("NVIDIA")

        stack["owner"].execute("UPDATE neuralcanvas.worker_status SET last_seen = now() - interval '10 minutes'")
        assert (await owner_get(stack, "/api/cloud/worker")).json()["state"] == "offline"

        bridge.hardware = {**HARDWARE, "driver": "611.00"}  # workstation updated while away
        await CloudWorker(api, bridge, local_backend_url=None, min_free_bytes=0).run(once=True)
        s = (await owner_get(stack, "/api/cloud/worker")).json()
        assert s["state"] == "online" and s["hardware"]["driver"] == "611.00"
        await api.close()
    asyncio.run(scenario())


def test_full_disk_is_reported_as_a_worker_error(stack):  # noqa: F811
    async def scenario():
        api = make_api(stack)
        worker = CloudWorker(api, FakeBridge(stack["root"]), local_backend_url=None, min_free_bytes=10**18)
        assert await worker.poll_once() is False
        s = (await owner_get(stack, "/api/cloud/worker")).json()
        assert s["state"] == "error" and "10 GB" in s["message"]
        await api.close()
    asyncio.run(scenario())


def test_reports_are_not_repeated_needlessly(stack):  # noqa: F811
    async def scenario():
        counting = CountingAPI(make_api(stack))
        worker = CloudWorker(counting, FakeBridge(stack["root"]), local_backend_url=None, min_free_bytes=0)
        await worker.report("ok")
        await worker.report("ok")  # unchanged and not due: nothing sent
        assert len(counting.hellos) == 1 and counting.hellos[0]["worker_state"]["status"] == "ok"
        await worker.report("waiting", "busy", touch=True)  # changed: full view
        await worker.report("waiting", "busy", touch=True)  # unchanged: light hello (last_seen only)
        assert [h is None for h in counting.hellos] == [False, False, True]
        await counting.api.close()
    asyncio.run(scenario())


def test_local_bridge_adds_hardware_and_survives_a_failing_probe():
    from app.cloud.worker.bridge import LocalBridge

    async def scenario(fail: bool):
        bridge = object.__new__(LocalBridge)  # no local app needed: the HTTP calls are faked

        async def fake_json(method, path, **kwargs):
            if path == "/api/hardware":
                if fail:
                    raise RuntimeError("local GET /api/hardware failed: 500")
                return {**HARDWARE, "gpu": "/dev/nvidia0"}  # absolute paths never leave
            return {"ok": True}
        bridge._json = fake_json
        return await bridge.system_view()

    view = asyncio.run(scenario(False))
    assert view["engines"] == {"ok": True} and view["hardware"]["driver"] == "610.43.02"
    assert view["hardware"]["gpu"] is None
    assert asyncio.run(scenario(True))["hardware"] is None
