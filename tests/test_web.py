import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from graycard.web.server import Handler


@pytest.fixture()
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    host, port = httpd.server_address
    yield f"http://{host}:{port}"
    httpd.shutdown()
    httpd.server_close()


def _get(base, path):
    with urllib.request.urlopen(base + path) as resp:
        return json.load(resp)


def _post(base, path):
    req = urllib.request.Request(base + path, method="POST")
    with urllib.request.urlopen(req) as resp:
        return json.load(resp)


def test_index_and_assets_served(server):
    for path in ("/", "/app.js", "/style.css"):
        with urllib.request.urlopen(server + path) as resp:
            assert resp.status == 200
            assert len(resp.read()) > 0


def test_order_identical_for_all_units_over_http(server):
    orders = {}
    for unit in ("density", "reflect_pct", "raw_dn"):
        data = _get(server, f"/api/overview?unit={unit}")
        orders[unit] = data["order"]
        assert data["display_unit"] == unit
    assert all(o == orders["density"] for o in orders.values())


def test_steps_and_tie_over_http(server):
    data = _get(server, "/api/overview")
    assert data["tie_groups"] == [["G10", "G11"]]
    real = [s for s in data["steps"] if not s["tied"]]
    assert len(real) == 16
    assert all(s["inside_interval"] for s in real)
    tie_step = next(s for s in data["steps"] if s["tied"])
    assert abs(tie_step["step_d"]) <= 0.012


def test_blind_matrix_flags_indeterminate(server):
    data = _get(server, "/api/blind")
    verdicts = data["matrix"]["B09"]["B10"]
    low = next(v for v in verdicts if v["range_id"] == "range-low")
    high = next(v for v in verdicts if v["range_id"] == "range-high")
    assert low["comparable"] is False  # both saturated on sensitive range
    assert high["comparable"] is True  # attenuated range still reads them


def test_calibration_switch_publishes_incrementally_and_keeps_history(server):
    before = _get(server, "/api/lists")
    revision = _post(server, "/api/calibration/b")
    after = _get(server, "/api/lists")

    assert revision["previous"] == before["latest"]
    assert revision["new_list"] == after["latest"]
    assert len(revision["changed"]) > 0
    # both versions retained
    assert len(after["versions"]) == len(before["versions"]) + 1
    oldest = next(l for l in after["lists"]
                  if l["list_id"] == before["latest"])
    assert oldest["entries"][0]["cal_id"] == "cal-batch-A"
    newest = next(l for l in after["lists"]
                  if l["list_id"] == after["latest"])
    assert newest["entries"][0]["cal_id"] == "cal-batch-B"

    overview = _get(server, "/api/overview")
    assert overview["tie_groups"] == [["G10", "G11"]]

    reset = _post(server, "/api/calibration/reset")
    assert reset["calibration_id"] == "cal-batch-A"


def test_pipeline_endpoint_reports_budget(server):
    data = _get(server, "/api/pipeline")
    assert len(data["results"]) == 50
    assert data["budget_seconds"] == 6.0
    assert data["pass"] is True
    assert data["elapsed_seconds"] <= 6.0


def test_unknown_route_404(server):
    with pytest.raises(urllib.error.HTTPError) as exc:
        _get(server, "/api/nope")
    assert exc.value.code == 404
