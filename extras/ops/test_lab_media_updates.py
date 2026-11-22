#!/usr/bin/env python3
"""Tests for lab-media-updates (no network, no docker). Run: python3 -I test_lab_media_updates.py"""
import importlib.machinery, importlib.util, io, json, pathlib, time, unittest, urllib.error

HERE = pathlib.Path(__file__).resolve().parent
loader = importlib.machinery.SourceFileLoader("lmu", str(HERE / "lab-media-updates"))
spec = importlib.util.spec_from_loader("lmu", loader)
lmu = importlib.util.module_from_spec(spec)
loader.exec_module(lmu)

D1, D2 = "sha256:" + "1" * 64, "sha256:" + "2" * 64
NOW = 1_800_000_000


class Parse(unittest.TestCase):
    def test_refs(self):
        self.assertEqual(lmu.parse_ref("lscr.io/linuxserver/radarr:latest"), ("lscr.io", "linuxserver/radarr", "latest"))
        self.assertEqual(lmu.parse_ref("qmcgaw/gluetun:v3"), ("registry-1.docker.io", "qmcgaw/gluetun", "v3"))
        self.assertEqual(lmu.parse_ref("ghcr.io/seerr-team/seerr:latest"), ("ghcr.io", "seerr-team/seerr", "latest"))
        self.assertEqual(lmu.parse_ref("golift/unpackerr"), ("registry-1.docker.io", "golift/unpackerr", "latest"))
        self.assertEqual(lmu.parse_ref("nginx"), ("registry-1.docker.io", "library/nginx", "latest"))
        self.assertEqual(lmu.parse_ref("localhost:5000/x:1"), ("localhost:5000", "x", "1"))
        self.assertIsNone(lmu.parse_ref("a/b@" + D1))


class Compare(unittest.TestCase):
    def go(self, items, remote, state=None, now=NOW, budget=60):
        def fetch(h, r, t):
            v = remote[r]
            if isinstance(v, Exception): raise v
            return v
        return lmu.evaluate(items, now, state or {}, fetch=fetch, budget=budget)

    def test_up_to_date_newer_and_unknown(self):
        items = [("a", "r.io/x/a:latest", [D1]), ("b", "r.io/x/b:latest", [D1]), ("c", "r.io/x/c:latest", [D1]), ("d", "r.io/x/d:latest", []), ("e", "r.io/x/e@" + D1, [D1])]
        res, st = self.go(items, {"x/a": D1, "x/b": D2, "x/c": OSError("net"), "x/d": D1, "x/e": D1})
        self.assertEqual(res, {"a": 0, "b": 1, "c": -1, "d": -1, "e": 0})              # e is pinned by digest: never outdated
        self.assertEqual(st["first_seen"], {"b": NOW})

    def test_multiple_local_digests_any_match_counts(self):
        res, _ = self.go([("a", "r.io/x/a:latest", [D2, D1])], {"x/a": D1}); self.assertEqual(res["a"], 0)

    def test_first_seen_is_kept_then_reset_when_current(self):
        items = [("b", "r.io/x/b:latest", [D1])]
        _, st = self.go(items, {"x/b": D2}, now=NOW)
        _, st2 = self.go(items, {"x/b": D2}, state=st, now=NOW + 5 * 86400)
        self.assertEqual(st2["first_seen"]["b"], NOW)                                  # does not restart the clock
        _, st3 = self.go(items, {"x/b": OSError()}, state=st2, now=NOW + 6 * 86400)
        self.assertEqual(st3["first_seen"]["b"], NOW)                                  # unknown keeps what we knew
        _, st4 = self.go([("b", "r.io/x/b:latest", [D2])], {"x/b": D2}, state=st3, now=NOW + 7 * 86400)
        self.assertEqual(st4["first_seen"], {})                                        # updated: cleared

    def test_removed_service_is_forgotten(self):
        _, st = self.go([("a", "r.io/x/a:latest", [D1])], {"x/a": D2})
        _, st2 = self.go([("z", "r.io/x/z:latest", [D1])], {"x/z": D1}, state=st)
        self.assertEqual(st2["first_seen"], {})

    def test_budget_exhausted_gives_unknown_not_a_hang(self):
        res, _ = self.go([("a", "r.io/x/a:latest", [D1])], {"x/a": D1}, budget=-1); self.assertEqual(res["a"], -1)


class Review(unittest.TestCase):
    """Findings of the code review (2026-11-22)."""
    def go(self, items, state=None):
        return lmu.evaluate(items, NOW, state or {}, fetch=lambda h, r, t: D1, budget=60)

    def test_bare_image_id_is_unknown_not_a_phantom_library_image(self):
        res, _ = self.go([("a", "sha256:" + "a" * 64, [D1])]); self.assertEqual(res["a"], -1)

    def test_digest_pinned_ref_is_never_outdated(self):
        res, _ = self.go([("a", "r.io/x/a:1@" + D1, [D1])]); self.assertEqual(res["a"], 0)

    def test_unknown_service_keeps_its_clock_in_the_age(self):
        t = lmu.render({"a": -1}, {"a": NOW - 8 * 86400}, NOW, False, 0)
        self.assertIn("oldest_age_seconds %d" % (8 * 86400), t)

    def test_empty_docker_answer_keeps_the_clocks_and_the_age(self):
        t = lmu.render({}, {"a": NOW - 8 * 86400}, NOW, False, 0)
        self.assertIn("oldest_age_seconds %d" % (8 * 86400), t); self.assertIn("updates_success 0", t)

    def test_up_to_date_service_clears_its_age(self):
        t = lmu.render({"a": 0}, {}, NOW, True, NOW); self.assertIn("oldest_age_seconds 0", t)      # evaluate() drops first_seen of a current service


class Render(unittest.TestCase):
    def test_format_and_oldest_age(self):
        t = lmu.render({"a": 0, "b": 1, "c": -1}, {"b": NOW - 3 * 86400}, NOW, False, NOW - 86400)
        self.assertIn('lab_media_updates_available{service="b"} 1', t); self.assertIn('{service="c"} -1', t)
        self.assertIn("lab_media_updates_total 1", t); self.assertIn("lab_media_updates_oldest_age_seconds 259200", t)
        self.assertIn("lab_media_updates_success 0", t); self.assertIn("lab_media_updates_success_timestamp_seconds %d" % (NOW - 86400), t)

    def test_nothing_waiting_is_zero_age(self):
        t = lmu.render({"a": 0}, {}, NOW, True, NOW); self.assertIn("oldest_age_seconds 0", t); self.assertIn("updates_total 0", t)

    def test_no_secrets_or_addresses(self):
        t = lmu.render({"a": 1}, {"a": NOW}, NOW, True, NOW)
        for bad in ("http", "token", "sha256", "Bearer"): self.assertNotIn(bad, t)


class FakeResp:
    def __init__(self, headers=None, body=b""): self.headers, self._b = headers or {}, body
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self): return self._b


class Registry(unittest.TestCase):
    def setUp(self): self.orig = lmu.urllib.request.urlopen
    def tearDown(self): lmu.urllib.request.urlopen = self.orig

    def test_token_flow(self):
        calls = []
        def fake(req, timeout=0):
            url = req.full_url; calls.append((req.get_method(), url))
            if "auth.example" in url: return FakeResp(body=json.dumps({"token": "TOK"}).encode())
            if req.get_header("Authorization") != "Bearer TOK":
                raise urllib.error.HTTPError(url, 401, "no", {"WWW-Authenticate": 'Bearer realm="https://auth.example/token",service="reg",scope="repository:x/a:pull"'}, io.BytesIO())
            return FakeResp(headers={"Docker-Content-Digest": D1})
        lmu.urllib.request.urlopen = fake
        self.assertEqual(lmu.registry_digest("reg.example", "x/a", "latest"), D1)
        self.assertEqual([c[0] for c in calls], ["HEAD", "GET", "HEAD"])

    def test_bad_digest_header_is_an_error(self):
        lmu.urllib.request.urlopen = lambda req, timeout=0: FakeResp(headers={"Docker-Content-Digest": "nope"})
        with self.assertRaises(ValueError): lmu.registry_digest("reg.example", "x/a", "latest")

    def test_insecure_realm_is_refused(self):
        def fake(req, timeout=0):
            raise urllib.error.HTTPError("u", 401, "no", {"WWW-Authenticate": 'Bearer realm="http://evil/token"'}, io.BytesIO())
        lmu.urllib.request.urlopen = fake
        with self.assertRaises(urllib.error.HTTPError): lmu.registry_digest("reg.example", "x/a", "latest")


if __name__ == "__main__":
    unittest.main(verbosity=1)
