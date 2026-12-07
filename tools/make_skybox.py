# /// script
# requires-python = ">=3.12"
# dependencies = ["certifi", "numpy==2.5.5", "OpenEXR==3.5.5", "pillow==13.0.0"]
# ///
"""Build the Orbit Globe sky box from NASA's Deep Star Maps 2020.

Build the six cube faces (downloads the 125 MB source once into a temp folder):

    uv run --python 3.12 tools/make_skybox.py

Prove that the faces are oriented the way Cesium expects:

    uv run --python 3.12 tools/make_skybox.py --verify

Source: NASA/Goddard Space Flight Center Scientific Visualization Studio,
"Deep Star Maps 2020", https://svs.gsfc.nasa.gov/4851 (public domain).
The file used is the plate carree map in celestial (ICRF/J2000) coordinates,
"centered at 0h right ascension, and r.a. increases to the left".

How the orientation is fixed
----------------------------
Cesium draws its SkyBox in True Equator Mean Equinox (TEME) axes: +X towards
the equinox (right ascension 0h), +Y towards right ascension 6h, +Z towards the
north celestial pole. Each face is an ordinary WebGL cube-map face that Cesium
uploads with the image flipped vertically, so the top row of a JPEG is the row
with texture coordinate t = 1. `FACE_AXES` below encodes exactly that, and
`--verify` checks it against the star faces that ship with Cesium.

Why the map is precessed
------------------------
TEME follows the equator and equinox of the current date, while the source map
is fixed at J2000. Painted unchanged into TEME axes, every star would sit about
0.37 degrees from its true place in 2026 (27 years of precession), and so about
0.37 degrees from the planets, which the app places in the true frame. The map
is therefore rotated to the mean equator and equinox of `--epoch` (default
2030.0). The remaining error grows by 0.014 degrees per year away from that
epoch. Use `--epoch 2000` for an unrotated J2000 map.
"""

from __future__ import annotations

import argparse
import hashlib
import ssl
import sys
import tempfile
import urllib.request
from pathlib import Path

import certifi
import numpy as np
import OpenEXR
from PIL import Image

SOURCE_URL = "https://svs.gsfc.nasa.gov/vis/a000000/a004800/a004851/starmap_2020_8k.exr"
SOURCE_SHA256 = "dc6c4f413e85707a29a25a9451148154554ecca2c996f84fa8f47b65ef9ff7c4"
# NASA's server refuses the default urllib client name.
DOWNLOAD_USER_AGENT = "Mozilla/5.0 (skybox-builder)"
# Longest wait for the server to send anything before the download is abandoned.
DOWNLOAD_TIMEOUT_S = 60

REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = REPO_ROOT / "frontend" / "public" / "skybox"
CESIUM_DEFAULT_FACES = (
    REPO_ROOT / "frontend" / "node_modules" / "cesium" / "Build" / "Cesium" / "Assets" / "Textures" / "SkyBox"
)

FACE_SIZE = 2048
# Each output pixel is the mean of SUPERSAMPLE x SUPERSAMPLE samples of the
# source, so that a star keeps its total light instead of flickering in and
# out depending on where the sample point happens to fall.
SUPERSAMPLE = 2
JPEG_QUALITY = 90
DEFAULT_EPOCH = 2030.0
# Output rows rendered at a time.
RENDER_BAND_ROWS = 128

# Tone mapping from the linear source to sRGB. The source is very dark (median
# 0.0016, Milky Way around 0.01 to 0.05, stars clipped at 1.0), so it needs a
# large gain. The pedestal subtracted first and the contrast curve applied last
# keep the space between the stars black, which is what lets small coloured
# satellite points stay readable, and they also remove the faint speckle that
# would otherwise take most of the JPEG bytes.
EXPOSURE = 6.0
BLACK_POINT = 0.0012
# Exponent applied to the sRGB value: above 1 it darkens the faint haze far
# more than the stars and the bright parts of the Milky Way.
SHADOW_CONTRAST = 1.35

# For every face: the direction of a pixel as a function of (a, b), where a
# runs from -1 at the left edge to +1 at the right edge of the JPEG and b from
# -1 at the bottom edge to +1 at the top edge. These are the WebGL cube-map
# face definitions with t = (b + 1) / 2, i.e. with Cesium's vertical flip.
FACE_AXES = {
    "px": lambda a, b, one: (one, -b, -a),
    "mx": lambda a, b, one: (-one, -b, a),
    "py": lambda a, b, one: (a, one, b),
    "my": lambda a, b, one: (a, -one, -b),
    "pz": lambda a, b, one: (a, -b, one),
    "mz": lambda a, b, one: (-a, -b, -one),
}
FACE_NAMES = tuple(FACE_AXES)

# Bright stars used to check the layout of the source map before it is used:
# name, right ascension and declination in degrees (J2000).
REFERENCE_STARS = (
    ("Sirius", 101.287, -16.716),
    ("Canopus", 95.988, -52.696),
    ("Vega", 279.235, 38.784),
    ("Rigel", 78.634, -8.202),
    ("Betelgeuse", 88.793, 7.407),
)
# A reference star must be the brightest thing within this many degrees.
REFERENCE_STAR_WINDOW_DEG = 1.5
REFERENCE_STAR_TOLERANCE_DEG = 0.15
# Side of the box, in source pixels, over which light is summed to find a star.
REFERENCE_STAR_BOX_PX = 9

# Side of the small pictures compared by --verify. At 64 px a pixel spans 1.4
# degrees at the face centre, coarse enough to ignore the different star
# shapes of the two maps and the precession applied to this one.
VERIFY_SIZE = 64
# Share of the brightest cells kept by --verify: the bright stars.
VERIFY_BRIGHT_FRACTION = 0.08


def precession_matrix(epoch_year: float) -> np.ndarray:
    """Rotation taking J2000 equatorial vectors to the mean equator and equinox of `epoch_year`.

    IAU 1976 precession (the equatorial angles zeta, z and theta of Lieske et
    al.), the same formula as precessionFromJ2000 in frontend/src/celestial.ts,
    which is tested against astropy.
    """
    t = (epoch_year - 2000.0) / 100.0
    arcsec = np.pi / (180.0 * 3600.0)
    zeta = (2306.2181 * t + 0.30188 * t**2 + 0.017998 * t**3) * arcsec
    z = (2306.2181 * t + 1.09468 * t**2 + 0.018203 * t**3) * arcsec
    theta = (2004.3109 * t - 0.42665 * t**2 - 0.041833 * t**3) * arcsec
    cz, sz = np.cos(zeta), np.sin(zeta)
    ca, sa = np.cos(z), np.sin(z)
    ct, st = np.cos(theta), np.sin(theta)
    return np.array(
        [
            [ca * ct * cz - sa * sz, -ca * ct * sz - sa * cz, -ca * st],
            [sa * ct * cz + ca * sz, -sa * ct * sz + ca * cz, -sa * st],
            [st * cz, -st * sz, ct],
        ]
    )


def fetch_source(path: Path | None) -> Path:
    """Return the path of the source EXR, downloading it when it is not given."""
    if path is None:
        path = Path(tempfile.gettempdir()) / "orbit-globe-skybox" / Path(SOURCE_URL).name
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            print(f"downloading {SOURCE_URL}")
            request = urllib.request.Request(SOURCE_URL, headers={"User-Agent": DOWNLOAD_USER_AGENT})
            # Python builds managed by uv do not find the system certificates.
            trusted = ssl.create_default_context(cafile=certifi.where())
            # Written under another name first, so that an interrupted download
            # is not mistaken for the finished file on the next run.
            partial = path.with_suffix(".part")
            with (
                urllib.request.urlopen(request, context=trusted, timeout=DOWNLOAD_TIMEOUT_S) as response,
                open(partial, "wb") as out,
            ):
                while chunk := response.read(1 << 20):
                    out.write(chunk)
            partial.rename(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != SOURCE_SHA256:
        sys.exit(f"{path}: SHA-256 {digest} is not the expected {SOURCE_SHA256}")
    return path


def read_star_map(path: Path) -> np.ndarray:
    """Read the EXR as linear RGB, float32, shape (height, width, 3)."""
    channels = OpenEXR.File(str(path)).parts[0].channels
    return np.asarray(channels["RGB"].pixels, dtype=np.float32)


def map_pixel(star_map: np.ndarray, ra_deg: np.ndarray, dec_deg: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Continuous (column, row) of J2000 coordinates in the source map.

    The map is centred on right ascension 0 with right ascension increasing to
    the left, and has declination +90 degrees at the top.
    """
    height, width = star_map.shape[:2]
    column = (0.5 - ra_deg / 360.0) % 1.0 * width - 0.5
    row = (0.5 - dec_deg / 180.0) * height - 0.5
    return column, row


def check_source_layout(star_map: np.ndarray) -> None:
    """Stop unless well-known bright stars are where the stated layout puts them.

    This catches a mirrored or shifted source before anything is built from it.
    """
    width = star_map.shape[1]
    luminance = star_map.sum(axis=2)
    window = round(REFERENCE_STAR_WINDOW_DEG * width / 360.0)
    for name, ra, dec in REFERENCE_STARS:
        column, row = (int(round(float(v))) for v in map_pixel(star_map, np.float64(ra), np.float64(dec)))
        patch = luminance[row - window : row + window + 1, column - window : column + window + 1]
        # Stars are clipped at 1.0 and drawn as discs that widen with
        # brightness, so the brightest star is where the light summed over a
        # small box is greatest, not simply where the brightest pixel is.
        box = np.lib.stride_tricks.sliding_window_view(patch, (REFERENCE_STAR_BOX_PX, REFERENCE_STAR_BOX_PX))
        found_row, found_column = np.unravel_index(np.argmax(box.sum(axis=(2, 3))), box.shape[:2])
        centre = window - REFERENCE_STAR_BOX_PX // 2
        offset_deg = (
            np.hypot(found_row - centre, (found_column - centre) * np.cos(np.radians(dec))) * 360.0 / width
        )
        print(f"  {name:<10} expected at column {column}, row {row}: found {offset_deg:.3f} deg away")
        if offset_deg > REFERENCE_STAR_TOLERANCE_DEG:
            sys.exit(f"{name} is not where the map layout says; refusing to build a sky from it")


def sample_bilinear(star_map: np.ndarray, column: np.ndarray, row: np.ndarray) -> np.ndarray:
    """Bilinear lookup that wraps around in right ascension and clamps at the poles."""
    height, width = star_map.shape[:2]
    c0 = np.floor(column).astype(np.int64)
    r0 = np.floor(row).astype(np.int64)
    fc = (column - c0).astype(np.float32)[..., None]
    fr = (row - r0).astype(np.float32)[..., None]
    c1 = (c0 + 1) % width
    c0 %= width
    r1 = np.clip(r0 + 1, 0, height - 1)
    r0 = np.clip(r0, 0, height - 1)
    top = star_map[r0, c0] * (1 - fc) + star_map[r0, c1] * fc
    bottom = star_map[r1, c0] * (1 - fc) + star_map[r1, c1] * fc
    return top * (1 - fr) + bottom * fr


def render_face(star_map: np.ndarray, face: str, to_j2000: np.ndarray) -> np.ndarray:
    """Linear RGB picture of one cube face, FACE_SIZE square, top row first."""
    fine = FACE_SIZE * SUPERSAMPLE
    centres = (np.arange(fine) + 0.5) / fine * 2.0 - 1.0
    face_rgb = np.empty((FACE_SIZE, FACE_SIZE, 3), dtype=np.float32)
    # In bands of output rows, to keep the working memory small.
    for start in range(0, FACE_SIZE, RENDER_BAND_ROWS):
        band_rows = min(RENDER_BAND_ROWS, FACE_SIZE - start)
        fine_rows = slice(start * SUPERSAMPLE, (start + band_rows) * SUPERSAMPLE)
        a, b = np.meshgrid(centres, -centres[fine_rows])
        direction = np.stack(FACE_AXES[face](a, b, np.ones_like(a)), axis=-1) @ to_j2000.T
        ra = np.degrees(np.arctan2(direction[..., 1], direction[..., 0]))
        dec = np.degrees(np.arctan2(direction[..., 2], np.hypot(direction[..., 0], direction[..., 1])))
        band = sample_bilinear(star_map, *map_pixel(star_map, ra, dec))
        band = band.reshape(band_rows, SUPERSAMPLE, FACE_SIZE, SUPERSAMPLE, 3).mean(axis=(1, 3))
        face_rgb[start : start + band_rows] = band
    return face_rgb


def tone_map(linear: np.ndarray) -> np.ndarray:
    """Linear light to 8-bit sRGB: black pedestal, gain, soft shoulder, sRGB curve, contrast."""
    lifted = np.clip(linear - BLACK_POINT, 0.0, None) * EXPOSURE
    # 1 - exp(-x) is the identity near zero and approaches 1 smoothly, so
    # bright stars keep some colour instead of clipping to white.
    compressed = 1.0 - np.exp(-lifted)
    srgb = np.where(compressed <= 0.0031308, compressed * 12.92, 1.055 * compressed ** (1 / 2.4) - 0.055)
    return np.round(srgb**SHADOW_CONTRAST * 255.0).astype(np.uint8)


def build(source: Path | None, epoch: float) -> None:
    star_map = read_star_map(fetch_source(source))
    print(f"source {star_map.shape[1]}x{star_map.shape[0]}; checking its layout against bright stars")
    check_source_layout(star_map)
    # Face directions are in mean-of-epoch axes; the map is indexed by J2000.
    to_j2000 = precession_matrix(epoch).T
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    total = 0
    for face in FACE_NAMES:
        path = OUTPUT_DIR / f"{face}.jpg"
        picture = Image.fromarray(tone_map(render_face(star_map, face, to_j2000)), "RGB")
        # subsampling=0 keeps full colour resolution: stars are a few pixels wide.
        picture.save(path, quality=JPEG_QUALITY, subsampling=0, optimize=True)
        total += path.stat().st_size
        print(f"  {path.relative_to(REPO_ROOT)}  {path.stat().st_size:>9,} bytes")
    print(f"six {FACE_SIZE}x{FACE_SIZE} faces at epoch {epoch}, {total:,} bytes in total")


def bright_star_cells(path: Path) -> np.ndarray:
    """A VERIFY_SIZE-square picture that is 1 where a face has its brightest stars and 0 elsewhere.

    Each cell takes the brightest pixel of the block it covers, which keeps
    point-like stars and drops the smooth Milky Way glow; the cells are then
    thresholded so that the two maps, which draw stars very differently, are
    compared only on where their bright stars are.
    """
    grey = Image.open(path).convert("L")
    if grey.width % VERIFY_SIZE or grey.height != grey.width:
        sys.exit(f"{path}: {grey.width}x{grey.height} is not a square with a side that is a multiple of {VERIFY_SIZE}")
    block = grey.width // VERIFY_SIZE
    cells = np.asarray(grey, dtype=np.float32).reshape(VERIFY_SIZE, block, VERIFY_SIZE, block).max(axis=(1, 3))
    return (cells >= np.quantile(cells, 1.0 - VERIFY_BRIGHT_FRACTION)).astype(np.float32)


def correlation(first: np.ndarray, second: np.ndarray) -> float:
    """Pearson correlation of two pictures of the same size."""
    first = first - first.mean()
    second = second - second.mean()
    return float((first * second).sum() / np.sqrt((first**2).sum() * (second**2).sum()))


def orientations(picture: np.ndarray) -> dict[str, np.ndarray]:
    """The 8 ways to rotate and mirror a square picture; "as is" is the unchanged one."""
    out = {}
    for mirrored in (False, True):
        base = picture[:, ::-1] if mirrored else picture
        for quarter_turns in range(4):
            name = ("mirrored" if mirrored else "") + (f" rot{90 * quarter_turns}" if quarter_turns else "")
            out[name.strip() or "as is"] = np.rot90(base, quarter_turns)
    return out


def verify() -> bool:
    """Compare every built face with every Cesium default face in all 8 orientations.

    Passes when, for each built face, the best match by a clear margin is the
    Cesium face of the same name, not rotated and not mirrored.
    """
    cesium = {face: bright_star_cells(CESIUM_DEFAULT_FACES / f"tycho2t3_80_{face}.jpg") for face in FACE_NAMES}
    all_pass = True
    print("face  same face, as is   best of the other 47 candidates       result")
    for face in FACE_NAMES:
        scores = {
            (other, name): correlation(turned, cesium[other])
            for name, turned in orientations(bright_star_cells(OUTPUT_DIR / f"{face}.jpg")).items()
            for other in FACE_NAMES
        }
        expected = scores.pop((face, "as is"))
        (rival_face, rival_name), rival = max(scores.items(), key=lambda item: item[1])
        passed = expected > 2 * max(rival, 0.0) and expected > 0.2
        all_pass &= passed
        print(f"{face}    {expected:+.3f}             {rival:+.3f} ({rival_face}, {rival_name})".ljust(64)
              + ("PASS" if passed else "FAIL"))
    print("orientation " + ("matches Cesium's default sky box on all six faces" if all_pass else "DOES NOT MATCH"))
    return all_pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--source", type=Path, help="path of starmap_2020_8k.exr, to skip the download")
    parser.add_argument("--epoch", type=float, default=DEFAULT_EPOCH,
                        help=f"year whose equator and equinox the faces use (default {DEFAULT_EPOCH})")
    parser.add_argument("--verify", action="store_true",
                        help="check the built faces against Cesium's default faces instead of building")
    args = parser.parse_args()
    if args.verify:
        sys.exit(0 if verify() else 1)
    build(args.source, args.epoch)


if __name__ == "__main__":
    main()
