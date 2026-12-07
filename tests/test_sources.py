import json
import time

import httpx
import pytest

from backend import sources

RECORD = {"NORAD_CAT_ID": "5", "EPOCH": "2026-12-05T14:57:45", "MEAN_MOTION": "10.86", "ECCENTRICITY": "0.18"}


@pytest.fixture
def credentials(monkeypatch):
    monkeypatch.setenv("SPACETRACK_USER", "someone@example.org")
    monkeypatch.setenv("SPACETRACK_PASS", "not-a-real-password")


def patch_spacetrack(monkeypatch, login_text: str, calls: list[str]) -> None:
    """Route Space-Track requests to a stub that records them."""
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/ajaxauth/login"):
            return httpx.Response(200, text=login_text)
        return httpx.Response(200, text=json.dumps([RECORD]))

    real_client = httpx.Client
    monkeypatch.setattr(sources.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler)))


def test_without_credentials_only_a_stored_copy_is_used(tmp_path, monkeypatch):
    monkeypatch.delenv("SPACETRACK_USER", raising=False)
    cache = sources.Cache(tmp_path)
    assert sources.fetch_spacetrack(cache, []) == []
    cache.write("spacetrack-gp.json", json.dumps([RECORD]))
    log: list[str] = []
    assert sources.fetch_spacetrack(cache, log) == [RECORD]
    assert "no credentials" in log[0]


def test_successful_login_stores_the_records(tmp_path, monkeypatch, credentials):
    calls: list[str] = []
    patch_spacetrack(monkeypatch, '""', calls)
    cache = sources.Cache(tmp_path)
    assert sources.fetch_spacetrack(cache, []) == [RECORD]
    assert json.loads(cache.read("spacetrack-gp.json")) == [RECORD]
    assert len(calls) == 2


def test_refused_login_keeps_the_stored_copy_and_is_not_retried_for_a_day(tmp_path, monkeypatch, credentials):
    calls: list[str] = []
    patch_spacetrack(monkeypatch, '{"Login":"Failed"}', calls)
    cache = sources.Cache(tmp_path)
    cache.path("spacetrack-gp.json").write_text(json.dumps([RECORD]))   # a file imported by hand

    first_log: list[str] = []
    assert sources.fetch_spacetrack(cache, first_log) == [RECORD]
    assert "login refused" in first_log[0] and "1 records" in first_log[0]
    assert len(calls) == 1                                        # login only; no data request

    second_log: list[str] = []
    assert sources.fetch_spacetrack(cache, second_log) == [RECORD]
    assert "not retried" in second_log[0]
    assert len(calls) == 1                                        # no second login attempt


def test_a_fresh_stored_copy_is_used_without_any_request(tmp_path, monkeypatch, credentials):
    calls: list[str] = []
    patch_spacetrack(monkeypatch, '""', calls)
    cache = sources.Cache(tmp_path)
    cache.write("spacetrack-gp.json", json.dumps([RECORD]))
    assert sources.fetch_spacetrack(cache, []) == [RECORD]
    assert calls == []


def test_cache_freshness_comes_from_recorded_fetch_times_not_file_times(tmp_path):
    cache = sources.Cache(tmp_path)
    cache.path("by-hand.json").write_text("[]")
    assert cache.read("by-hand.json") == "[]"
    assert not cache.fresh("by-hand.json", 3600)           # never fetched by the app

    cache.write("fetched.json", "[]")
    assert cache.fresh("fetched.json", 3600)
    index = json.loads(cache.path(cache.INDEX).read_text())
    index["fetched"]["fetched.json"] = time.time() - 7200
    cache.path(cache.INDEX).write_text(json.dumps(index))
    assert not cache.fresh("fetched.json", 3600)


def zipped(member: str, text: str) -> bytes:
    import io
    import zipfile

    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(member, text)
    return archive.getvalue()


CANYON_MEASURED = ("Canyon 2\n"
                   "1 03889U 69036A   22058.58164633 0.00000000  00000-0  00000-0 0    08\n"
                   "2 03889  10.3920  54.5705 0924613 151.8146 208.1854  1.00414653    04\n")
CANYON_FORWARD = CANYON_MEASURED.replace("22058.58164633", "26340.50000000")
UNDATED_FORWARD = CANYON_FORWARD.replace("03889", "03890")


def test_hobbyist_orbits_carried_forward_keep_the_date_they_were_measured(tmp_path):
    replies = {"/tles/classfd.zip": zipped("classfd.tle", CANYON_MEASURED),
               "/tles/inttles.zip": zipped("inttles.tle", CANYON_FORWARD + UNDATED_FORWARD)}
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=replies[r.url.path])))
    batches = dict(sources.fetch_hobbyist(client, sources.Cache(tmp_path), []))

    assert [r["NORAD_CAT_ID"] for r in batches["hobbyist"]] == [3889]
    (forward,) = batches["hobbyist-forward"]              # 3890 has no measurement to date it by
    assert forward["EPOCH"].startswith("2026-12-06") and forward["OBSERVED_EPOCH"].startswith("2022-02-27")

    from backend import catalog
    merged = catalog.merge_gp([], batches.items())
    assert merged[3889]["src"] == "hobbyist-forward"
    assert merged[3889]["observed"].startswith("2022-02-27")


def test_hobbyist_files_are_kept_when_a_later_download_fails(tmp_path):
    good = {"/tles/classfd.zip": zipped("classfd.tle", CANYON_MEASURED),
            "/tles/inttles.zip": zipped("inttles.tle", CANYON_FORWARD)}
    failing = [False]
    client = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(500) if failing[0] else httpx.Response(200, content=good[r.url.path])))
    cache = sources.Cache(tmp_path)
    first = sources.fetch_hobbyist(client, cache, [])

    cache.path(cache.INDEX).write_text("{}")                # every copy is now stale
    failing[0] = True
    log: list[str] = []
    assert sources.fetch_hobbyist(client, cache, log) == first
    assert all("FAILED" in line and "previous copy" in line for line in log)


def test_a_refused_download_keeps_the_old_copy_and_is_not_repeated_at_once(tmp_path):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(403, text="GP data has not updated since your last successful download")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    cache = sources.Cache(tmp_path)
    cache.path("gp-active.json").write_text(json.dumps([RECORD]))            # an older copy, never timed

    for _ in range(2):
        log: list[str] = []
        text = sources._get_cached(client, cache, "gp-active.json", sources.GP_URL, None, 3600, sources._is_json_list, log)
        assert json.loads(text) == [RECORD]
    assert len(calls) == 1                                                    # second call used the cache
    assert log == ["gp-active.json: cache"]


def test_a_failed_first_download_is_tried_again_next_time(tmp_path):
    calls = []
    client = httpx.Client(transport=httpx.MockTransport(lambda r: calls.append(1) or httpx.Response(500)))
    cache = sources.Cache(tmp_path)
    for _ in range(2):
        assert sources._get_cached(client, cache, "satcat.csv", sources.SATCAT_URL, None, 3600,
                                   sources._looks_like("NORAD_CAT_ID"), []) is None
    assert len(calls) == 2


GCAT = """#JCAT\tDeepCat\tSatcat\tPiece\tActive\tType\tName\tLDate\tParent\tOwner\tState\tSDate\tExpandedStatus\tDDate\tODate\tPeriod\tPerigee\tPF\tApogee\tAF\tInc\tIF\tOpOrbit
# Updated 2026 Dec  6 1107:36
S00052\t-\t00052\t1960 XI 4\tD\tD\tMylar piece?\t1960 Aug 12\t-\tNASA\tUS\t1960 Aug 12\tLost\t-\t1976 Feb 28\t118.257\t1490\t-\t1714\t-\t47.15\t-\tLEO/I
S00635\t-\t00635\t1963-030B\tP\tP\tTRS 9\t1963 Jul 19\t-\tUSAF\tUS\t1963 Jul 19\tIn Earth orbit\t-\t2025 Oct  8\t167.842\t3656\t-\t3745\t-\t88.42\t-\tMEO
S00001\t-\t00001\t1957 ALP 1\tR\tR2\tStage 2\t1957 Oct  4\t-\tRKKE\tSU\t1957 Oct  4\tReentered Earth atmosphere\t1957 Dec  1\t-\t96.2\t215\t-\t939\t-\t65.1\t-\tLEO
S99999\t-\t99999\t-\tP\tP\tNo numbers\t2020 Jan  1\t-\tX\tUS\t2020 Jan  1\tIn Earth orbit\t-\t-\t-\t-\t-\t-\t-\t-\t-\t-
A01234\t-\tNNA\t-\tP\tP\tNo catalogue number\t2020 Jan  1\t-\tX\tUS\t2020 Jan  1\tIn Earth orbit\t-\t-\t100\t700\t-\t710\t-\t98\t-\tLEO
"""


def test_gcat_shapes_keep_only_numbered_objects_still_up_with_all_four_numbers():
    shapes = sources.parse_gcat_shapes(GCAT)
    assert set(shapes) == {52, 635}
    assert shapes[52] == {"period": 118.257, "perigee": 1490.0, "apogee": 1714.0, "inc": 47.15}
    assert sources.parse_gcat_shapes("") == {}


def get_satcat(client, cache, log=None):
    return sources._get_cached(client, cache, "satcat.csv", sources.SATCAT_URL, None, 3600,
                               sources._looks_like("NORAD_CAT_ID"), log if log is not None else [])


def test_a_broken_or_truncated_table_does_not_replace_the_stored_copy(tmp_path):
    good = "OBJECT_NAME,NORAD_CAT_ID\n" + "X,1\n" * 100
    bodies = ["<html>Service unavailable</html>", "OBJECT_NAME,NORAD_CAT_ID\n" + "X,1\n" * 10]
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=bodies.pop(0))))
    cache = sources.Cache(tmp_path)
    cache.path("satcat.csv").write_text(good)

    for _ in range(2):
        log: list[str] = []
        assert get_satcat(client, cache, log) == good
        assert "unexpected content" in log[0]
        cache.path(cache.INDEX).write_text("{}")            # allow the next attempt at once
    assert cache.read("satcat.csv") == good


def test_a_passing_error_is_retried_soon_but_a_refusal_waits_the_full_period(tmp_path, monkeypatch):
    statuses = [500, 403]
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(statuses.pop(0))))
    cache = sources.Cache(tmp_path)
    cache.path("satcat.csv").write_text("OBJECT_NAME,NORAD_CAT_ID\nX,1\n")
    clock = [1_000_000.0]
    monkeypatch.setattr(sources.time, "time", lambda: clock[0])

    get_satcat(client, cache)                                # 500: retry after a short pause
    assert cache.fresh("satcat.csv", 3600)
    clock[0] += sources.RETRY_AFTER_ERROR + 1
    assert not cache.fresh("satcat.csv", 3600)

    get_satcat(client, cache)                                # 403: wait out the whole period
    clock[0] += sources.RETRY_AFTER_ERROR + 1
    assert cache.fresh("satcat.csv", 3600)
    clock[0] += 3600
    assert not cache.fresh("satcat.csv", 3600)


def test_an_error_without_a_message_still_falls_back_to_the_stored_copy(tmp_path):
    def broken(request):
        raise httpx.ReadError("")

    cache = sources.Cache(tmp_path)
    cache.path("satcat.csv").write_text("OBJECT_NAME,NORAD_CAT_ID\nX,1\n")
    log: list[str] = []
    assert get_satcat(httpx.Client(transport=httpx.MockTransport(broken)), cache, log).startswith("OBJECT_NAME")
    assert "ReadError" in log[0]


def test_an_index_file_from_the_first_version_is_still_understood(tmp_path):
    cache = sources.Cache(tmp_path)
    cache.path("a.json").write_text("[]")
    cache.path(cache.INDEX).write_text(json.dumps({"a.json": time.time()}))
    assert cache.fresh("a.json", 3600)
    cache.mark_fetched("b.json")
    assert cache.fresh("a.json", 3600)
