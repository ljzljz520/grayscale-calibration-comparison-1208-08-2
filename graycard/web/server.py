"""Stdlib HTTP server exposing the gray-card comparison tool."""

from __future__ import annotations

import json
import math
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ..core.models import TIE_TOLERANCE_D
from ..core.pipeline import BUDGET_SECONDS, run_pipeline
from ..core.service import GrayCardService
from ..core.units import ALL_UNITS

WEB_DIR = os.path.dirname(__file__)


class Handler(BaseHTTPRequestHandler):
    service = GrayCardService()

    def log_message(self, fmt, *args):  # quiet console
        pass

    def _send(self, payload, status=200):
        def sanitize(obj):
            if isinstance(obj, float) and math.isnan(obj):
                return None
            if isinstance(obj, dict):
                return {k: sanitize(v) for k, v in obj.items()}
            if isinstance(obj, (list, tuple)):
                return [sanitize(v) for v in obj]
            return obj

        body = json.dumps(sanitize(payload), allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _file(self, name, content_type):
        path = os.path.join(WEB_DIR, name)
        with open(path, "rb") as fh:
            body = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        svc = self.service
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            return self._file("index.html", "text/html; charset=utf-8")
        if path == "/app.js":
            return self._file("app.js", "application/javascript; charset=utf-8")
        if path == "/style.css":
            return self._file("style.css", "text/css; charset=utf-8")
        if path == "/api/meta":
            return self._send({"units": ALL_UNITS, "tie_tolerance": TIE_TOLERANCE_D})
        if path.startswith("/api/overview"):
            unit = self._query_unit()
            ranked = svc.ranked()
            display = svc.display_values(unit)
            swatches = []
            for sid in ranked.order:
                sw = next(s for s in svc.swatches if s.swatch_id == sid)
                d0, d1 = sw.canonical()
                v0, v1 = display[sid]
                swatches.append({
                    "swatch_id": sid,
                    "name": sw.name,
                    "rank": ranked.ranks[sid],
                    "density": ranked.densities[sid],
                    "obs": [
                        {"unit": sw.observations[0].unit, "raw": sw.observations[0].value,
                         "display": v0, "density": d0},
                        {"unit": sw.observations[1].unit, "raw": sw.observations[1].value,
                         "display": v1, "density": d1},
                    ],
                    "disagreement": sw.disagreement(),
                    "step_interval": sw.step_interval,
                })
            steps = [s.__dict__.copy() for s in ranked.steps]
            return self._send({
                "calibration_id": svc.calibration_id(),
                "display_unit": unit,
                "order": ranked.order,
                "ranks": ranked.ranks,
                "tie_groups": ranked.tie_groups,
                "swatches": swatches,
                "steps": steps,
                "lists": svc.list_versions(),
            })
        if path == "/api/blind":
            return self._send({"matrix": svc.blind_matrix(),
                               "ranges": ["range-low", "range-high"]})
        if path == "/api/lists":
            return self._send({"versions": svc.list_versions(),
                               "latest": svc.latest_list().list_id,
                               "lists": [
                                   {"list_id": lid,
                                    "entries": [e.__dict__ for e in svc.get_list(lid).entries]}
                                   for lid in svc.list_versions()]})
        if path == "/api/revisions":
            return self._send({"revisions": [
                {"new_list": r.new_list.list_id,
                 "previous": r.previous.list_id,
                 "changed": [e.__dict__ for e in r.changed_entries],
                 "affected_ranks": list(r.affected_ranks)}
                for r in svc.revisions]})
        if path == "/api/pipeline":
            results, elapsed = run_pipeline()
            return self._send({"results": results, "elapsed_seconds": elapsed,
                               "budget_seconds": BUDGET_SECONDS,
                               "pass": elapsed <= BUDGET_SECONDS})
        if path == "/api/blind-sign/state":
            return self._send(svc.blind_sign_state())
        if path == "/api/blind-sign/audit":
            seed = self._query_int("seed", 0)
            return self._send(svc.blind_sign_audit(seed))
        if path == "/api/blind-sign/stress":
            seeds = self._query_int("seeds", 100)
            return self._send(svc.blind_sign_scramble_stress(seeds))
        if path == "/api/blind-sign/control":
            sessions = self._query_int("sessions", 200)
            seed = self._query_int("seed", 0)
            return self._send(svc.blind_zero_diff(sessions, seed if seed else None))
        if path == "/api/blind-sign/bias":
            return self._send(svc.blind_bias_probe())
        if path == "/api/blind-sign/seat-bias":
            return self._send(svc.blind_seat_bias())
        if path == "/api/blind-sign/reconcile":
            return self._send(svc.blind_reconciliation())
        if path == "/api/blind-sign/hall-stress":
            rounds = self._query_int("rounds", 1)
            per_hall = self._query_int("per_hall", 4)
            return self._send(svc.blind_hall_stress(rounds, per_hall))
        self._send({"error": "not found"}, 404)

    def do_POST(self):
        svc = self.service
        path = self.path.split("?", 1)[0]
        if path == "/api/calibration/b":
            rev = svc.apply_calibration_b()
            return self._send({
                "new_list": rev.new_list.list_id,
                "previous": rev.previous.list_id,
                "changed": [e.__dict__ for e in rev.changed_entries],
                "affected_ranks": list(rev.affected_ranks),
            })
        if path == "/api/calibration/reset":
            svc.reset_calibration()
            return self._send({"calibration_id": svc.calibration_id()})
        if path == "/api/blind-sign/sample":
            payload = self._read_json_body()
            try:
                delivery = svc.blind_sample(
                    hall_id=payload["hall_id"],
                    machine_id=payload["machine_id"],
                    header_id=payload["header_id"],
                    request_id=payload.get("request_id"))
            except KeyError as exc:
                return self._send({"error": f"unknown reference key: {exc}"}, 404)
            return self._send(delivery)
        if path == "/api/blind-sign/audit":
            payload = self._read_json_body()
            return self._send(svc.blind_sign_audit(int(payload.get("seed", 0))))
        self._send({"error": "not found"}, 404)

    def _read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _query_unit(self) -> str:
        from urllib.parse import parse_qs, urlparse
        q = parse_qs(urlparse(self.path).query)
        unit = q.get("unit", ["density"])[0]
        return unit if unit in ALL_UNITS else "density"

    def _query_int(self, name: str, default: int) -> int:
        from urllib.parse import parse_qs, urlparse
        q = parse_qs(urlparse(self.path).query)
        try:
            return int(q.get(name, [str(default)])[0])
        except (TypeError, ValueError):
            return default


def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"gray-card tool on http://{host}:{port}")
    httpd.serve_forever()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Gray-card comparison tool")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    serve(args.host, args.port)
