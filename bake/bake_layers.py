"""Orbit Globe stage 4: bake the optional map-tile layers onto the Modal volume.

Two layers, both standard XYZ web-mercator tiles (256 px, y counted from the top)
under ``/data/tiles/<layer>/<z>/<x>/<y>.png`` on the volume ``orbit-globe-data``:

``night``   NASA Black Marble 2016 city lights, upscaled 2x by a super-resolution
            network on a Modal GPU, zoom 0 to 9.
``clouds``  White tiles whose transparency is the cloud cover of one day, derived
            on CPU from NASA VIIRS daily imagery and NASA's VIIRS cloud mask,
            zoom 0 to 6.

Every command is run from the project root as:

    modal run bake/bake_layers.py::<entrypoint>

Entrypoints, in the order they are meant to be used:

    night_prepare   download the source once, store it as one chunked array (CPU)
    night_sample    upscale five small regions on ONE GPU, save before/after
                    pictures to bake/review/, print the cost of a full run
    night_full      bake the whole night layer (run only after the sample passed)
    night_review    save pictures stitched from the finished tiles to bake/review/
    clouds          build the whole cloud layer and its review pictures (CPU)
    status          count the tiles on the volume
    publish         write /data/tiles/manifest.json so the app starts using layers

Nothing here writes outside ``/data/tiles/night``, ``/data/tiles/clouds`` and
``/data/bake-work``, except ``publish``, which writes the manifest and is a
separate, deliberate step.
"""

import datetime
import io
import json
import math
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import modal

# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------

APP_NAME = "orbit-globe-bake"
VOLUME_NAME = "orbit-globe-data"
DATA_DIR = Path("/data")
TILES_DIR = DATA_DIR / "tiles"
WORK_DIR = DATA_DIR / "bake-work"
MANIFEST_FILE = TILES_DIR / "manifest.json"
TILE_PX = 256
TILE_WRITE_THREADS = 8
# Rows resampled in one go when a lat/lon picture is turned into web mercator.
# Within so few rows latitude is as good as linear in y (off by under 0.02 px).
WARP_BAND_PX = 64

# Kept gentle on NASA's servers: a plain client name and few requests at a time.
USER_AGENT = "orbit-globe/1.0"
GIBS_MAX_CONCURRENCY = 8
GIBS_RETRIES = 5
GIBS_URL = "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/{layer}/default/{date}/{matrix_set}/{z}/{y}/{x}.{ext}"
# ``date: None`` means the layer is daily and the caller names the day.
# ``indexed`` layers are palette pictures whose palette index carries the value.
GIBS_LAYERS = {
    "night": {"layer": "VIIRS_Black_Marble", "date": "2016-01-01", "matrix_set": "GoogleMapsCompatible_Level8", "ext": "png"},
    "true-colour": {"layer": "VIIRS_NOAA20_CorrectedReflectance_TrueColor", "date": None, "matrix_set": "GoogleMapsCompatible_Level9", "ext": "jpg"},
    # NASA's cloud mask for the afternoon and the after-midnight pass. Index 0 is
    # "no data"; index i stands for a clear-sky confidence of (i - 1) / 100
    # (read from gibs.earthdata.nasa.gov/colormaps/v1.3/VIIRS_Clear_Sky_Confidence.xml).
    "clear-sky-day": {"layer": "VIIRS_NOAA20_Clear_Sky_Confidence_Day", "date": None, "matrix_set": "GoogleMapsCompatible_Level7", "ext": "png", "indexed": True},
    "clear-sky-night": {"layer": "VIIRS_NOAA20_Clear_Sky_Confidence_Night", "date": None, "matrix_set": "GoogleMapsCompatible_Level7", "ext": "png", "indexed": True},
    "blue-marble": {"layer": "BlueMarble_ShadedRelief_Bathymetry", "date": "2004-08-01", "matrix_set": "GoogleMapsCompatible_Level8", "ext": "jpeg"},
}

# ---- night lights: source ----
# Eight 21600 x 21600 GeoTIFFs, 15 arc-seconds per pixel (about 463 m at the equator).
BLACK_MARBLE_URL = "https://assets.science.nasa.gov/content/dam/science/esd/eo/images/imagerecords/144000/144898/BlackMarble_2016_{name}_geo.tif"
BLACK_MARBLE_NAMES = ("A1", "B1", "C1", "D1", "A2", "B2", "C2", "D2")
SOURCE_TILE_PX = 21600
SOURCE_PX_PER_DEG = 240
MOSAIC_W, MOSAIC_H = 360 * SOURCE_PX_PER_DEG, 180 * SOURCE_PX_PER_DEG
MOSAIC_CHUNK_PX = 2160
NIGHT_WORK_DIR = WORK_DIR / "night"
NIGHT_MOSAIC = NIGHT_WORK_DIR / "mosaic.zarr"
NIGHT_LIGHT_MASK = NIGHT_WORK_DIR / "light_mask.npy"
NIGHT_READY_MARKER = NIGHT_WORK_DIR / "source.ready"

# ---- night lights: what counts as a light ----
# The picture is not black where there are no lights: ocean is about (4, 5, 14),
# land (12..36, .., 25..62) and ice about (43, .., 85), always much bluer than red.
# Lights are warm. A pixel is a light when red - 0.75 * blue reaches 8 (observed:
# the unlit base map stayed below 2 in every area sampled, lights go up to 160).
# NASA's picture also has a 2 x 2 px orange dot at many 10-degree grid crossings,
# over open ocean too (seen at 10 N 140 W, in GIBS as well). They count as lights
# here and are baked as they are.
LIGHT_BLUE_WEIGHT = 0.75
LIGHT_WARMTH_MIN = 8.0

# ---- night lights: super-resolution ----
SR_SCALE = 2
# Both were tried on the sample regions on 2026-12-06 (pictures in bake/review/).
# NASA's picture draws each light as a hard-edged square with a dark rim.
SR_MODELS = {
    # Trained to undo plain bicubic downsampling with the least pixel error. Tried
    # first because it has no incentive to invent texture. It failed the visual
    # check: it reproduces the squares and their dark rims even more sharply, which
    # looks harsher than plain bicubic.
    "swinir-classical-x2": {
        "file": "001_classicalSR_DF2K_s64w8_SwinIR-M_x2.pth",
        "url": "https://github.com/JingyunLiang/SwinIR/releases/download/v0.0/001_classicalSR_DF2K_s64w8_SwinIR-M_x2.pth",
    },
    # Adversarially trained on photos degraded with blur, noise and ringing. It
    # passed: squares become compact glowing points, the dark rims go, no light
    # appeared that is not in the source, and the total light stayed within
    # -4 % .. +7 % of the bicubic version. It is less faithful pixel by pixel
    # (about 30 dB against 37 dB when shrunk back onto the source).
    "realesrgan-x2plus": {
        "file": "RealESRGAN_x2plus.pth",
        "url": "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.1/RealESRGAN_x2plus.pth",
    },
}
DEFAULT_SR_MODEL = "realesrgan-x2plus"
MODEL_DIR = Path("/models")
# The mosaic is upscaled in fixed 256 px patches on one world-wide grid, so two
# neighbouring bake blocks compute identical pixels for a patch they share. Each
# patch is given 24 px of surroundings and only its centre is kept, which hides
# the seams (256 + 2 * 24 = 304 is a multiple of 8, which both networks need).
SR_PATCH = 256
SR_PAD = 24
SR_BATCH = 16

# ---- night lights: tiles ----
NIGHT_MAX_ZOOM = 9
# One unit of work is the area of one zoom-4 tile: 8192 x 8192 px at zoom 9.
NIGHT_BLOCK_ZOOM = 4
# Up to this zoom every tile is written. Above it only tiles containing a light
# are: Cesium shows the nearest loaded ancestor for a missing tile, so dark areas
# fall back to this level instead of leaving holes.
NIGHT_KEEP_ALL_MAX_ZOOM = 5
NIGHT_GPU = "L40S"
NIGHT_GPU_CONTAINERS = 4

# ---- night lights: sample ----
# Centres (lat, lon) of the regions upscaled before any full run. The last one is
# there for its dense, faint village lights, which is where smearing would show.
SAMPLE_REGIONS = {
    "western-europe": (51.0, 4.4),
    "us-northeast": (40.75, -73.95),
    "nile-delta": (30.6, 31.2),
    "japan": (35.68, 139.75),
    "north-india": (26.85, 80.95),
}
SAMPLE_REGION_PX = 2048          # side of one region at zoom 9
REVIEW_COLUMN_PX = 512           # width of one column of a review picture
TIMING_BLOCK = (8, 5)            # zoom-4 block over western Europe, used to time the non-GPU work
# Bake blocks (x, y) whose top-left corner lies among lights: four blocks meet
# there, so a seam between separately baked blocks would show in the finished tiles.
NIGHT_SEAM_CHECKS = {"spain-0E-41N": (8, 6), "illinois-90W-41N": (4, 6), "greece-22.5E-41N": (9, 6)}

# ---- clouds ----
CLOUDS_MAX_ZOOM = 6
CLOUDS_WORK_DIR = WORK_DIR / "clouds"
CLOUDS_BUILT_FILE = CLOUDS_WORK_DIR / "built.json"
# Where a cloud is comes from NASA's cloud mask, which uses the thermal bands and so
# tells cloud from snow, ice and bright sand. (Colour alone cannot: on 2026-12-05
# the thick ice cloud of a storm and the snow of Kazakhstan had the same
# blue-versus-1.6 um contrast.) NASA calls a pixel cloudy below a clear-sky
# confidence of 0.66 and probably clear above 0.95; opacity ramps between the two.
CLOUD_MASK_CLOUDY_BELOW = 0.66
CLOUD_MASK_CLEAR_ABOVE = 0.95
# How thick a cloud looks comes from true colour. Whiteness = the smallest of red,
# green, blue (0..1), high only for pixels both bright and colourless. Opacity rises
# in a straight line between these, so white laid over a dark sea reproduces the
# brightness seen from orbit and storms keep their texture.
CLOUD_WHITENESS_CLEAR = 0.15
CLOUD_WHITENESS_OPAQUE = 0.95
# Where there is no daylight picture (the polar night), the after-midnight mask is
# used alone, at one fixed opacity and well blurred, because it has no texture of
# its own and its passes meet in straight seams. The two are blended over
# CLOUD_DAY_EDGE_FEATHER_PX pixels (at the top zoom) inside the edge of the
# daylight picture.
CLOUD_NIGHT_OPACITY = 0.7
CLOUD_NIGHT_SOFTEN_SIGMA_PX = 3.0
CLOUD_DAY_EDGE_FEATHER_PX = 96
CLOUD_DAY_MIN_BRIGHTNESS = 4     # true-colour pixels darker than this are "no picture"
# The mask still calls some permanent snow cloud (seen on the Himalayan crest). Where
# the cloud-free Blue Marble base is itself white, between these whiteness values,
# the cloud is dropped: white on white would not show anyway.
CLOUD_BASE_WHITE_FROM = 0.60
CLOUD_BASE_WHITE_FULL = 0.85
CLOUD_SOFTEN_SIGMA_PX = 0.8      # takes the JPEG blocks and mask stair-steps off the edges
CLOUD_MIN_ALPHA = 8              # a tile whose strongest pixel is below this is not written
CLOUD_DAILY_SOURCES = ("true-colour", "clear-sky-day", "clear-sky-night")
CLOUD_FIXED_SOURCES = ("blue-marble",)
CLOUD_REVIEW_REGIONS = {
    "storm-south-indian-ocean": (-46.0, 47.5),
    "sahara": (23.0, 10.0),
    "greenland": (64.0, -42.0),
    "himalaya": (30.0, 85.0),
    "antarctica-coast": (-70.0, 20.0),
    "north-america-snow": (50.0, -100.0),
}
CLOUD_REVIEW_BACKDROP = (10, 20, 40)   # the cloud layer on its own is shown over this colour
CLOUD_REVIEW_PX = 1024           # side of one review region at the layer's top zoom

# ---- money ----
# USD per second, read from modal.com/pricing on 2026-12-06.
GPU_USD_PER_SECOND = {"A10": 0.000275, "L40S": 0.000553, "H200": 0.001386}
# Seconds added per GPU container for what cannot be measured from inside it:
# start-up before this file is imported and the idle wait before scale-down.
GPU_UNMEASURED_SECONDS = 45
GPU_SCALEDOWN_SECONDS = 15
SPEND_FILE = Path(__file__).parent / "SPEND.md"
REVIEW_DIR = Path(__file__).parent / "review"
# Function results above 2 MiB travel through Modal's blob storage. Review pictures
# are sent in pieces below that so they stay on the API connection.
TRANSFER_CHUNK_BYTES = 1 << 20

# When this file was imported. Inside a container that is shortly after its start,
# so the difference to "now" is how long the container has been billed, less start-up.
CONTAINER_BORN = time.monotonic()

# --------------------------------------------------------------------------
# Modal objects
# --------------------------------------------------------------------------

app = modal.App(APP_NAME)
volume = modal.Volume.from_name(VOLUME_NAME, create_if_missing=True)


def download_sr_weights() -> None:
    """Put the network weights into the image so no container downloads them again."""
    import urllib.request

    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    for spec in SR_MODELS.values():
        urllib.request.urlretrieve(spec["url"], MODEL_DIR / spec["file"])


cpu_image = modal.Image.debian_slim(python_version="3.12").pip_install(
    "numpy==2.1.3",
    "pillow==11.0.0",
    "opencv-python-headless==4.10.0.84",
    "tifffile==2024.9.20",
    "imagecodecs==2024.9.22",
    "zarr==2.18.3",
    "numcodecs==0.13.1",
    "httpx==0.28.1",
)
gpu_image = cpu_image.pip_install("torch==2.5.1", "torchvision==0.20.1", "spandrel==0.4.2").run_function(download_sr_weights)

with cpu_image.imports():
    import cv2
    import httpx
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont

# --------------------------------------------------------------------------
# Web-mercator arithmetic
# --------------------------------------------------------------------------


def lonlat_to_pixel(lon: float, lat: float, zoom: int) -> tuple[float, float]:
    """World pixel coordinates of a place at a zoom level."""
    world = TILE_PX << zoom
    x = (lon + 180.0) / 360.0 * world
    y = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * world
    return x, y


def pixel_centres_lonlat(zoom: int, px0: int, py0: int, width: int, height: int):
    """Longitude of every pixel column and latitude of every pixel row of an area."""
    world = TILE_PX << zoom
    lon = (np.arange(px0, px0 + width) + 0.5) / world * 360.0 - 180.0
    lat = np.degrees(np.arctan(np.sinh(np.pi * (1.0 - 2.0 * (np.arange(py0, py0 + height) + 0.5) / world))))
    return lon, lat


def mercator_row_to_lat(row: float, zoom: int) -> float:
    """Latitude of a horizontal pixel edge (``row`` counted from the top of the world)."""
    return math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * row / (TILE_PX << zoom)))))


def warp_to_mercator(source, px_per_deg: int, origin_x: int, origin_y: int,
                     zoom: int, px0: int, py0: int, width: int, height: int):
    """Resample part of a plain lat/lon picture onto a web-mercator pixel area, bicubic.

    ``source`` has ``px_per_deg`` pixels per degree and its first pixel is pixel
    (``origin_x``, ``origin_y``) of the whole-world picture at that resolution.

    Longitude is linear in x and, over a thin band of rows, latitude is linear in
    y, so every band is one ordinary picture resize. Pillow's resize widens its
    filter where the picture shrinks (near the equator the source is finer than
    the tiles), which a per-pixel lookup would not do and which avoids aliasing.
    """
    world = TILE_PX << zoom
    picture = Image.fromarray(source)
    left = px0 / world * 360.0 * px_per_deg - origin_x
    right = (px0 + width) / world * 360.0 * px_per_deg - origin_x
    out = np.empty((height, width, 3), np.uint8)
    for first in range(0, height, WARP_BAND_PX):
        rows = min(WARP_BAND_PX, height - first)
        top = (90.0 - mercator_row_to_lat(py0 + first, zoom)) * px_per_deg - origin_y
        bottom = (90.0 - mercator_row_to_lat(py0 + first + rows, zoom)) * px_per_deg - origin_y
        out[first:first + rows] = np.asarray(picture.resize((width, rows), Image.Resampling.BICUBIC, box=(left, top, right, bottom)))
    return out


# --------------------------------------------------------------------------
# NASA GIBS tiles (clouds source, and the "what the app shows today" reference)
# --------------------------------------------------------------------------


def fetch_gibs_tile(client, layer_key: str, date: str | None, z: int, x: int, y: int):
    """One GIBS tile as an RGB array (palette indices for an indexed layer), or None where the layer has none."""
    spec = GIBS_LAYERS[layer_key]
    url = GIBS_URL.format(layer=spec["layer"], date=spec["date"] or date, matrix_set=spec["matrix_set"],
                          z=z, y=y, x=x, ext=spec["ext"])
    for attempt in range(GIBS_RETRIES):
        try:
            reply = client.get(url)
        except httpx.HTTPError:
            reply = None
        if reply is not None and reply.status_code == 200:
            picture = Image.open(io.BytesIO(reply.content))
            if not spec.get("indexed"):
                return np.asarray(picture.convert("RGB"))
            # An indexed layer answers with a blank non-palette tile where it has no data.
            return np.asarray(picture) if picture.mode == "P" else None
        if reply is not None and reply.status_code in (400, 404):
            return None
        time.sleep(2 ** attempt)
    raise RuntimeError(f"GIBS did not serve {url} in {GIBS_RETRIES} attempts")


def fetch_gibs_area(layer_key: str, date: str | None, zoom: int, px0: int, py0: int, width: int, height: int):
    """A pixel area of a GIBS layer, stitched from its tiles. Missing tiles stay zero.

    Returns the picture and the number of tiles GIBS did not have.
    """
    tiles_across = 1 << zoom
    tx0, tx1 = px0 // TILE_PX, (px0 + width - 1) // TILE_PX
    ty0, ty1 = max(py0 // TILE_PX, 0), min((py0 + height - 1) // TILE_PX, tiles_across - 1)
    channels = () if GIBS_LAYERS[layer_key].get("indexed") else (3,)
    canvas = np.zeros(((ty1 - ty0 + 1) * TILE_PX, (tx1 - tx0 + 1) * TILE_PX, *channels), np.uint8)
    wanted = [(tx, ty) for ty in range(ty0, ty1 + 1) for tx in range(tx0, tx1 + 1)]
    missing = 0
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60, follow_redirects=True) as client:
        with ThreadPoolExecutor(GIBS_MAX_CONCURRENCY) as pool:
            tiles = pool.map(lambda t: fetch_gibs_tile(client, layer_key, date, zoom, t[0] % tiles_across, t[1]), wanted)
            for (tx, ty), tile in zip(wanted, tiles):
                if tile is None:
                    missing += 1
                    continue
                canvas[(ty - ty0) * TILE_PX:(ty - ty0 + 1) * TILE_PX, (tx - tx0) * TILE_PX:(tx - tx0 + 1) * TILE_PX] = tile
    left, top = px0 - tx0 * TILE_PX, py0 - ty0 * TILE_PX
    return canvas[top:top + height, left:left + width], missing


# --------------------------------------------------------------------------
# Tiles on the volume
# --------------------------------------------------------------------------


def write_png(path: Path, pixels) -> int:
    """Save one tile and return its size in bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(pixels).save(path, format="PNG", compress_level=6)
    return path.stat().st_size


def empty_layer_dir(layer: str) -> None:
    """Remove a layer's tiles so a rebuild cannot leave tiles of an earlier run behind."""
    shutil.rmtree(TILES_DIR / layer, ignore_errors=True)
    (TILES_DIR / layer).mkdir(parents=True, exist_ok=True)


def measure_layer(layer: str) -> dict:
    """Tile count and bytes of a layer, per zoom level."""
    per_zoom = {}
    layer_dir = TILES_DIR / layer
    for zoom_dir in sorted(layer_dir.iterdir(), key=lambda p: int(p.name)) if layer_dir.exists() else []:
        sizes = [f.stat().st_size for f in zoom_dir.rglob("*.png")]
        per_zoom[zoom_dir.name] = {"tiles": len(sizes), "bytes": sum(sizes)}
    return {
        "tiles": sum(z["tiles"] for z in per_zoom.values()),
        "bytes": sum(z["bytes"] for z in per_zoom.values()),
        "per_zoom": per_zoom,
    }


# --------------------------------------------------------------------------
# Night lights: source
# --------------------------------------------------------------------------


def light_pixels(rgb):
    """True where a pixel shows artificial light instead of the dark-blue base map."""
    return rgb[..., 0].astype(np.float32) - LIGHT_BLUE_WEIGHT * rgb[..., 2] >= LIGHT_WARMTH_MIN


def read_native_window(mosaic, y0: int, y1: int, x0: int, x1: int):
    """Rows y0..y1 and columns x0..x1 of the mosaic; outside it the edge pixel repeats.

    Repeating instead of wrapping around at 180 degrees keeps this simple. It
    only affects the 24 px of surroundings given to patches on that meridian,
    which is almost all open ocean.
    """
    cy0, cy1 = max(y0, 0), min(y1, MOSAIC_H)
    cx0, cx1 = max(x0, 0), min(x1, MOSAIC_W)
    core = mosaic[cy0:cy1, cx0:cx1]
    return np.pad(core, ((cy0 - y0, y1 - cy1), (cx0 - x0, x1 - cx1), (0, 0)), mode="edge")


def compute_light_mask(mosaic):
    """For every 256 px patch of the mosaic: does it contain a light?"""
    rows, cols = math.ceil(MOSAIC_H / SR_PATCH), math.ceil(MOSAIC_W / SR_PATCH)
    mask = np.zeros((rows, cols), bool)
    strip_rows = 8
    for j0 in range(0, rows, strip_rows):
        j1 = min(j0 + strip_rows, rows)
        strip = read_native_window(mosaic, j0 * SR_PATCH, j1 * SR_PATCH, 0, cols * SR_PATCH)
        mask[j0:j1] = light_pixels(strip).reshape(j1 - j0, SR_PATCH, cols, SR_PATCH).any(axis=(1, 3))
    return mask


def open_night_source():
    """The mosaic and the map of patches the network should upscale.

    A patch goes to the network when it or one of its eight neighbours holds a
    light, so the glow of a town that crosses a patch border is treated alike on
    both sides. All other patches are plain base map and get bicubic upscaling.
    """
    import zarr

    mosaic = zarr.open(str(NIGHT_MOSAIC), mode="r")
    lit = np.load(NIGHT_LIGHT_MASK)
    sr_mask = cv2.dilate(lit.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)
    return mosaic, sr_mask


@app.function(image=cpu_image, volumes={str(DATA_DIR): volume}, cpu=8, memory=16384, timeout=3600)
def prepare_night_source() -> dict:
    """Download Black Marble 2016 once and keep it as one chunked array on the volume.

    The eight GeoTIFFs are fetched one after another (about 2.4 GB in total). Each
    says where it sits on the globe; that is read from the file, not assumed from
    its name. Returns facts about the result, including a small picture of the
    light mask for a sanity check.
    """
    import numcodecs
    import tifffile
    import zarr

    if not NIGHT_READY_MARKER.exists():
        NIGHT_WORK_DIR.mkdir(parents=True, exist_ok=True)
        mosaic = zarr.open(str(NIGHT_MOSAIC), mode="w", shape=(MOSAIC_H, MOSAIC_W, 3), dtype="u1",
                           chunks=(MOSAIC_CHUNK_PX, MOSAIC_CHUNK_PX, 3),
                           compressor=numcodecs.Blosc(cname="zstd", clevel=3))
        placed = set()
        with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=120, follow_redirects=True) as client:
            for name in BLACK_MARBLE_NAMES:
                local = Path("/tmp") / f"{name}.tif"
                with client.stream("GET", BLACK_MARBLE_URL.format(name=name)) as reply:
                    reply.raise_for_status()
                    with open(local, "wb") as out:
                        for piece in reply.iter_bytes(1 << 20):
                            out.write(piece)
                with tifffile.TiffFile(local) as tif:
                    page = tif.pages[0]
                    scale = page.tags["ModelPixelScaleTag"].value
                    tie = page.tags["ModelTiepointTag"].value
                    pixels = page.asarray()
                assert pixels.shape == (SOURCE_TILE_PX, SOURCE_TILE_PX, 3) and pixels.dtype == np.uint8, (name, pixels.shape)
                assert abs(scale[0] * SOURCE_PX_PER_DEG - 1) < 1e-6 and abs(scale[1] * SOURCE_PX_PER_DEG - 1) < 1e-6, (name, scale)
                col = round((tie[3] + 180.0) * SOURCE_PX_PER_DEG - tie[0])
                row = round((90.0 - tie[4]) * SOURCE_PX_PER_DEG - tie[1])
                assert col % SOURCE_TILE_PX == 0 and row % SOURCE_TILE_PX == 0, (name, tie)
                mosaic[row:row + SOURCE_TILE_PX, col:col + SOURCE_TILE_PX] = pixels
                placed.add((row, col))
                local.unlink()
                print(f"{name}: placed at row {row}, column {col}")
        assert len(placed) == len(BLACK_MARBLE_NAMES), f"tiles overlap: {sorted(placed)}"
        np.save(NIGHT_LIGHT_MASK, compute_light_mask(mosaic))
        NIGHT_READY_MARKER.write_text(datetime.datetime.now(datetime.timezone.utc).isoformat())
        volume.commit()

    _, sr_mask = open_night_source()
    lit = np.load(NIGHT_LIGHT_MASK)
    picture = cv2.resize(lit.astype(np.uint8) * 255, None, fx=4, fy=4, interpolation=cv2.INTER_NEAREST)
    return {
        "patches": int(lit.size),
        "patches_with_light": int(lit.sum()),
        "patches_for_network": int(sr_mask.sum()),
        "mask_png": cv2.imencode(".png", picture)[1].tobytes(),
    }


# --------------------------------------------------------------------------
# Night lights: upscaling and tile cutting
# --------------------------------------------------------------------------


class SuperResolver:
    """A 2x super-resolution network on the GPU, with a stopwatch on its work."""

    def __init__(self, model_key: str):
        import torch
        from spandrel import ModelLoader

        self.torch = torch
        self.model = ModelLoader().load_from_file(str(MODEL_DIR / SR_MODELS[model_key]["file"])).to("cuda").eval()
        assert self.model.scale == SR_SCALE, self.model.scale
        self.seconds = 0.0
        self.patches = 0
        # The first batch pays one-off set-up costs; run it now, uncounted, so timings are steady.
        self.upscale(np.zeros((SR_BATCH, SR_PATCH + 2 * SR_PAD, SR_PATCH + 2 * SR_PAD, 3), np.uint8))
        self.seconds = 0.0
        self.patches = 0

    def upscale(self, batch):
        """Upscale a stack of RGB patches (n, h, w, 3) and return (n, 2h, 2w, 3)."""
        torch = self.torch
        started = time.perf_counter()
        with torch.inference_mode():
            pixels = torch.from_numpy(batch).to("cuda").permute(0, 3, 1, 2).float().div_(255.0)
            result = self.model(pixels)
            if not torch.isfinite(result).all():
                raise RuntimeError("the network returned non-finite values")
            out = result.clamp_(0.0, 1.0).mul_(255.0).round_().byte().permute(0, 2, 3, 1).cpu().numpy()
        self.seconds += time.perf_counter() - started
        self.patches += len(batch)
        return out


def patch_range_for_area(zoom: int, px0: int, py0: int, width: int, height: int) -> tuple[int, int, int, int]:
    """Which patches of the world-wide grid a mercator pixel area needs: (j0, j1, i0, i1)."""
    lon, lat = pixel_centres_lonlat(zoom, px0, py0, width, height)
    x = (lon + 180.0) * SOURCE_PX_PER_DEG
    y = (90.0 - lat) * SOURCE_PX_PER_DEG
    reach = 2  # the bicubic resize reads up to two source pixels beyond a pixel centre
    return (int(math.floor((y.min() - reach) / SR_PATCH)), int(math.floor((y.max() + reach) / SR_PATCH)) + 1,
            int(math.floor((x.min() - reach) / SR_PATCH)), int(math.floor((x.max() + reach) / SR_PATCH)) + 1)


def upscale_patches(mosaic, sr_mask, resolver: "SuperResolver | None", j0: int, j1: int, i0: int, i1: int):
    """The mosaic patches j0..j1 x i0..i1 at twice the resolution.

    Patches flagged in ``sr_mask`` go through the network; the rest, and all of
    them when there is no network, are upscaled bicubically.
    """
    span = SR_PATCH + 2 * SR_PAD
    native = read_native_window(mosaic, j0 * SR_PATCH - SR_PAD, j1 * SR_PATCH + SR_PAD,
                                i0 * SR_PATCH - SR_PAD, i1 * SR_PATCH + SR_PAD)
    big = SR_PATCH * SR_SCALE
    out = np.empty(((j1 - j0) * big, (i1 - i0) * big, 3), np.uint8)

    def padded(j: int, i: int):
        return native[j * SR_PATCH:j * SR_PATCH + span, i * SR_PATCH:i * SR_PATCH + span]

    def place(j: int, i: int, upscaled) -> None:
        inner = SR_PAD * SR_SCALE
        out[j * big:(j + 1) * big, i * big:(i + 1) * big] = upscaled[inner:inner + big, inner:inner + big]

    for_network = []
    for j in range(j1 - j0):
        for i in range(i1 - i0):
            in_grid = 0 <= j0 + j < sr_mask.shape[0] and 0 <= i0 + i < sr_mask.shape[1]
            if resolver is not None and in_grid and sr_mask[j0 + j, i0 + i]:
                for_network.append((j, i))
            else:
                place(j, i, cv2.resize(padded(j, i), None, fx=SR_SCALE, fy=SR_SCALE, interpolation=cv2.INTER_CUBIC))
    for start in range(0, len(for_network), SR_BATCH):
        group = for_network[start:start + SR_BATCH]
        for (j, i), upscaled in zip(group, resolver.upscale(np.stack([padded(j, i) for j, i in group]))):
            place(j, i, upscaled)
    return out


def render_night_area(mosaic, sr_mask, resolver: "SuperResolver | None", zoom: int, px0: int, py0: int, width: int, height: int):
    """A web-mercator picture of part of the night mosaic, upscaled 2x on the way."""
    j0, j1, i0, i1 = patch_range_for_area(zoom, px0, py0, width, height)
    upscaled = upscale_patches(mosaic, sr_mask, resolver, j0, j1, i0, i1)
    return warp_to_mercator(upscaled, SOURCE_PX_PER_DEG * SR_SCALE, i0 * SR_PATCH * SR_SCALE, j0 * SR_PATCH * SR_SCALE,
                            zoom, px0, py0, width, height)


def night_block_origin(block: tuple[int, int]) -> tuple[int, int, int]:
    """Top-left pixel and side length of a bake block at the top zoom."""
    side = TILE_PX << (NIGHT_MAX_ZOOM - NIGHT_BLOCK_ZOOM)
    return block[0] * side, block[1] * side, side


def bake_night_block(block: tuple[int, int], mosaic, sr_mask, resolver: "SuperResolver | None", out_dir: Path) -> dict:
    """Render one block and write its tiles for the block zoom up to the top zoom.

    Lower zooms are 2x2 averages of the level above. A tile above
    NIGHT_KEEP_ALL_MAX_ZOOM is written only when it or a descendant holds a
    light, so a tile's ancestors always exist.
    """
    started = time.perf_counter()
    sr_before = (resolver.seconds, resolver.patches) if resolver else (0.0, 0)
    px0, py0, side = night_block_origin(block)
    image = render_night_area(mosaic, sr_mask, resolver, NIGHT_MAX_ZOOM, px0, py0, side, side)
    across = side // TILE_PX
    lit = light_pixels(image).reshape(across, TILE_PX, across, TILE_PX).any(axis=(1, 3))
    tiles = total_bytes = 0
    with ThreadPoolExecutor(TILE_WRITE_THREADS) as pool:
        for zoom in range(NIGHT_MAX_ZOOM, NIGHT_BLOCK_ZOOM - 1, -1):
            across = lit.shape[0]
            jobs = [(block[0] * across + tx, block[1] * across + ty,
                     image[ty * TILE_PX:(ty + 1) * TILE_PX, tx * TILE_PX:(tx + 1) * TILE_PX])
                    for ty in range(across) for tx in range(across)
                    if zoom <= NIGHT_KEEP_ALL_MAX_ZOOM or lit[ty, tx]]
            sizes = list(pool.map(lambda job: write_png(out_dir / str(zoom) / str(job[0]) / f"{job[1]}.png", job[2]), jobs))
            tiles += len(sizes)
            total_bytes += sum(sizes)
            if zoom > NIGHT_BLOCK_ZOOM:
                image = cv2.resize(image, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
                lit = lit.reshape(across // 2, 2, across // 2, 2).any(axis=(1, 3))
    return {
        "block": block,
        "tiles": tiles,
        "bytes": total_bytes,
        "seconds": time.perf_counter() - started,
        "sr_seconds": resolver.seconds - sr_before[0] if resolver else 0.0,
        "sr_patches": resolver.patches - sr_before[1] if resolver else 0,
        "container": os.environ.get("MODAL_TASK_ID", "local"),
        "container_age_s": time.monotonic() - CONTAINER_BORN,
    }


@app.function(image=cpu_image, volumes={str(DATA_DIR): volume}, cpu=8, memory=8192, timeout=1800)
def bake_night_block_cpu(block: tuple[int, int], scratch: bool = False) -> dict:
    """Bake a block that has no lights, on CPU.

    With ``scratch`` the tiles go to a throw-away folder: that is how the sample
    times everything except the network for a block that does have lights.
    """
    mosaic, sr_mask = open_night_source()
    stats = bake_night_block(block, mosaic, sr_mask, None, Path("/tmp/scratch-tiles") if scratch else TILES_DIR / "night")
    if not scratch:
        volume.commit()
    return stats


@app.function(image=cpu_image, volumes={str(DATA_DIR): volume}, timeout=600)
def plan_night_bake() -> dict:
    """Split the blocks into those with lights (GPU) and without (CPU), and count the network's work."""
    _, sr_mask = open_night_source()
    blocks_across = 1 << NIGHT_BLOCK_ZOOM
    gpu_blocks, cpu_blocks, patches = [], [], 0
    for by in range(blocks_across):
        for bx in range(blocks_across):
            px0, py0, side = night_block_origin((bx, by))
            j0, j1, i0, i1 = patch_range_for_area(NIGHT_MAX_ZOOM, px0, py0, side, side)
            count = int(sr_mask[max(j0, 0):j1, max(i0, 0):i1].sum())
            patches += count
            (gpu_blocks if count else cpu_blocks).append((bx, by))
    return {"gpu_blocks": gpu_blocks, "cpu_blocks": cpu_blocks, "sr_patches": patches}


@app.function(image=cpu_image, volumes={str(DATA_DIR): volume}, timeout=600)
def reset_night_layer() -> None:
    """Empty the night layer before a full bake."""
    empty_layer_dir("night")
    volume.commit()


@app.function(image=cpu_image, volumes={str(DATA_DIR): volume}, cpu=4, memory=4096, timeout=1800)
def finish_night_layer() -> dict:
    """Build the zoom levels below the block zoom from the block-zoom tiles, then measure the layer."""
    volume.reload()
    layer_dir = TILES_DIR / "night"
    for zoom in range(NIGHT_BLOCK_ZOOM - 1, -1, -1):
        for tx in range(1 << zoom):
            for ty in range(1 << zoom):
                quad = np.empty((2 * TILE_PX, 2 * TILE_PX, 3), np.uint8)
                for dx in (0, 1):
                    for dy in (0, 1):
                        child = Image.open(layer_dir / str(zoom + 1) / str(2 * tx + dx) / f"{2 * ty + dy}.png").convert("RGB")
                        quad[dy * TILE_PX:(dy + 1) * TILE_PX, dx * TILE_PX:(dx + 1) * TILE_PX] = np.asarray(child)
                write_png(layer_dir / str(zoom) / str(tx) / f"{ty}.png", cv2.resize(quad, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA))
    volume.commit()
    return measure_layer("night")


# --------------------------------------------------------------------------
# Review pictures
# --------------------------------------------------------------------------


def comparison_picture(title: str, columns: list[tuple[str, "np.ndarray"]]) -> bytes:
    """Equal-sized pictures side by side under a title, each with its own label, as PNG bytes."""
    gap, title_h, label_h = 8, 30, 26
    height, width = columns[0][1].shape[:2]
    sheet = Image.new("RGB", (len(columns) * width + (len(columns) + 1) * gap, title_h + label_h + height + gap), (24, 24, 24))
    draw = ImageDraw.Draw(sheet)
    draw.text((gap, 5), title, fill=(255, 255, 255), font=ImageFont.load_default(size=18))
    for index, (label, pixels) in enumerate(columns):
        left = gap + index * (width + gap)
        draw.text((left, title_h + 3), label, fill=(255, 220, 120), font=ImageFont.load_default(size=16))
        sheet.paste(Image.fromarray(pixels), (left, title_h + label_h))
    buffer = io.BytesIO()
    sheet.save(buffer, format="PNG")
    return buffer.getvalue()


def file_in_pieces(name: str, data: bytes):
    """Yield a file as ("file", name, piece) messages small enough to stay off blob storage."""
    for start in range(0, len(data), TRANSFER_CHUNK_BYTES):
        yield ("file", name, data[start:start + TRANSFER_CHUNK_BYTES])


def window_with_light_share(light, side: int, share: float) -> tuple[int, int]:
    """Top-left corner of the ``side`` px window whose share of light pixels is nearest to ``share``.

    Used to aim review crops at informative places: a mix of lights and dark,
    not a saturated city centre and not empty countryside.
    """
    step = side // 2
    best, best_gap = (0, 0), float("inf")
    for top in range(0, light.shape[0] - side + 1, step):
        for left in range(0, light.shape[1] - side + 1, step):
            gap = abs(float(light[top:top + side, left:left + side].mean()) - share)
            if gap < best_gap:
                best, best_gap = (top, left), gap
    return best


def psnr(a, b) -> float:
    """Peak signal-to-noise ratio between two 8-bit pictures, in dB."""
    error = float(np.mean((a.astype(np.float32) - b.astype(np.float32)) ** 2))
    return float("inf") if error == 0 else 10.0 * math.log10(255.0 ** 2 / error)


# --------------------------------------------------------------------------
# Night lights: GPU worker
# --------------------------------------------------------------------------


@app.cls(image=gpu_image, gpu=NIGHT_GPU, cpu=8, memory=24576, volumes={str(DATA_DIR): volume}, timeout=3600,
         max_containers=NIGHT_GPU_CONTAINERS, scaledown_window=GPU_SCALEDOWN_SECONDS)
class NightBaker:
    """Holds the network and the source open so every call only does its own block."""

    model_key: str = modal.parameter(default=DEFAULT_SR_MODEL)

    @modal.enter()
    def load(self) -> None:
        started = time.perf_counter()
        self.resolver = SuperResolver(self.model_key)
        self.mosaic, self.sr_mask = open_night_source()
        self.load_seconds = time.perf_counter() - started

    @modal.method()
    def bake_block(self, block: tuple[int, int]) -> dict:
        """Bake one block that has lights and commit its tiles."""
        stats = bake_night_block(block, self.mosaic, self.sr_mask, self.resolver, TILES_DIR / "night")
        volume.commit()
        return stats

    @modal.method()
    def sample_region(self, name: str):
        """Upscale one sample region and yield before/after pictures, then the timings.

        Three versions of the same zoom-9 area are compared: what the app shows
        today (the GIBS zoom-8 tiles enlarged 2x), the source resampled straight
        to zoom 9 with plain bicubic, and the source upscaled by the network.
        """
        lat, lon = SAMPLE_REGIONS[name]
        side = SAMPLE_REGION_PX
        centre_x, centre_y = lonlat_to_pixel(lon, lat, NIGHT_MAX_ZOOM)
        px0, py0 = int(centre_x - side / 2) // 2 * 2, int(centre_y - side / 2) // 2 * 2
        sr_before = (self.resolver.seconds, self.resolver.patches)

        j0, j1, i0, i1 = patch_range_for_area(NIGHT_MAX_ZOOM, px0, py0, side, side)
        upscaled = upscale_patches(self.mosaic, self.sr_mask, self.resolver, j0, j1, i0, i1)
        network = warp_to_mercator(upscaled, SOURCE_PX_PER_DEG * SR_SCALE, i0 * SR_PATCH * SR_SCALE, j0 * SR_PATCH * SR_SCALE,
                                   NIGHT_MAX_ZOOM, px0, py0, side, side)
        sr_seconds, sr_patches = self.resolver.seconds - sr_before[0], self.resolver.patches - sr_before[1]

        reach = 4
        native = read_native_window(self.mosaic, j0 * SR_PATCH - reach, j1 * SR_PATCH + reach, i0 * SR_PATCH - reach, i1 * SR_PATCH + reach)
        bicubic = warp_to_mercator(native, SOURCE_PX_PER_DEG, i0 * SR_PATCH - reach, j0 * SR_PATCH - reach,
                                   NIGHT_MAX_ZOOM, px0, py0, side, side)
        gibs_half, _ = fetch_gibs_area("night", None, NIGHT_MAX_ZOOM - 1, px0 // 2, py0 // 2, side // 2, side // 2)
        gibs = cv2.resize(gibs_half, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)

        # Faithfulness: shrunk back to the source grid, an honest upscale reproduces the source.
        source = native[reach:-reach, reach:-reach]
        back_network = cv2.resize(upscaled, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
        back_bicubic = cv2.resize(cv2.resize(source, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC), None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)

        versions = [("app today: GIBS zoom 8, enlarged 2x", gibs), ("source, plain bicubic to zoom 9", bicubic),
                    (f"source, {self.model_key} 2x, to zoom 9", network)]
        light = light_pixels(bicubic)
        crops = {
            "overview-1x": ((side - REVIEW_COLUMN_PX) // 2, (side - REVIEW_COLUMN_PX) // 2, REVIEW_COLUMN_PX),
            "detail-2x": (*window_with_light_share(light, REVIEW_COLUMN_PX // 2, 0.15), REVIEW_COLUMN_PX // 2),
            "detail-4x": (*window_with_light_share(light, REVIEW_COLUMN_PX // 4, 0.30), REVIEW_COLUMN_PX // 4),
        }
        for crop_name, (top, left, crop_side) in crops.items():
            enlarge = REVIEW_COLUMN_PX // crop_side
            columns = [(label, cv2.resize(np.ascontiguousarray(pixels[top:top + crop_side, left:left + crop_side]), None,
                                          fx=enlarge, fy=enlarge, interpolation=cv2.INTER_NEAREST))
                       for label, pixels in versions]
            title = f"night / {name} ({lat}, {lon}) / zoom 9 pixels shown {enlarge}x / crop at ({left}, {top})"
            yield from file_in_pieces(f"night_{name}_{self.model_key}_{crop_name}.png", comparison_picture(title, columns))
        yield ("stats", name, {
            "sr_seconds": sr_seconds,
            "sr_patches": sr_patches,
            "patches_in_area": (j1 - j0) * (i1 - i0),
            "psnr_back_to_source_network": psnr(back_network, source),
            "psnr_back_to_source_bicubic": psnr(back_bicubic, source),
            "load_seconds": self.load_seconds,
            "container": os.environ.get("MODAL_TASK_ID", "local"),
            "container_age_s": time.monotonic() - CONTAINER_BORN,
        })


@app.function(image=cpu_image, volumes={str(DATA_DIR): volume}, timeout=900)
def review_night_tiles():
    """Yield pictures stitched from the finished night tiles, next to what the app shows today.

    One picture per entry of NIGHT_SEAM_CHECKS, centred on the corner where four
    bake blocks meet, at the top zoom (a tile that was not written shows black),
    and one of the whole world at zoom 2 as a check on the lower levels.
    """
    volume.reload()

    def stitched(zoom: int, tx0: int, ty0: int, across: int):
        canvas = np.zeros((across * TILE_PX, across * TILE_PX, 3), np.uint8)
        for dx in range(across):
            for dy in range(across):
                path = TILES_DIR / "night" / str(zoom) / str(tx0 + dx) / f"{ty0 + dy}.png"
                if path.exists():
                    canvas[dy * TILE_PX:(dy + 1) * TILE_PX, dx * TILE_PX:(dx + 1) * TILE_PX] = np.asarray(Image.open(path).convert("RGB"))
        return canvas

    for name, block in NIGHT_SEAM_CHECKS.items():
        px0, py0, _ = night_block_origin(block)
        baked = stitched(NIGHT_MAX_ZOOM, px0 // TILE_PX - 1, py0 // TILE_PX - 1, 2)
        today, _ = fetch_gibs_area("night", None, NIGHT_MAX_ZOOM - 1, (px0 - TILE_PX) // 2, (py0 - TILE_PX) // 2, TILE_PX, TILE_PX)
        columns = [("app today: GIBS zoom 8, enlarged 2x", cv2.resize(today, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)),
                   ("baked zoom-9 tiles (four blocks meet at the centre)", baked)]
        yield from file_in_pieces(f"night_tiles_{name}.png", comparison_picture(f"night / finished tiles / {name}", columns))
    world_today, _ = fetch_gibs_area("night", None, 2, 0, 0, 4 * TILE_PX, 4 * TILE_PX)
    columns = [("app today: GIBS zoom 2", world_today[::2, ::2]), ("baked zoom-2 tiles", stitched(2, 0, 0, 4)[::2, ::2])]
    yield from file_in_pieces("night_tiles_world-zoom2.png", comparison_picture("night / finished tiles / whole world, zoom 2 at half size", columns))


# --------------------------------------------------------------------------
# Clouds
# --------------------------------------------------------------------------


def smoothstep(low: float, high: float, value):
    """0 below ``low``, 1 above ``high``, a smooth ramp between."""
    t = np.clip((value - low) / (high - low), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def cloudiness(clear_sky_index):
    """How cloudy NASA's mask says a pixel is, 0..1. Pixels without data count as clear."""
    confidence = (clear_sky_index.astype(np.float32) - 1.0) / 100.0
    return np.where(clear_sky_index > 0, 1.0 - smoothstep(CLOUD_MASK_CLOUDY_BELOW, CLOUD_MASK_CLEAR_ABOVE, confidence), 0.0)


def daylight_weight(true_colour, clear_day):
    """How far to rely on the daytime data at each pixel: 1 well inside it, 0 at and beyond its edge.

    Worked out at a quarter of the size, which is ample for a smooth ramp and
    ignores single dark pixels inside the daytime picture.
    """
    lit = (clear_day > 0) & (true_colour.max(axis=2) >= CLOUD_DAY_MIN_BRIGHTNESS)
    coarse = cv2.resize(lit.astype(np.uint8) * 255, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA) > 127
    inside = cv2.distanceTransform(coarse.astype(np.uint8), cv2.DIST_L2, 3)
    weight = np.clip(inside / (CLOUD_DAY_EDGE_FEATHER_PX / 4.0), 0.0, 1.0)
    return cv2.resize(weight, (lit.shape[1], lit.shape[0]), interpolation=cv2.INTER_LINEAR)


def cloud_alpha(true_colour, clear_day, clear_night, base):
    """Cloud opacity (0..255) of every pixel.

    By day: NASA's cloud mask says where the clouds are, true-colour whiteness
    how thick they look. Without daylight: the after-midnight mask at a fixed
    opacity. So the layer covers the whole globe on any day of the year, at the
    price that its dark part is flat and was observed about 12 hours apart.
    Nothing is drawn where the cloud-free ``base`` picture is permanently white.
    """
    by_day_weight = daylight_weight(true_colour, clear_day)
    night_cloud = cv2.GaussianBlur(cloudiness(clear_night), (0, 0), CLOUD_NIGHT_SOFTEN_SIGMA_PX)
    alpha = np.empty(true_colour.shape[:2], np.uint8)
    strip = 1024
    for top in range(0, alpha.shape[0], strip):
        rows = slice(top, top + strip)
        whiteness = true_colour[rows].min(axis=2).astype(np.float32) / 255.0
        thickness = np.clip((whiteness - CLOUD_WHITENESS_CLEAR) / (CLOUD_WHITENESS_OPAQUE - CLOUD_WHITENESS_CLEAR), 0.0, 1.0)
        by_day = cloudiness(clear_day[rows]) * thickness
        by_night = night_cloud[rows] * CLOUD_NIGHT_OPACITY
        weight = by_day_weight[rows]
        base_whiteness = base[rows].min(axis=2).astype(np.float32) / 255.0
        not_permanent_white = 1.0 - smoothstep(CLOUD_BASE_WHITE_FROM, CLOUD_BASE_WHITE_FULL, base_whiteness)
        alpha[rows] = np.round(255.0 * not_permanent_white * (weight * by_day + (1.0 - weight) * by_night)).astype(np.uint8)
    return cv2.GaussianBlur(alpha, (0, 0), CLOUD_SOFTEN_SIGMA_PX)


def cloud_source_files(date: str) -> dict[str, Path]:
    """Where the whole-world source pictures and the day's opacity are cached."""
    files = {key: CLOUDS_WORK_DIR / date / f"{key}_z{CLOUDS_MAX_ZOOM}.npy" for key in (*CLOUD_DAILY_SOURCES, "alpha")}
    files.update({key: CLOUDS_WORK_DIR / f"{key}_z{CLOUDS_MAX_ZOOM}.npy" for key in CLOUD_FIXED_SOURCES})
    return files


@app.function(image=cpu_image, volumes={str(DATA_DIR): volume}, cpu=8, memory=24576, timeout=3600)
def build_clouds(date: str) -> dict:
    """Build the whole cloud layer for one day.

    The source layers are fetched once at the top zoom (4096 tiles each, at
    most 8 requests at a time) and cached, so the thresholds can be tuned
    without asking NASA again.
    """
    files = cloud_source_files(date)
    world = TILE_PX << CLOUDS_MAX_ZOOM
    missing = {}
    sources = {}
    for key in (*CLOUD_DAILY_SOURCES, *CLOUD_FIXED_SOURCES):
        if files[key].exists():
            sources[key] = np.load(files[key])
        else:
            sources[key], missing[key] = fetch_gibs_area(key, date, CLOUDS_MAX_ZOOM, 0, 0, world, world)
            files[key].parent.mkdir(parents=True, exist_ok=True)
            np.save(files[key], sources[key])
    alpha = cloud_alpha(*(sources[key] for key in (*CLOUD_DAILY_SOURCES, *CLOUD_FIXED_SOURCES)))
    np.save(files["alpha"], alpha)

    empty_layer_dir("clouds")
    layer_dir = TILES_DIR / "clouds"
    with ThreadPoolExecutor(TILE_WRITE_THREADS) as pool:
        for zoom in range(CLOUDS_MAX_ZOOM, -1, -1):
            across = 1 << zoom
            jobs = []
            for ty in range(across):
                for tx in range(across):
                    tile_alpha = alpha[ty * TILE_PX:(ty + 1) * TILE_PX, tx * TILE_PX:(tx + 1) * TILE_PX]
                    if zoom == 0 or tile_alpha.max() >= CLOUD_MIN_ALPHA:
                        jobs.append((tx, ty, tile_alpha))
            list(pool.map(lambda job: write_png(layer_dir / str(zoom) / str(job[0]) / f"{job[1]}.png",
                                                np.dstack([np.full((TILE_PX, TILE_PX, 3), 255, np.uint8), job[2]])), jobs))
            if zoom:
                alpha = cv2.resize(alpha, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
    CLOUDS_BUILT_FILE.write_text(json.dumps({"maxLevel": CLOUDS_MAX_ZOOM, "date": date}))
    volume.commit()
    return {"date": date, "tiles_missing_at_source": missing, **measure_layer("clouds")}


def over_base(base, alpha):
    """A base picture with the white cloud layer laid over it."""
    weight = alpha.astype(np.float32)[..., None] / 255.0
    return np.round(base * (1.0 - weight) + 255.0 * weight).astype(np.uint8)


@app.function(image=cpu_image, volumes={str(DATA_DIR): volume}, cpu=4, memory=16384, timeout=1800)
def review_clouds(date: str):
    """Yield review pictures of the cloud layer: the whole world, then each review region.

    Each shows the day's true colour, the cloud-free Blue Marble base with the
    cloud layer on top, and the cloud layer alone on a dark backdrop. The last
    one is what reveals false clouds over ice, where base and cloud are both white.
    """
    volume.reload()
    files = cloud_source_files(date)
    true_colour = np.load(files["true-colour"], mmap_mode="r")
    blue_marble = np.load(files["blue-marble"], mmap_mode="r")
    alpha = np.load(files["alpha"], mmap_mode="r")
    world = TILE_PX << CLOUDS_MAX_ZOOM

    def picture(title: str, left: int, top: int, side: int) -> bytes:
        def shrink(pixels):
            return cv2.resize(np.ascontiguousarray(pixels), (REVIEW_COLUMN_PX, REVIEW_COLUMN_PX), interpolation=cv2.INTER_AREA)

        area = (slice(top, top + side), slice(left, left + side))
        base = np.asarray(blue_marble[area])
        return comparison_picture(title, [
            (f"VIIRS true colour, {date} (black = no daylight)", shrink(true_colour[area])),
            ("Blue Marble base + baked cloud layer", shrink(over_base(base, alpha[area]))),
            ("baked cloud layer alone", shrink(over_base(np.full_like(base, CLOUD_REVIEW_BACKDROP), alpha[area]))),
        ])

    yield from file_in_pieces(f"clouds_{date}_world.png", picture(f"clouds / whole world / {date}", 0, 0, world))
    for name, (lat, lon) in CLOUD_REVIEW_REGIONS.items():
        centre_x, centre_y = lonlat_to_pixel(lon, lat, CLOUDS_MAX_ZOOM)
        left = int(min(max(centre_x - CLOUD_REVIEW_PX / 2, 0), world - CLOUD_REVIEW_PX))
        top = int(min(max(centre_y - CLOUD_REVIEW_PX / 2, 0), world - CLOUD_REVIEW_PX))
        title = f"clouds / {name} ({lat}, {lon}) / {date} / zoom {CLOUDS_MAX_ZOOM} shown at half size"
        yield from file_in_pieces(f"clouds_{date}_{name}.png", picture(title, left, top, CLOUD_REVIEW_PX))


# --------------------------------------------------------------------------
# Status and publishing
# --------------------------------------------------------------------------


@app.function(image=cpu_image, volumes={str(DATA_DIR): volume}, timeout=900)
def layer_status() -> dict:
    """Tile counts and sizes of both layers as they are on the volume now."""
    return {layer: measure_layer(layer) for layer in ("night", "clouds")}


@app.function(image=cpu_image, volumes={str(DATA_DIR): volume}, timeout=300)
def write_manifest(layers: list[str]) -> dict:
    """Write the manifest that makes the app use the named layers, and only those."""
    manifest = {}
    for layer in layers:
        if layer not in ("night", "clouds"):
            raise ValueError(f"unknown layer: {layer}")
        if not (TILES_DIR / layer / "0" / "0" / "0.png").exists():
            raise FileNotFoundError(f"layer {layer} has no tiles on the volume")
        manifest[layer] = {"maxLevel": NIGHT_MAX_ZOOM} if layer == "night" else json.loads(CLOUDS_BUILT_FILE.read_text())
    MANIFEST_FILE.write_text(json.dumps(manifest))
    volume.commit()
    return manifest


# --------------------------------------------------------------------------
# Spend log (runs on the local machine)
# --------------------------------------------------------------------------


def gpu_spend_so_far() -> float:
    """The running total in SPEND.md: the last cell of its last table row."""
    rows = [line for line in SPEND_FILE.read_text().splitlines() if line.startswith("| 20")]
    return float(rows[-1].split("|")[-2]) if rows else 0.0


def record_gpu_spend(run: str, gpu: str, container_ages: dict[str, float]) -> float:
    """Append one run to SPEND.md and return the new running total.

    Billed time is taken as each container's age at its last result plus
    GPU_UNMEASURED_SECONDS, an allowance meant to err on the high side.
    """
    seconds = sum(container_ages.values()) + GPU_UNMEASURED_SECONDS * len(container_ages)
    cost = seconds * GPU_USD_PER_SECOND[gpu]
    total = gpu_spend_so_far() + cost
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    with open(SPEND_FILE, "a") as log:
        log.write(f"| {stamp} | {run} | {gpu} | {len(container_ages)} | {seconds:.0f} | {cost:.2f} | {total:.2f} |\n")
    return total


def save_review_files(messages) -> list:
    """Write the ("file", name, piece) messages of a remote generator to bake/review/; return the other messages."""
    REVIEW_DIR.mkdir(exist_ok=True)
    others, started = [], set()
    for message in messages:
        if message[0] != "file":
            others.append(message)
            continue
        _, name, piece = message
        with open(REVIEW_DIR / name, "ab" if name in started else "wb") as out:
            out.write(piece)
        if name not in started:
            started.add(name)
            print("review picture:", REVIEW_DIR / name)
    return others


# --------------------------------------------------------------------------
# Entrypoints
# --------------------------------------------------------------------------


@app.local_entrypoint()
def night_prepare() -> None:
    """Download the night source and save the light-mask picture for a sanity check."""
    result = prepare_night_source.remote()
    REVIEW_DIR.mkdir(exist_ok=True)
    (REVIEW_DIR / "night_light_mask.png").write_bytes(result.pop("mask_png"))
    print(json.dumps(result, indent=2))


@app.local_entrypoint()
def night_sample(model: str = DEFAULT_SR_MODEL) -> None:
    """Upscale the sample regions on one GPU and print what a full run would cost."""
    baker = NightBaker.with_options(max_containers=1)(model_key=model)
    stats, ages = {}, {}
    for name in SAMPLE_REGIONS:
        for _, region, region_stats in save_review_files(baker.sample_region.remote_gen(name)):
            stats[region] = region_stats
            ages[region_stats["container"]] = max(ages.get(region_stats["container"], 0.0), region_stats["container_age_s"])
    total = record_gpu_spend(f"night_sample {model}", NIGHT_GPU, ages)

    block_without_network = bake_night_block_cpu.remote(TIMING_BLOCK, scratch=True)
    plan = plan_night_bake.remote()
    sr_seconds = sum(s["sr_seconds"] for s in stats.values())
    sr_patches = sum(s["sr_patches"] for s in stats.values())
    megapixels = sr_patches * SR_PATCH * SR_PATCH / 1e6
    full_seconds = (plan["sr_patches"] * sr_seconds / sr_patches
                    + len(plan["gpu_blocks"]) * block_without_network["seconds"]
                    + NIGHT_GPU_CONTAINERS * (max(s["load_seconds"] for s in stats.values()) + GPU_UNMEASURED_SECONDS))
    print(json.dumps({
        "model": model,
        "regions": stats,
        "sample_megapixels": megapixels,
        "seconds_per_megapixel": sr_seconds / megapixels,
        "seconds_per_patch": sr_seconds / sr_patches,
        "block_without_network": {k: block_without_network[k] for k in ("seconds", "tiles", "bytes")},
        "full_run": {
            "gpu_blocks": len(plan["gpu_blocks"]),
            "cpu_blocks": len(plan["cpu_blocks"]),
            "sr_patches": plan["sr_patches"],
            "sr_megapixels": plan["sr_patches"] * SR_PATCH * SR_PATCH / 1e6,
            "estimated_gpu_seconds": full_seconds,
            "estimated_gpu_usd": full_seconds * GPU_USD_PER_SECOND[NIGHT_GPU],
        },
        "gpu_spend_total_usd": total,
    }, indent=2))


@app.local_entrypoint()
def night_full(estimated_gpu_usd: float, max_gpu_usd: float, model: str = DEFAULT_SR_MODEL) -> None:
    """Bake the whole night layer.

    Pass the estimate printed by night_sample and the most this run may cost.
    Refuses to start when twice the estimate is above that ceiling, so a full
    run is never started without someone having looked at the sample numbers.
    """
    if 2 * estimated_gpu_usd > max_gpu_usd:
        raise SystemExit(f"not started: twice the estimate ({estimated_gpu_usd:.2f} USD) is above the ceiling of {max_gpu_usd:.2f} USD")
    plan = plan_night_bake.remote()
    reset_night_layer.remote()
    ages, failures, sr_seconds, sr_patches = {}, [], 0.0, 0
    # Results are collected into lists first: a map left half-read prints warnings when the app closes.
    gpu_results = list(NightBaker(model_key=model).bake_block.map(plan["gpu_blocks"], return_exceptions=True))
    for block, result in zip(plan["gpu_blocks"], gpu_results):
        if isinstance(result, Exception):
            failures.append((block, repr(result)))
            continue
        ages[result["container"]] = max(ages.get(result["container"], 0.0), result["container_age_s"])
        sr_seconds += result["sr_seconds"]
        sr_patches += result["sr_patches"]
    total = record_gpu_spend(f"night_full {model}", NIGHT_GPU, ages)
    cpu_results = list(bake_night_block_cpu.map(plan["cpu_blocks"], return_exceptions=True))
    for block, result in zip(plan["cpu_blocks"], cpu_results):
        if isinstance(result, Exception):
            failures.append((block, repr(result)))
    summary = {"model": model, "gpu_containers": len(ages), "sr_seconds": sr_seconds, "sr_patches": sr_patches,
               "failed_blocks": failures, "gpu_spend_total_usd": total}
    if not failures:
        summary["layer"] = finish_night_layer.remote()
    print(json.dumps(summary, indent=2))


@app.local_entrypoint()
def night_review() -> None:
    """Save pictures stitched from the finished night tiles."""
    save_review_files(review_night_tiles.remote_gen())


@app.local_entrypoint()
def clouds(date: str = "") -> None:
    """Build the cloud layer for a day (default: yesterday, UTC) and save its review pictures."""
    date = date or (datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=1)).isoformat()
    print(json.dumps(build_clouds.remote(date), indent=2))
    save_review_files(review_clouds.remote_gen(date))


@app.local_entrypoint()
def status() -> None:
    """Print tile counts and sizes of both layers."""
    print(json.dumps(layer_status.remote(), indent=2))


@app.local_entrypoint()
def publish(layers: str) -> None:
    """Make the app use the named layers, for example ``--layers night,clouds``."""
    print(json.dumps(write_manifest.remote([name.strip() for name in layers.split(",") if name.strip()])))
