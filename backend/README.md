# NeuralCanvas Backend

FastAPI backend for [NeuralCanvas](../README.md).

See the [repository README](../README.md) for installation, configuration, and API overview.

## Quick start

Use Python 3.10 (it must match the Python that Instant-NGP's `pyngp` bindings were built for).

```bash
python3.10 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

## Tests

```bash
pip install -r requirements-test.txt   # pytest, pgserver for the cloud database tests, …
python -m pytest -q
```

Cloud mode (the Render API and the GPU worker) is described in the repository README: [Cloud mode](../README.md#cloud-mode) and [GPU worker](../README.md#gpu-worker).
