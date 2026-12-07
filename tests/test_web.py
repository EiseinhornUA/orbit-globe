import gzip
import json

from fastapi.testclient import TestClient

from backend.refresh import CATALOG_FILE, STATS_FILE
from backend.web import create_app


def make_client(tmp_path, **kwargs) -> TestClient:
    (tmp_path / CATALOG_FILE).write_bytes(gzip.compress(json.dumps({"objects": [[1]]}).encode()))
    (tmp_path / STATS_FILE).write_text(json.dumps({"catalogued": 1}))
    tile = tmp_path / "tiles" / "night" / "1" / "0"
    tile.mkdir(parents=True)
    (tile / "0.png").write_bytes(b"\x89PNG")
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<h1>globe</h1>")
    return TestClient(create_app(tmp_path, static, **kwargs))


def test_serves_catalogue_gzipped_and_stats(tmp_path):
    client = make_client(tmp_path)
    reply = client.get("/api/catalog")
    assert reply.headers["content-encoding"] == "gzip"
    assert reply.json() == {"objects": [[1]]}
    assert client.get("/api/stats").json() == {"catalogued": 1}
    assert "globe" in client.get("/").text


def test_tiles_found_missing_and_bad_layer(tmp_path):
    client = make_client(tmp_path)
    assert client.get("/tiles/night/1/0/0.png").status_code == 200
    assert client.get("/tiles/night/1/0/9.png").status_code == 404
    assert client.get("/tiles/..%2Fraw/1/0/0.png").status_code == 404
    assert client.get("/tiles/night/1/0/0.exe").status_code == 404


def test_password_guards_everything_but_health(tmp_path):
    client = make_client(tmp_path, user="orbit", password="s3cret")
    assert client.get("/healthz").status_code == 200
    assert client.get("/api/stats").status_code == 401
    assert client.get("/").status_code == 401
    assert client.get("/api/stats", auth=("orbit", "wrong")).status_code == 401
    assert client.get("/api/stats", auth=("orbit", "s3cret")).json() == {"catalogued": 1}


def test_missing_catalogue_is_a_503(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert TestClient(create_app(empty, None)).get("/api/stats").status_code == 503


def test_layers_manifest_is_empty_until_baked(tmp_path):
    client = make_client(tmp_path)
    assert client.get("/api/layers").json() == {}
    (tmp_path / "tiles" / "manifest.json").write_text('{"night": {"maxLevel": 9}}')
    assert client.get("/api/layers").json() == {"night": {"maxLevel": 9}}


def test_large_static_files_are_compressed_and_the_catalogue_is_not_compressed_twice(tmp_path):
    client = make_client(tmp_path)
    (tmp_path / "static" / "big.js").write_text("const orbit = 1;\n" * 2000)
    script = client.get("/big.js", headers={"Accept-Encoding": "gzip"})
    assert script.headers["content-encoding"] == "gzip"
    assert script.text.startswith("const orbit")
    catalogue = client.get("/api/catalog", headers={"Accept-Encoding": "gzip"})
    assert catalogue.headers["content-encoding"] == "gzip"
    assert catalogue.json() == {"objects": [[1]]}


def test_a_garbled_password_header_is_refused_not_a_server_error(tmp_path):
    client = make_client(tmp_path, user="orbit", password="s3cret")
    assert client.get("/api/stats", headers={"Authorization": "Basic \u00e9".encode("latin-1")}).status_code == 401


def test_map_tiles_are_not_compressed_again(tmp_path):
    client = make_client(tmp_path)
    (tmp_path / "tiles" / "night" / "1" / "0" / "1.png").write_bytes(b"\x89PNG" + b"0" * 5000)
    reply = client.get("/tiles/night/1/0/1.png", headers={"Accept-Encoding": "gzip"})
    assert reply.status_code == 200 and "content-encoding" not in reply.headers
