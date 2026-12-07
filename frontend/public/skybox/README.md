# Sky box: star map

Six cube-map faces of the whole sky, used by `src/celestial.ts` in place of
Cesium's default stars.

| File | Cesium face | Centre of the face |
|---|---|---|
| `px.jpg` | `positiveX` | right ascension 0h, declination 0 |
| `mx.jpg` | `negativeX` | right ascension 12h, declination 0 |
| `py.jpg` | `positiveY` | right ascension 6h, declination 0 |
| `my.jpg` | `negativeY` | right ascension 18h, declination 0 |
| `pz.jpg` | `positiveZ` | north celestial pole |
| `mz.jpg` | `negativeZ` | south celestial pole |

Each face is 2048 x 2048 px, JPEG quality 90 with full colour resolution;
8,110,881 bytes in total.

## Source

NASA Scientific Visualization Studio, **Deep Star Maps 2020**,
<https://svs.gsfc.nasa.gov/4851>, released 2020-09-09.

File used: `starmap_2020_8k.exr` (8192 x 4096, 130,530,278 bytes, SHA-256
`dc6c4f413e85707a29a25a9451148154554ecca2c996f84fa8f47b65ef9ff7c4`),
<https://svs.gsfc.nasa.gov/vis/a000000/a004800/a004851/starmap_2020_8k.exr>.
This is the map in celestial (ICRF/J2000) coordinates, not the galactic one.
NASA describes it as "centered at 0h right ascension, and r.a. increases to
the left", built from "1.7 billion stars from the Hipparcos-2, Tycho-2, and
Gaia Data Release 2 star catalogs".

## Credit and licence

Credit requested on the source page:

> NASA/Goddard Space Flight Center Scientific Visualization Studio.
> Gaia DR2: ESA/Gaia/DPAC.

The source page carries no licence text of its own. NASA's Images and Media
Usage Guidelines (<https://www.nasa.gov/nasa-brand-center/images-and-media/>,
read 2026-12-06) state that "NASA content [...] generally are not subject to
copyright in the United States" and may be used for "computer graphical
simulations and Internet Web pages", provided NASA is acknowledged as the
source and no endorsement by NASA is implied.

## How the faces were made

`tools/make_skybox.py` at the root of the repository downloads the source,
checks its checksum, and writes these six files. From the repository root:

```
uv run --python 3.12 tools/make_skybox.py            # build
uv run --python 3.12 tools/make_skybox.py --verify   # orientation check
```

The same command reproduces these files byte for byte (checked on
2026-12-06 with the library versions pinned at the top of the script).

What the script does to the picture:

- **Projection.** Every face pixel is turned into a direction in Cesium's sky
  box axes (+X to right ascension 0h, +Y to 6h, +Z to the north celestial
  pole) and looked up in the source map; 2 x 2 samples are averaged per pixel.
- **Precession to 2030.0.** Cesium draws the sky box in the equator and
  equinox of the current date, while the source is fixed at J2000. Unchanged,
  every star would be 0.37 degrees from its true place in 2026. The map is
  therefore rotated to the mean equator and equinox of 2030.0; the remaining
  error is 0.014 degrees per year away from 2030. Pass `--epoch 2000` for an
  unrotated J2000 map.
- **Tone mapping.** The source is linear and very dark. It is multiplied by 6
  after subtracting a black level of 0.0012, compressed with `1 - exp(-x)`,
  encoded as sRGB and given a contrast exponent of 1.35, which keeps the space
  between the stars black so that the app's small coloured points stay
  readable.

## Orientation checks

1. Before building, the script confirms that Sirius, Canopus, Vega, Rigel and
   Betelgeuse are at the pixels the stated layout of the source predicts (all
   five found at 0.000 degrees offset).
2. `--verify` reduces each face and each of Cesium's own default faces
   (`tycho2t3_80_*.jpg`) to a 64 x 64 map of bright stars and correlates every
   face with all six Cesium faces in all 8 rotations and mirrorings. Result
   for these files (correlation with the same face, unrotated and unmirrored,
   against the best of the other 47 candidates):

   | Face | Same face, as is | Best other candidate |
   |---|---|---|
   | px | +0.265 | +0.037 |
   | mx | +0.274 | +0.038 |
   | py | +0.277 | +0.032 |
   | my | +0.362 | +0.034 |
   | pz | +0.382 | +0.033 |
   | mz | +0.396 | +0.064 |

3. In the running app (checked by AI on 2026-12-06 with a test page): 15
   bright stars in Orion, Crux, Ursa Major and Lyra, projected to the screen
   from their catalogue coordinates, each landed within 2 px of the
   corresponding star drawn from these faces.
