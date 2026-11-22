"""NeuralCanvas cloud mode (Render API, Neon PostgreSQL, Backblaze B2, pull-based GPU worker).

Nothing in local mode imports this package: ``app.main`` (the local backend) never references
``app.cloud``. The cloud API is a separate ASGI app, ``app.cloud.main:app``, that refuses to
start unless ``CLOUD_MODE=1`` and its configuration validates. The GPU worker is a separate
process, ``python -m app.cloud.worker``, that runs the unchanged local pipeline inside its own
isolated ``cloud-worker/jobs`` directory.
"""

CODE_VERSION = "1.0.0"
