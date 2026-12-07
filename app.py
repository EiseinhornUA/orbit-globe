"""Modal app "orbit-globe": 3D Earth with every tracked object in orbit.

Deploy to your own Modal workspace (create the two secrets below first).
Rebuild the catalogue right after deploying, so the page and the data match:
    cd frontend && npm run build && cd ..
    modal deploy app.py
    modal run app.py::refresh_catalog

Secrets: ``spacetrack`` (SPACETRACK_USER, SPACETRACK_PASS), ``orbit-globe-auth`` (ORBIT_USER, ORBIT_PASS).
Volume ``orbit-globe-data``: raw source cache, catalogue files, baked tiles.

The catalogue is refreshed on demand, not on a schedule, so the app needs no
scheduled-function slot on the Modal plan. When someone opens the app
and the catalogue is older than ``REFRESH_AFTER_S``, the web function starts a
refresh in the background and serves the current file meanwhile.
"""
from __future__ import annotations

import os
from pathlib import Path

import modal

app = modal.App("orbit-globe")

ROOT = Path(__file__).parent
DATA_DIR = Path("/data")
REFRESH_AFTER_S = 2 * 3600      # CelesTrak publishes new element sets about every 2 hours
RELOAD_EVERY_S = 300            # how often a running container re-reads the volume
RESPAWN_GUARD_S = 900           # one container asks for a refresh at most this often
STATIC_DIR = Path("/app/static")

image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install("fastapi==0.115.6", "httpx==0.28.1")
    .add_local_python_source("backend")
    .add_local_dir(ROOT / "frontend" / "dist", str(STATIC_DIR))
)

data_volume = modal.Volume.from_name("orbit-globe-data", create_if_missing=True)
spacetrack_secret = modal.Secret.from_name("spacetrack")
auth_secret = modal.Secret.from_name("orbit-globe-auth")


@app.function(
    image=image,
    volumes={str(DATA_DIR): data_volume},
    secrets=[spacetrack_secret],
    timeout=1500,
    # One run at a time: a second request waits, then finds the source cache
    # fresh and downloads nothing, which keeps within the providers' limits.
    max_containers=1,
)
def refresh_catalog() -> dict:
    """Rebuild the catalogue from CelesTrak and Space-Track."""
    from backend.refresh import refresh

    stats = refresh(DATA_DIR)
    data_volume.commit()
    summary = {k: v for k, v in stats.items() if not isinstance(v, (dict, list))}
    print(summary, stats["fetch_log"])
    return summary


@app.function(
    image=image,
    volumes={str(DATA_DIR): data_volume},
    secrets=[auth_secret],
    min_containers=0,
    scaledown_window=600,
)
@modal.concurrent(max_inputs=200)
@modal.asgi_app()
def web():
    import threading
    import time
    from datetime import datetime, timezone

    from backend.refresh import catalogue_age_seconds
    from backend.web import create_app

    user, password = os.environ.get("ORBIT_USER"), os.environ.get("ORBIT_PASS")
    if not user or not password:
        # Without both values the app would be served to anyone, silently.
        raise RuntimeError("Secret orbit-globe-auth must set ORBIT_USER and ORBIT_PASS.")

    lock = threading.Lock()
    last_check = [float("-inf")]
    last_spawn = [float("-inf")]

    def reload_volume() -> None:
        """Every few minutes: pick up a refreshed catalogue, and ask for a refresh when it has gone stale."""
        with lock:
            if time.monotonic() - last_check[0] < RELOAD_EVERY_S:
                return
            last_check[0] = time.monotonic()   # set first, so a failure is not retried on every request
            try:
                data_volume.reload()
            except Exception as exc:           # for example files open in another request
                print(f"volume reload skipped, serving the current view: {exc}")
            stale = catalogue_age_seconds(DATA_DIR, datetime.now(timezone.utc)) > REFRESH_AFTER_S
            if stale and time.monotonic() - last_spawn[0] > RESPAWN_GUARD_S:
                try:
                    refresh_catalog.spawn()
                    last_spawn[0] = time.monotonic()
                except Exception as exc:       # the page still has a catalogue to show
                    print(f"could not start a catalogue refresh: {exc}")

    return create_app(DATA_DIR, STATIC_DIR, user, password, reload_volume)
