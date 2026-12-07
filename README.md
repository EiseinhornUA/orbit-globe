# Orbit Globe

**Every tracked object in Earth orbit on a 3D globe, in your browser, and honest about what is known and what is not.**

Orbit Globe draws about 52,000 points around a CesiumJS Earth: every satellite, rocket body and piece of debris in the public catalogue, plus the objects that the public catalogue leaves out. Each object is labelled by how much is actually known about it, so you can tell a measured position from an educated stand-in.

![The globe with the full catalogue and the filter panel](docs/globe.jpg)

![The ISS selected, with its orbit line and details card](docs/iss.jpg)

## What is on the globe

Figures from one run on 7 December 2026; they change with every catalogue refresh.

| Layer | Points | What is known |
|---|---|---|
| Real positions | 33,434 | Published orbital elements, propagated with SGP4. Sources: CelesTrak (most), Space-Track, and hobbyist-observed orbits for classified satellites (Mike McCants' lists). |
| Real orbit, position unknown | 2,433 | Orbit size and tilt from Jonathan McDowell's GCAT; the place on the orbit is random. Own colour and switch. |
| Simulated (unpublished) | 16,403 | Stand-ins for Space-Track's ~17,000 "analyst objects", whose orbits are tracked but not published. Each copies the orbit shape of a published analyst object. The count means something; no single position does. Own switch, never in search or real counts. |

Space-Track's own figure for everything it tracks is about 52,700, so the three layers together come close to the full population.

There is also a **"launched but not reported" count**, built from SATCAT: objects listed with their orbit withheld (exact count) plus lettered launch pieces that never got a public catalogue row (a simulated range). It reports numbers only, never what an object is.

## Features

- **The whole catalogue moving at once.** Positions are advanced on the graphics card in a vertex shader, in one draw call, so 52,000 points stay smooth. Time can run at ×1, ×10, ×60 or ×300.
- **Click or search** by name or NORAD number for a details card: owner, launch date and site, radar size, orbit class, perigee and apogee, inclination, period, live position, speed, and whether the object is in sunlight. The orbit is drawn as a line.
- **Filters** by type (working, dead, rocket body, debris, unidentified), orbit class (low, medium, geostationary, highly elliptical, beyond), constellation or series, owner, and a "military only" switch. No public catalogue has a military flag; it combines CelesTrak's military group with a name match.
- **A real sky.** Sun lighting with day and night, city lights at night (NASA Black Marble, upscaled 2× with Real-ESRGAN), an optional cloud layer from NASA VIIRS, terrain relief that reaches the poles (Mapzen Terrarium tiles), NASA's Deep Star Map 2020 precessed to the current epoch, the seven other planets placed within 0.25° of JPL DE440, and satellites dimmed when they are in Earth's shadow.
- **The Earth turns.** Above 1,200 km the camera stays fixed to the stars and the Earth spins beneath it; lower down it stays over the same ground.
- **No API keys needed** for any of the map layers.

## How it works

```
CelesTrak · Space-Track · McCants · GCAT · SATCAT
        │
        ▼
backend/ (Python)  — fetch, merge, de-duplicate, classify, simulate the missing layers
        │              → one compact catalogue file + stats
        ▼
FastAPI on Modal   — serves the catalogue, stats, baked map tiles and the built frontend;
        │              refreshes the catalogue in the background when it is older than 2 h
        ▼
frontend/ (TypeScript, Vite, CesiumJS, satellite.js)
                   — SGP4 propagation on the GPU, picking, filters, sky, planets
```

| Path | What it holds |
|---|---|
| `backend/sources.py` | Downloads from each source, with polite back-off (CelesTrak refuses repeat downloads before its data changes, about every 2 h). |
| `backend/catalog.py` | Merges sources, classifies orbits, builds the catalogue file. |
| `backend/simulate.py` | The two invented layers, and why they are built the way they are. |
| `backend/unreported.py` | The "launched but not reported" count. |
| `backend/import_omm.py` | Converts a Space-Track OMM file you downloaded by hand, for when automatic login is not available. |
| `backend/web.py`, `backend/local.py` | The web app, and a password-free local server. |
| `app.py` | Modal deployment: web function, catalogue refresh, volume. |
| `bake/bake_layers.py` | One-off GPU bake of the night-lights and cloud tile layers on Modal. |
| `frontend/src/gpuPoints.ts` | The GPU point layer: SGP4 in the vertex shader, shadow dimming, picking. |
| `frontend/src/terrain.ts` | Keyless terrain that covers the poles. |
| `frontend/src/celestial.ts` | Star map, Sun, planets. |
| `tools/make_skybox.py` | Rebuilds the star-map cube faces from NASA's source, byte for byte. |

## Run it on your machine

Needs Python 3.12 and Node 20.19+ or 22.12+.

```bash
# backend
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m backend.refresh --data ./data     # builds the catalogue (takes a few minutes)

# frontend
cd frontend && npm install && npm run build && cd ..

# serve
python -m backend.local                     # http://localhost:8000
```

For frontend work, run `npm run dev` in `frontend/` while `backend.local` is running; Vite proxies `/api` and `/tiles` to it.

Space-Track data is optional. Without an account the app uses CelesTrak, McCants and GCAT. To add Space-Track, set `SPACETRACK_USER` and `SPACETRACK_PASS` (a free account at space-track.org), or download a GP file by hand and convert it with `backend/import_omm.py`.

## Deploy to Modal

The app runs on [Modal](https://modal.com) as a CPU web function that scales to zero. Create two secrets in your workspace, `spacetrack` (`SPACETRACK_USER`, `SPACETRACK_PASS`) and `orbit-globe-auth` (`ORBIT_USER`, `ORBIT_PASS`, an HTTP Basic login in front of the whole site), then:

```bash
cd frontend && npm run build && cd ..
modal deploy app.py
modal run app.py::refresh_catalog
```

The night-lights and cloud layers are optional. `bake/bake_layers.py` explains each step; the full night bake cost about $1–2 of GPU time on an L40S.

## Tests

```bash
pytest                                       # backend: 66 tests
cd frontend && npm test                      # frontend unit: 53 tests
ORBIT_URL=http://localhost:8000 npm run e2e  # browser tests with Playwright
```

The frontend tests check positions against Python `sgp4` with `astropy` (within 1 km for four orbit classes) and planet positions against JPL DE440 (within 0.25°). For a password-protected deployment, point `ORBIT_AUTH_FILE` at a file holding `user:password`.

## Known limits

- Simulated and shape-only points are labelled as such and should never be read as real positions.
- Military tagging is a best effort; there is no authoritative public source.
- A faint grey disc shows at each pole where the map imagery stops at 85°.
- The cloud layer is one day's picture, not live, and draws Antarctic sea ice as cloud.
- `ANALYST_OBJECTS_REPORTED` in `backend/simulate.py` is a hand-entered figure from Space-Track's login page; update it when that page changes.

## Data and credits

- **CelesTrak** (Dr T.S. Kelso), GP elements and SATCAT. <https://celestrak.org>
- **Space-Track.org** (US Space Force, 18th/19th Space Defense Squadrons), GP elements. Basic orbit data may be redistributed with credit.
- **Mike McCants**, observed orbits of classified satellites, compiled by the hobbyist observer community. <https://www.mmccants.org>
- **GCAT**, Jonathan C. McDowell, General Catalog of Artificial Space Objects, CC-BY. <https://planet4589.org/space/gcat>
- **NASA SVS Deep Star Maps 2020** (NASA/Goddard SVS; Gaia DR2: ESA/Gaia/DPAC). See `frontend/public/skybox/README.md`.
- **NASA Black Marble** city lights and **NASA VIIRS** imagery and cloud mask (NASA Worldview/GIBS).
- **Mapzen Terrarium** elevation tiles, AWS Open Data.
- Base maps, switchable: **Esri** World Imagery (Esri, Maxar, Earthstar Geographics, GIS User Community); **Sentinel-2 cloudless 2024** by EOX (contains modified Copernicus Sentinel data; check EOX's licence before commercial use); **NASA Blue Marble** via GIBS.
- **CesiumJS** (Apache-2.0) and **satellite.js** (MIT).

Nothing here is endorsed by any of these organisations.

## Similar projects

Plenty of good satellite viewers exist; if you want something mature, start with these. Checked on 7 December 2026.

| Project | Open source | Notes |
|---|---|---|
| [KeepTrack](https://app.keeptrack.space) | [AGPL-3.0](https://github.com/thkruz/keeptrack.space) | The most complete open viewer: full catalogue, breakup simulation, analyst tools. |
| [satvis](https://satvis.space) | [MIT](https://github.com/Flowm/satvis) | CesiumJS + satellite.js like this one, also uses GCAT; pass predictions, offline app. |
| [StuffInSpace](https://ajmas.github.io/StuffInSpace) | [MIT](https://github.com/ajmas/StuffInSpace) | Maintained fork of the classic Stuff in Space. |
| [Exosphere](https://exosphere.connectedsystems.academy) | [MIT](https://github.com/Sem-CSA/exosphere) | Cesium; adds space weather, aurora and magnetic field. |
| [Perigee](https://perigee.info) | [MIT](https://github.com/dlamarre-dev/Perigee) | Three.js; also the Moon, Mars and probes. |
| [satellitemap.space](https://satellitemap.space) | No | Starlink focus, close-approach search. |
| [Privateer Wayfinder](https://wayfinder.privateer.com) | No | Conjunctions and glint prediction. |
| [Spacebook](https://spacebook.com) | No | COMSPOC data with covariance. |
| [Satellite Tracker 3D](https://satellitetracker3d.com) | No | Space-Track data, GCAT owners, debris filter. |

What Orbit Globe adds, as far as these projects' own pages describe them: hobbyist-observed orbits for classified satellites, labelled stand-ins for the ~17,000 unpublished analyst objects (so the total matches what is actually up there), the "launched but not reported" count, and SGP4 run fully in the vertex shader.

## Licence

Code: MIT, see `LICENSE`. The data and imagery listed above keep their own terms.
