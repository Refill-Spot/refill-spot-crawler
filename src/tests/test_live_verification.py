"""Synthetic rendered DOM tests; no browser or database access."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import verify_live_stores as live
from src.core.collection import CollectionError, SOURCE_UNAVAILABLE, atomic_json, fetch_rendered

NAME = "채선당 올림픽공원점"
ADDRESS = "서울특별시 강동구 강동대로 143-22 빌딩 2층"


def entry(key):
    return {"sourceId": key, "sourceUrl": f"https://www.diningcode.com/profile.php?rid={key}",
            "name": "Historical wrong name", "address": "Historical wrong address"}


def html(menu=True, structured=None):
    body = f'''<h1>{NAME}</h1><li class="locat"><a>서울특별시</a><a>강동구</a>
    <a>강동대로</a><a>143-22</a><span>빌딩 2층</span><button>복사</button>
    <div id="jibun_detail" style="display:none">성내동 999 지번<button>닫기</button></div></li>
    <li class="tel">02-123-4567</li><div>010-0000-0000 PRIVATE REVIEW</div>
    <li class="hour"><div class="hour-main-grid"><span id="today-main-hours"
    class="today-main-hours">11:00-22:00</span></div></li>'''
    if menu:
        body += '''<div class="menu-info-wrapper"><div class="first-line">
        <p class="restaurant-menu-item"><span class="restaurant-menu">샤브샤브 무한리필</span></p>
        <p class="restaurant-price">19,000원</p></div></div>'''
    if structured is not None:
        body += '<script type="application/ld+json">' + json.dumps(structured, ensure_ascii=False) + '</script>'
    return body


def geo(**changes):
    return {"@type": "Restaurant", "name": NAME, "address": ADDRESS,
            "geo": {"latitude": 37.52, "longitude": 127.12}, **changes}


class LiveVerificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name) / "output.json"
        self.checkpoint = self.output.with_name("output.json.checkpoint.json")
        self.fetch = patch.object(live, "fetch_rendered", return_value=html()).start()
        self.sleep = patch.object(live.time, "sleep").start()
        self.addCleanup(patch.stopall)

    def run_verify(self, keys=("a",), **kwargs):
        return live.verify([entry(k) for k in keys], self.output,
                           confirm_source_permission=True, **kwargs)

    def records(self):
        return json.loads(self.output.read_text(encoding="utf-8"))["records"]

    def test_observed_identity_phone_address_and_real_parser(self):
        with patch.object(live, "parse_listing", wraps=live.parse_listing) as parser:
            self.run_verify()
        record = self.records()[0]
        self.assertEqual(record["status"], "success")
        self.assertEqual(record["name"], NAME)
        self.assertEqual(record["address"], ADDRESS)
        self.assertEqual(record["phone"], "02-123-4567")
        self.assertEqual(record["origin"], live.ORIGIN)
        self.assertEqual(parser.call_args.args[1]["name"], NAME)
        self.assertEqual(parser.call_args.args[1]["address"], ADDRESS)
        self.assertTrue(record["menuItems"])
        self.assertEqual(record["eligibility"]["sourceId"], "a")
        self.assertIn("11:00-22:00", record["openHours"])
        self.assertEqual(datetime.fromisoformat(record["observedAt"]).utcoffset(), timedelta(0))
        for path in (self.output, self.checkpoint):
            data = path.read_text(encoding="utf-8")
            for secret in ("PRIVATE REVIEW", "Historical wrong", "성내동", "복사", "닫기"):
                self.assertNotIn(secret, data)

    def test_missing_menu_keeps_identity_and_no_manifest_fallback(self):
        record = live.observe(html(menu=False), entry("a"), datetime.now(timezone.utc).isoformat())
        self.assertEqual(record["status"], "missing_menu")
        self.assertEqual(record["reasonCode"], "missing_menu")
        self.assertEqual((record["name"], record["address"], record["phone"]), (NAME, ADDRESS, "02-123-4567"))
        record = live.observe(html().replace(f"<h1>{NAME}</h1>", ""), entry("a"), "2026-01-01T00:00:00+00:00")
        self.assertIsNone(record["name"])
        self.assertEqual(record["status"], "parse_failure")
        self.assertEqual(record["reasonCode"], "rendered_parse_failure")

    def test_public_geo_only_and_conflicts(self):
        address = {"addressRegion": "서울특별시", "addressLocality": "강동구", "streetAddress": "강동대로 143-22 빌딩 2층"}
        cases = [
            (geo(), (37.52, 127.12)),
            ({"@graph": [geo(name=" 채선당  올림픽공원점 ", address=address)]}, (37.52, 127.12)),
            (None, (None, None)),
            (geo(name="다른 가게"), (None, None)),
            (geo(address="다른 주소"), (None, None)),
            (geo(geo={"latitude": 127.12, "longitude": 37.52}), (None, None)),
            (geo(geo={"latitude": 91, "longitude": 200}), (None, None)),
            (geo(geo={"latitude": "NaN", "longitude": 127.12}), (None, None)),
            (geo(geo={"latitude": True, "longitude": 127.12}), (None, None)),
            (geo(geo={"latitude": "bad"}), (None, None)),
            ([geo(), geo(geo={"latitude": 37.53, "longitude": 127.12})], (None, None)),
            ([geo(), geo(geo={"latitude": "bad"})], (None, None)),
        ]
        for structured, expected in cases:
            with self.subTest(structured=structured):
                record = live.observe(html(structured=structured) + '<script>window.map={lat:37.52,lng:127.12}</script>', entry("a"), "2026-01-01T00:00:00+00:00")
                self.assertEqual((record["lat"], record["lng"]), expected)

    def test_parser_error_retains_current_identity_not_historical_data(self):
        with patch.object(live, "parse_listing", side_effect=ValueError("private parser detail")):
            self.run_verify()
        record = self.records()[0]
        self.assertEqual(record["status"], "parse_failure")
        self.assertEqual(record["name"], NAME)
        self.assertEqual(record["address"], ADDRESS)
        self.assertEqual(record["phone"], "02-123-4567")
        self.assertNotIn("private parser detail", self.output.read_text(encoding="utf-8"))

    def test_sequential_checkpoint_limit_and_resume(self):
        def fetched(current):
            saved = self.records()
            index = ("a", "b", "c").index(current["sourceId"])
            self.assertEqual([r["status"] for r in saved[:index]], ["success"] * index)
            self.assertEqual(len(saved), 3)
            return html()
        self.fetch.side_effect = fetched
        first = self.run_verify(("a", "b", "c"), limit=2)
        self.assertEqual(first["attempted"], 2)
        self.assertEqual([r["status"] for r in self.records()], ["success", "success", "pending"])
        before = self.records()[0]
        second = self.run_verify(("a", "b", "c"))
        self.assertEqual(second, {"attempted": 1, "resumed": 2, "errors": 0})
        self.assertEqual(self.records()[0], before)
        self.sleep.assert_called_once()
        self.assertGreater(self.sleep.call_args.args[0], 2.5)

    def test_unavailable_resumes_missing_menu_retries_no_circuit(self):
        self.fetch.side_effect = [f"<p>{SOURCE_UNAVAILABLE}</p>"] * 4 + [html(menu=False)]
        self.assertEqual(self.run_verify(("a", "b", "c", "d", "e"))["attempted"], 5)
        self.fetch.side_effect = None
        self.fetch.return_value = html(menu=False)
        result = self.run_verify(("a", "b", "c", "d", "e"))
        self.assertEqual((result["attempted"], result["resumed"]), (1, 4))
        self.assertEqual(self.records()[0]["status"], "source_unavailable")

    def test_expiry_version_manifest_and_failed_refresh_preserve(self):
        self.run_verify(("a", "b"))
        original = self.records()[0]
        state = json.loads(self.checkpoint.read_text(encoding="utf-8"))
        state["records"]["a"]["observedAt"] = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        atomic_json(self.checkpoint, state)
        self.fetch.side_effect = CollectionError("timeout")
        self.assertEqual(self.run_verify(("a", "b"))["attempted"], 1)
        self.assertEqual(self.records()[0]["status"], "timeout")
        self.assertIsNone(self.records()[0]["name"])
        state = json.loads(self.checkpoint.read_text(encoding="utf-8"))
        self.assertEqual(state["previousRecords"]["a"]["name"], original["name"])
        self.run_verify(("a", "b"))
        state = json.loads(self.checkpoint.read_text(encoding="utf-8"))
        self.assertEqual(state["previousRecords"]["a"]["name"], original["name"])
        self.fetch.side_effect = None
        with patch.object(live, "VERSION", live.VERSION + 1):
            self.assertEqual(self.run_verify(("a", "b"), limit=1)["attempted"], 1)
            # Untouched b must still refresh after a limited version-invalidated pass.
            self.assertEqual(self.run_verify(("a", "b"))["attempted"], 1)
        changed = [dict(entry("a"), name="Changed manifest"), entry("b")]
        result = live.verify(changed, self.output, confirm_source_permission=True)
        self.assertEqual(result["attempted"], 2)

    def test_browser_failures_stop_but_parser_failures_do_not(self):
        self.fetch.side_effect = CollectionError("timeout")
        self.run_verify(("a", "b", "c", "d"))
        self.assertEqual(self.fetch.call_count, 3)
        self.assertEqual(self.records()[-1]["status"], "pending")
        self.fetch.reset_mock(side_effect=True)
        self.fetch.return_value = '<div class="menu-info-wrapper"></div>'
        self.assertEqual(self.run_verify(("a", "b", "c", "d"))["attempted"], 4)
        self.fetch.side_effect = CollectionError("blocked")
        self.assertEqual(self.run_verify(("a", "b", "c", "d"))["attempted"], 1)
        self.assertEqual(self.records()[0]["status"], "blocked")

    @patch("src.core.collection.subprocess.run")
    def test_transport_failures_persist_safe_reasons_and_leave_pending(self, run):
        self.fetch.side_effect = fetch_rendered
        run.return_value = subprocess.CompletedProcess(
            [], 1, "PRIVATE STDOUT", "UNKNOWN SECRET STDERR")
        counts = self.run_verify(("a", "b", "c", "d"))
        self.assertEqual(counts, {"attempted": 3, "resumed": 0, "errors": 3})
        self.assertEqual(run.call_count, 6)
        records = self.records()
        for record in records[:3]:
            self.assertEqual(record["status"], "parse_failure")
            self.assertEqual(record["reasonCode"], "cli_exit_nonzero")
            self.assertIsNone(record["origin"])
            self.assertIsNone(record["eligibility"])
            self.assertEqual(record["menuItems"], [])
        self.assertEqual(records[-1], live.empty_record(entry("d")))
        state = json.loads(self.checkpoint.read_text(encoding="utf-8"))
        self.assertNotIn("d", state["fingerprints"])
        for record in records:
            self.assertEqual(state["records"][record["sourceId"]], record)
        for path in (self.output, self.checkpoint):
            data = path.read_text(encoding="utf-8")
            self.assertNotIn("PRIVATE", data)
            self.assertNotIn("SECRET", data)

    @patch("src.core.collection.subprocess.run")
    def test_transient_transport_failure_persists_only_success(self, run):
        self.fetch.side_effect = fetch_rendered
        run.side_effect = [
            subprocess.CompletedProcess([], 1, "", "UNKNOWN SECRET STDERR"),
            subprocess.CompletedProcess([], 0, "COLLECTION_RESULT=" + json.dumps(
                {"status": "ok", "html": html()}), ""),
        ]
        self.assertEqual(self.run_verify(), {"attempted": 1, "resumed": 0, "errors": 0})
        self.assertEqual(run.call_count, 2)
        self.sleep.assert_called_once_with(2)
        self.assertIsNone(self.records()[0]["reasonCode"])
        for path in (self.output, self.checkpoint):
            data = path.read_text(encoding="utf-8")
            for secret in ("UNKNOWN SECRET", "PRIVATE REVIEW", "<h1>"):
                self.assertNotIn(secret, data)

    @patch("src.core.collection.subprocess.run")
    def test_captcha_html_stops_without_transport_retry(self, run):
        self.fetch.side_effect = fetch_rendered
        run.return_value = subprocess.CompletedProcess([], 0, "COLLECTION_RESULT=" + json.dumps(
            {"status": "ok", "html": html() + "<p>captcha SECRET CHALLENGE</p>"}), "")
        self.assertEqual(self.run_verify(("a", "b"))["attempted"], 1)
        run.assert_called_once()
        self.sleep.assert_not_called()
        record, pending = self.records()
        self.assertEqual((record["status"], record["reasonCode"]), ("blocked", "blocked"))
        self.assertIsNone(record["name"])
        self.assertIsNone(record["eligibility"])
        self.assertEqual(pending, live.empty_record(entry("b")))
        for path in (self.output, self.checkpoint):
            self.assertNotIn("SECRET CHALLENGE", path.read_text(encoding="utf-8"))

    def test_failure_reasons_are_saved_without_exception_text(self):
        cases = [
            (CollectionError("parse_failure", "protocol_missing_result"), "protocol_missing_result"),
            (CollectionError("parse_failure", "protocol_invalid_result"), "protocol_invalid_result"),
            (CollectionError("parse_failure", "cli_unavailable"), "cli_unavailable"),
            (CollectionError("timeout"), "browser_timeout"),
            (RuntimeError("UNKNOWN SECRET ERROR"), "browser_failure"),
        ]
        for error, reason in cases:
            with self.subTest(reason=reason):
                self.fetch.side_effect = error
                self.run_verify()
                self.assertEqual(self.records()[0]["reasonCode"], reason)
                for path in (self.output, self.checkpoint):
                    data = path.read_text(encoding="utf-8")
                    self.assertNotIn("UNKNOWN SECRET", data)
                    self.assertIn(reason, data)

    def test_checkpoint_recovers_interrupted_output(self):
        def write(path, value):
            if Path(path) == self.output and value["records"][0]["status"] == "success":
                raise OSError("interruption")
            atomic_json(path, value)
        with patch.object(live, "atomic_json", side_effect=write):
            with self.assertRaises(OSError):
                self.run_verify()
        self.assertEqual(self.run_verify()["resumed"], 1)
        self.assertEqual(self.records()[0]["status"], "success")
        self.assertEqual(self.fetch.call_count, 1)

    def test_guards_and_freshness(self):
        for kwargs in ({"limit": 0}, {"limit": 501}, {"gap": 2.99}, {"gap": float("nan")}):
            with self.assertRaises(ValueError):
                self.run_verify(**kwargs)
        with self.assertRaises(ValueError):
            live.verify([entry("a")], self.output)
        self.fetch.assert_not_called()
        now = datetime.now(timezone.utc)
        for observed in (now + timedelta(seconds=1), now - timedelta(hours=24)):
            self.assertFalse(live.reusable({"status": "success", "observedAt": observed.isoformat()}, now))
        self.assertFalse(live.reusable({"status": "success", "observedAt": "bad"}, now))


if __name__ == "__main__":
    unittest.main()
