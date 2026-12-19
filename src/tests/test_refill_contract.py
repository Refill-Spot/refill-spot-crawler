import json
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup
from jsonschema import Draft202012Validator, FormatChecker, ValidationError

from src.core.refill import crawler_fields, empty_evidence, extract_evidence, extract_menu_items
from src.core.rendered import extract_hours_info
from src.utils.data_migration import CONTRACT, build_export, export_file


URL = "https://example.org/fixture"
OBSERVED = "2026-01-01T00:00:00Z"


def menu(name, price="19000원"):
    return f"<p>메뉴정보</p><ul><li><p>{name}</p><p>{price}</p></li></ul>"


def extract(html):
    return extract_evidence(BeautifulSoup(html, "html.parser"), "fixture", URL, OBSERVED)


def current_menu(name, price="22,900", description=""):
    price_html = (f'<p class="restaurant-price">{price}<span class="won-unit">원</span></p>'
                  if price is not None else "")
    return ('<div class="menu-info-wrapper"><div class="first-line">'
            f'<p class="restaurant-menu-item"><span class="restaurant-menu">{name}</span></p>'
            f'{price_html}</div><div class="menu-description">{description}</div></div>')


CURRENT_HOURS = """
<li class="hour" onclick="toggleHour()">
  <div class="hour-main-grid">
    <span class="open-desc">오늘</span>
    <span id="today-main-hours" class="today-main-hours">영업시간: 11:00 - 21:30</span>
  </div>
  <div class="hour-dates-column">
    <span class="hour_date">10월26일(월)</span>
    <span class="hour_date">10월27일(화)</span>
  </div>
  <div class="hour-times-column">
    <div class="hour_time_item">
      <span class="hour_time">영업시간:11:00-21:30</span><br>
      <span class="hour_time">라스트오더:20:30</span><br>
      <span class="hour_time">브레이크타임:15:00-17:00</span>
    </div>
    <div class="hour_time_item"><span class="hour_time">정기휴무</span></div>
  </div>
</li>
"""


class CurrentMarkupTests(unittest.TestCase):
    def test_buffet_context_and_duplicate_live_menu_rows(self):
        categories = ('<a class="btxt category-0">고기뷔페</a>'
                      '<a class="btxt category-1">무한리필</a>')
        menus = "".join(current_menu(name, price) for name, price in (
            ("무한리필 1인(초등학교 4학년 이상)", "20900"),
            ("무한리필 초등학생(1~3학년)", "12000"),
            ("무한리필 미취학아동(36개월~미취학)", "9000"),
        ))
        soup = BeautifulSoup(categories + menus + menus, "html.parser")
        result = extract_evidence(soup, "rid0TqtTu10BY85", URL, OBSERVED)
        self.assertEqual(len(extract_menu_items(soup)), 3)
        self.assertEqual((result["status"], result["scope"]), ("confirmed", "buffet"))
        self.assertEqual(len(result["offerings"]), 3)
        self.assertEqual(len([e for e in result["evidence"] if e["kind"] == "menu"]), 3)
        for offering in result["offerings"]:
            self.assertIn("고기뷔페", offering["evidenceText"])
            self.assertIn(offering["evidenceText"], result["conditions"])
        self.assertFalse(any(e["kind"] == "mention" and "초등" in e["text"]
                             for e in result["evidence"]))

    def test_buffet_context_limits(self):
        category = '<a class="btxt category-0">뷔페</a>'
        for html, scope, status in (
            (category, "buffet", "needs_review"),
            (category + current_menu("자유이용"), "buffet", "needs_review"),
            (category + current_menu("무한리필", None), "buffet", "needs_review"),
            (category + current_menu("무한리필 종료"), "buffet", "ended"),
            (category + current_menu("무한리필 예정"), "buffet", "needs_review"),
            (current_menu("무한리필"), "unknown", "needs_review"),
        ):
            with self.subTest(html=html):
                result = extract(html)
                self.assertEqual((result["scope"], result["status"]), (scope, status))
                self.assertEqual(result["offerings"], [])
        result = extract(category + current_menu("반찬 무한리필"))
        self.assertEqual(result["offerings"][0]["scope"], "side_refill")
        self.assertNotIn("음식점 카테고리", result["offerings"][0]["evidenceText"])
        result = extract(category + current_menu("삼겹살 무한리필"))
        self.assertEqual(result["offerings"][0]["scope"], "main_meal")

    def test_only_top_listing_categories_resolve_scope(self):
        for category in (
            '<div class="review"><a class="btxt category-0">고기뷔페</a></div>',
            '<a class="category-0">고기뷔페</a>',
            '<a class="btxt">고기뷔페</a>',
            '<span class="btxt category-0">고기뷔페</span>',
            '<a class="btxt category-0">무한리필</a>',
            '<a class="btxt category-0">고기</a>',
        ):
            with self.subTest(category=category):
                result = extract(category + current_menu("무한리필"))
                self.assertEqual(result["status"], "needs_review")
                self.assertEqual(result["offerings"], [])
                evidence = [e for e in result["evidence"] if e["kind"] == "menu"]
                self.assertEqual(evidence[0]["scope"], "unknown")

    def test_description_identity_preserves_distinct_conditions_and_prices(self):
        category = '<a class="btxt category-0">고기뷔페</a>'
        menus = "".join(current_menu("무한리필", price, description)
                        for price, description in (
                            ("20900", "평일 1인"),
                            ("20900", "주말 2인 이상"),
                            ("22900", "주말 2인 이상"),
                        ))
        soup = BeautifulSoup(category + menus + menus, "html.parser")
        self.assertEqual(len(extract_menu_items(soup)), 3)
        result = extract_evidence(soup, "fixture", URL, OBSERVED)
        self.assertEqual(len(result["offerings"]), 3)
        for offering, description in zip(result["offerings"],
                                         ("평일 1인", "주말 2인 이상", "주말 2인 이상")):
            self.assertIn(description, offering["evidenceText"])
            self.assertIn(offering["evidenceText"], result["conditions"])
        result = extract(category + current_menu("무한리필", "20900", "주말 제공하지 않습니다"))
        self.assertEqual(result["status"], "ended")
        self.assertEqual(result["offerings"], [])

    def test_current_hours_parallel_columns_and_today(self):
        from src.core.crawler import DiningCodeCrawler
        soup = BeautifulSoup(CURRENT_HOURS, "html.parser")
        hours = extract_hours_info(soup)
        self.assertEqual(hours["open_hours"],
                         "오늘 영업시간: 11:00 - 21:30; 10월26일(월) 영업시간:11:00-21:30")
        self.assertEqual(hours["last_order"], "10월26일(월) 라스트오더:20:30")
        self.assertEqual(hours["break_time"], "10월26일(월) 브레이크타임:15:00-17:00")
        self.assertEqual(hours["holiday"], "10월27일(화) 정기휴무")
        self.assertEqual(len(hours["open_hours_raw"].split("; ")), 5)
        crawler = DiningCodeCrawler.__new__(DiningCodeCrawler)
        self.assertEqual(crawler._extract_hours_info(soup), hours)

    def test_current_hours_do_not_infer_missing_dates(self):
        html = CURRENT_HOURS.replace('<span class="hour_date">10월27일(화)</span>', "")
        hours = extract_hours_info(BeautifulSoup(html, "html.parser"))
        self.assertEqual(hours["last_order"], "라스트오더:20:30")
        self.assertEqual(hours["holiday"], "정기휴무")
        self.assertNotIn("10월26일", hours["open_hours_raw"])

    def test_current_hours_today_only(self):
        soup = BeautifulSoup(CURRENT_HOURS, "html.parser")
        soup.select_one(".hour-dates-column").decompose()
        soup.select_one(".hour-times-column").decompose()
        hours = extract_hours_info(soup)
        self.assertEqual(hours["open_hours"], "오늘 영업시간: 11:00 - 21:30")
        self.assertEqual(hours["open_hours_raw"], hours["open_hours"])
        self.assertEqual((hours["last_order"], hours["break_time"], hours["holiday"]), ("", "", ""))

    def test_current_hours_exclude_reviews_and_unmarked_text(self):
        for html in (
            '<div class="review">' + CURRENT_HOURS + '</div>',
            '<li class="hour" onclick="toggleHour()">영업시간:11:00-21:30</li>',
            '<div class="open-desc">오늘</div><p>영업시간:11:00-21:30</p>',
        ):
            with self.subTest(html=html):
                self.assertFalse(any(extract_hours_info(BeautifulSoup(html, "html.parser")).values()))

    def test_ordinary_current_menu_is_parsed_unknown(self):
        name = "월남쌈한우샤브(저녁/주말/공휴일)"
        html = current_menu(name) + '<div class="review">맛있어요 50,000원</div>'
        result = extract(html)
        self.assertEqual((result["parseStatus"], result["status"]), ("parsed", "unknown"))
        self.assertEqual(result["offerings"], [])
        self.assertEqual(extract_menu_items(BeautifulSoup(html, "html.parser")),
                         [{"name": name, "price": "22,900원", "price_numeric": 22900}])

    def test_current_eligibility_cases(self):
        for name, price, status in (
            ("셀프바", "1,000", "needs_review"),
            ("삼겹살 무한리필 종료", "19,000", "ended"),
            ("삼겹살 무한리필 제공하지 않습니다", "19,000", "ended"),
            ("삼겹살 무한리필", None, "needs_review"),
            ("삼겹살 무한리필", "19,000", "confirmed"),
        ):
            with self.subTest(name=name, price=price):
                html = current_menu(name, price)
                result = extract(html)
                self.assertEqual((result["parseStatus"], result["status"]), ("parsed", status))
                self.assertEqual(result["currentness"], "unverified")
                self.assertEqual((result["sourceId"], result["sourceUrl"], result["observedAt"]),
                                 ("fixture", URL, OBSERVED))
                if price is None:
                    item = extract_menu_items(BeautifulSoup(html, "html.parser"))[0]
                    self.assertIsNone(item["price"])
                    self.assertIsNone(item["price_numeric"])
                if status != "confirmed":
                    self.assertEqual(result["offerings"], [])

    def test_mixed_rows_and_reviews_remain_separate(self):
        html = (current_menu("냉면", "6,000") + current_menu("삼겹살 무한리필 2인 이상 90분")
                + '<div class="review">' + current_menu("소고기 무한리필", "1,000") + '</div>')
        result = extract(html)
        self.assertEqual(result["status"], "confirmed")
        self.assertEqual([row["name"] for row in result["offerings"]],
                         ["삼겹살 무한리필 2인 이상 90분"])
        self.assertEqual(len(extract_menu_items(BeautifulSoup(html, "html.parser"))), 2)
        review = extract('<div class="review">' + current_menu("삼겹살 무한리필") + '</div>')
        self.assertEqual(review["status"], "needs_review")
        self.assertEqual(review["offerings"], [])

    def test_malformed_current_row_does_not_confirm(self):
        result = extract(current_menu("삼겹살 무한리필") + '<div class="menu-info-wrapper">broken</div>')
        self.assertEqual((result["parseStatus"], result["status"]), ("parse_error", "needs_review"))
        self.assertEqual(result["offerings"], [])

    def test_hours_use_only_explicit_current_structure(self):
        for date_class in ("hour-date", "hour_date"):
            html = (f'<div class="hour-info"><span class="{date_class}">월요일</span>'
                    '<div class="hour_time_item">영업시간 11:00 - 22:00</div>'
                    '<div class="hour_time_item">브레이크타임 15:00 - 17:00</div>'
                    '<div class="hour_time_item">라스트오더 21:00</div></div>'
                    '<div class="hour-info"><span class="hour-date">화요일</span>'
                    '<div class="hour_time_item">정기휴무</div></div>'
                    '<div class="review"><div class="hour-info">'
                    '<div class="hour_time_item">00:00 - 23:59</div></div></div>')
            soup = BeautifulSoup(html, "html.parser")
            hours = extract_hours_info(soup)
            self.assertEqual(hours["open_hours"], "월요일 영업시간 11:00 - 22:00")
            self.assertEqual(hours["break_time"], "월요일 브레이크타임 15:00 - 17:00")
            self.assertEqual(hours["last_order"], "월요일 라스트오더 21:00")
            self.assertEqual(hours["holiday"], "화요일 정기휴무")
            from src.core.crawler import DiningCodeCrawler
            crawler = DiningCodeCrawler.__new__(DiningCodeCrawler)
            self.assertEqual(crawler._extract_hours_info(soup), hours)
        self.assertFalse(any(extract_hours_info(BeautifulSoup(
            '<p>영업시간 00:00 - 23:59</p>', "html.parser")).values()))

    def test_production_and_stdin_probe_share_parser_without_initialization(self):
        from src.core.crawler import DiningCodeCrawler
        html = current_menu("냉면", "6,000") + current_menu("삼겹살 무한리필") + CURRENT_HOURS
        soup = BeautifulSoup(html, "html.parser")
        crawler = DiningCodeCrawler.__new__(DiningCodeCrawler)
        with patch.object(crawler, "_extract_signature_menu", return_value=[]), patch.object(
                crawler, "_extract_menu_keywords", return_value=[]):
            items = crawler._extract_menu_info(soup)["menu_items"]
        self.assertEqual(crawler._extract_price_info(soup)["price_details"], ["6,000원", "22,900원"])
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as directory:
            run = subprocess.run(
                [sys.executable, str(root / "scripts/probe_rendered_store.py"),
                 "--source-id", "fixture", "--source-url", URL],
                input=html.encode("utf-8"), capture_output=True, cwd=directory, check=True)
            self.assertEqual(list(Path(directory).iterdir()), [])
        output = json.loads(run.stdout)
        self.assertEqual(output["hours"], extract_hours_info(soup))
        self.assertEqual(output["menuRows"], items)
        self.assertEqual(output["counts"], {"menuRows": 2, "refillOfferings": 1})
        self.assertEqual(output["eligibility"]["status"], "confirmed")
        self.assertEqual(output["eligibility"]["currentness"], "unverified")
        self.assertNotIn("<div", run.stdout.decode("utf-8"))
        self.assertEqual(run.stderr, b"")


class EligibilityTests(unittest.TestCase):
    def test_confirmed_scope_ignores_unconfirmed_evidence(self):
        categories = '<a class="btxt category-0">고기뷔페</a>'
        menus = "".join(current_menu(name, price) for name, price in (
            ("무한리필 성인", "20900"),
            ("무한리필 초등학생", "12000"),
            ("무한리필 미취학아동", "9000"),
        ))
        for unrelated, kind in (
            ('<div class="review">반찬 무한리필</div>', "review"),
            ('<p>반찬 무한리필</p>', "mention"),
            (current_menu("반찬 무한리필 예정"), "menu"),
        ):
            with self.subTest(kind=kind):
                result = extract(categories + menus + unrelated)
                self.assertEqual((result["status"], result["scope"]), ("confirmed", "buffet"))
                self.assertEqual(len(result["offerings"]), 3)
                self.assertTrue(crawler_fields(result)["is_confirmed_refill"])
                self.assertTrue(any(
                    item["kind"] == kind and item["scope"] == "side_refill"
                    and item["status"] == "needs_review" for item in result["evidence"]
                ))

    def test_mixed_confirmed_scopes_remain_unknown(self):
        for names in (
            ("삼겹살 무한리필", "반찬 무한리필"),
            ("한식 뷔페", "반찬 무한리필"),
            ("한식 뷔페", "삼겹살 무한리필"),
        ):
            for ordered in (names, names[::-1]):
                with self.subTest(names=ordered):
                    result = extract("".join(current_menu(name) for name in ordered))
                    self.assertEqual((result["status"], result["scope"]), ("confirmed", "unknown"))
                    self.assertEqual(len(result["offerings"]), 2)
                    self.assertFalse(crawler_fields(result)["is_confirmed_refill"])

    def test_unconfirmed_mixed_scope_remains_conservative(self):
        html = (current_menu("한식 뷔페")
                + '<div class="review">반찬 무한리필</div>')
        for markup, source_id in (
            (html, None),
            (html + '<div class="menu-info-wrapper">broken</div>', "fixture"),
            (html + '<p>무한리필 종료</p>', "fixture"),
            (current_menu("한식 뷔페 예정")
             + '<div class="review">반찬 무한리필</div>', "fixture"),
        ):
            with self.subTest(markup=markup, source_id=source_id):
                result = extract_evidence(
                    BeautifulSoup(markup, "html.parser"), source_id, URL, OBSERVED)
                self.assertIn(result["status"], ("needs_review", "ended"))
                self.assertEqual(result["scope"], "unknown")
                self.assertEqual(result["offerings"], [])
                self.assertFalse(crawler_fields(result)["is_confirmed_refill"])

    def test_explicit_main_meal_preserves_conditions(self):
        result = extract(menu("삼겹살 무한리필 평일 2인 이상 90분"))
        self.assertEqual((result["status"], result["scope"]), ("confirmed", "main_meal"))
        self.assertIn("2인 이상 90분", result["conditions"][0])
        self.assertEqual(result["sourceUrl"], URL)
        self.assertEqual(result["observedAt"], OBSERVED)
        self.assertEqual(result["currentness"], "unverified")

    def test_side_and_ambiguous_cases(self):
        for name, status, scope in [
            ("셀프바", "needs_review", "side_refill"),
            ("반찬 무한리필", "confirmed", "side_refill"),
            ("고기 정식 반찬 무한리필", "confirmed", "side_refill"),
            ("무제한", "needs_review", "unknown"),
            ("한식 뷔페", "confirmed", "buffet"),
            ("삼겹살 무한리필 예정", "needs_review", "main_meal"),
            ("2024년 삼겹살 무한리필 행사", "needs_review", "main_meal"),
        ]:
            with self.subTest(name=name):
                result = extract(menu(name))
                self.assertEqual((result["status"], result["scope"]), (status, scope))
                if scope == "side_refill":
                    self.assertFalse(crawler_fields(result)["is_confirmed_refill"])

    def test_review_never_confirms_even_with_menu_markup(self):
        for content in ("삼겹살 무한리필 최고", menu("삼겹살 무한리필")):
            result = extract(f'<div class="review">{content}</div>')
            self.assertEqual(result["status"], "needs_review")
            self.assertEqual(result["offerings"], [])

    def test_bare_mentions_never_confirm(self):
        for text in ("뷔페", "고기 무한리필", "셀프바"):
            self.assertEqual(extract(f"<div>{text}</div>")["status"], "needs_review")

    def test_negative_overrides_positive(self):
        for text in ("무한리필 종료", "무한리필 중단", "무한리필 아닙니다", "무한리필 제공하지 않습니다", "무한리필 안함", "무한리필 X"):
            result = extract(menu("삼겹살 무한리필") + f"<p>{text}</p>")
            self.assertEqual(result["status"], "ended")
            self.assertEqual(result["offerings"], [])
            self.assertIn(text, result["conditions"])

    def test_review_negative_is_not_ended_notice(self):
        self.assertEqual(extract('<div class="review">무한리필 종료</div>')["status"], "needs_review")

    def test_separate_conditions_and_ended_partial_parse(self):
        result = extract(menu("삼겹살 무한리필") + "<p>이용시간 90분, 2인 이상 주문</p>")
        self.assertIn("이용시간 90분, 2인 이상 주문", result["conditions"])
        result = extract('<p>메뉴정보</p><ul><li>broken</li></ul><p>무한리필 종료</p>')
        self.assertEqual((result["status"], result["parseStatus"]), ("ended", "parse_error"))

    def test_ordinary_menu_missing_section_and_parse_failure_differ(self):
        ordinary = extract(menu("냉면", "6000원"))
        missing = extract("<p>일반 식당</p>")
        failed = extract_evidence(None, "fixture", URL, OBSERVED)
        for result in (ordinary, missing, failed):
            self.assertEqual(result["status"], "unknown")
        self.assertEqual([r["parseStatus"] for r in (ordinary, missing, failed)],
                         ["parsed", "missing_section", "parse_error"])

    def test_partial_parse_does_not_confirm(self):
        result = extract('<p>메뉴정보</p><ul><li><p>고기 무한리필</p><p>19000원</p></li><li>broken</li></ul>')
        self.assertEqual(result["parseStatus"], "parse_error")
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(result["offerings"], [])

    def test_missing_provenance_and_price_do_not_confirm(self):
        result = extract_evidence(BeautifulSoup(menu("삼겹살 무한리필"), "html.parser"))
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(extract(menu("삼겹살 무한리필", "변동"))["status"], "needs_review")

    def test_crawler_menu_rows_not_all_refill(self):
        from src.core.crawler import DiningCodeCrawler
        crawler = DiningCodeCrawler.__new__(DiningCodeCrawler)
        soup = BeautifulSoup(menu("냉면", "6000원"), "html.parser")
        with patch.object(crawler, "_extract_signature_menu", return_value=[]), patch.object(crawler, "_extract_menu_keywords", return_value=[]):
            result = crawler._extract_menu_info(soup)
        self.assertEqual(result["refill_menu_items"], [])
        self.assertEqual(result["menu_items"][0]["name"], "냉면")
        self.assertEqual(crawler._extract_refill_info(soup, "fixture", URL, OBSERVED)["refill_items"], [])

    def test_failed_detail_request_clears_stale_eligibility(self):
        from src.core.crawler import DiningCodeCrawler
        crawler = DiningCodeCrawler.__new__(DiningCodeCrawler)
        crawler.driver = Mock()
        crawler.driver.get.side_effect = RuntimeError("Offline fixture failure")
        result = crawler._extract_store_detail({
            "name": "Fixture", "diningcode_place_id": "fixture",
            "refill_evidence": extract(menu("삼겹살 무한리필")),
            "is_confirmed_refill": True,
        })
        self.assertFalse(result["is_confirmed_refill"])
        self.assertEqual(result["refill_evidence"]["parseStatus"], "parse_error")
        self.assertEqual(result["refill_evidence"]["sourceId"], "fixture")
        self.assertIsNone(result["refill_evidence"]["observedAt"])
        self.assertEqual(result["refill_evidence"]["offerings"], [])


class ExportTests(unittest.TestCase):
    def row(self):
        return {"name": "Fixture", "diningcode_place_id": "fixture",
                "refill_evidence": extract(menu("삼겹살 무한리필")),
                "menu_items": [{"name": "냉면", "price": "6000원"}],
                "price": "19000원", "open_hours": "11:00-22:00",
                "break_time": "15:00-17:00", "last_order": "21:00", "holiday": "월요일"}

    def test_roundtrip_retains_evidence_and_general_information(self):
        row = self.row()
        row["refill_evidence"] = json.dumps(row["refill_evidence"], ensure_ascii=False)
        row["menu_items"] = json.dumps(row["menu_items"], ensure_ascii=False)
        result = build_export([row])["stores"][0]
        self.assertEqual(result["eligibility"], json.loads(row["refill_evidence"]))
        self.assertEqual(result["menuItems"][0]["name"], "냉면")
        self.assertNotIn("냉면", [item["name"] for item in result["eligibility"]["offerings"]])
        self.assertEqual((result["price"], result["openHours"], result["breakTime"], result["lastOrder"], result["holiday"]),
                         ("19000원", "11:00-22:00", "15:00-17:00", "21:00", "월요일"))

    def test_legacy_booleans_and_menus_cannot_create_offerings(self):
        row = self.row()
        del row["refill_evidence"]
        row.update(is_confirmed_refill=True, refill_items=["고기"], updated_at=OBSERVED)
        result = build_export([row])["stores"][0]["eligibility"]
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["parseStatus"], "legacy_unverified")
        self.assertIsNone(result["observedAt"])
        self.assertIsNone(result["sourceUrl"])
        self.assertEqual(result["offerings"], [])

    def test_invalid_evidence_is_rejected(self):
        for key, value in (("status", "maybe"), ("observedAt", "yesterday"), ("sourceUrl", "file:///private"), ("sourceId", "wrong")):
            row = self.row()
            row["refill_evidence"][key] = value
            with self.subTest(key=key), self.assertRaises((ValueError, ValidationError)):
                build_export([row])

    def test_duplicate_identity_and_unbacked_offerings_rejected(self):
        with self.assertRaises(ValueError):
            build_export([self.row(), self.row()])
        row = self.row()
        row["refill_evidence"]["offerings"][0]["evidenceText"] = "fabricated"
        with self.assertRaises(ValueError):
            build_export([row])

    def test_schema_examples_validate(self):
        schema = json.loads(CONTRACT.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema, format_checker=FormatChecker())
        for example in schema["examples"]:
            validator.validate(example)

    def test_cli_and_exclusive_output(self):
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory) / "input.json", Path(directory) / "staging.json"
            source.write_text(json.dumps([self.row()], ensure_ascii=False), encoding="utf-8")
            process = subprocess.run([sys.executable, "-m", "src.utils.data_migration", "--input", str(source), "--output", str(target)], capture_output=True, text=True)
            self.assertEqual(process.returncode, 0, process.stderr)
            before = target.read_bytes()
            self.assertEqual(json.loads(before)["schemaVersion"], 1)
            with self.assertRaises(FileExistsError):
                export_file(source, target)
            self.assertEqual(target.read_bytes(), before)

    def test_invalid_input_does_not_create_output(self):
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory) / "input.json", Path(directory) / "staging.json"
            source.write_text('{"not": "an array"}', encoding="utf-8")
            with self.assertRaises(ValueError):
                export_file(source, target)
            self.assertFalse(target.exists())

    def test_database_parameters_preserve_envelope_and_clear_stale_confirmation(self):
        from src.core.database import DatabaseManager
        manager = DatabaseManager.__new__(DatabaseManager)
        cursor = Mock()
        cursor.fetchone.return_value = (7,)
        manager.pg_conn = Mock()
        manager.pg_conn.cursor.return_value = cursor
        row = self.row()
        row["refill_evidence"] = extract("<p>무한리필 종료</p>")
        row["is_confirmed_refill"] = True
        self.assertEqual(manager.insert_stores_batch([row]), [7])
        sql, values = cursor.execute.call_args.args
        self.assertEqual(sql.count("%s"), len(values))
        self.assertIn("refill_evidence = CASE", sql)
        self.assertIn("THEN stores.refill_evidence ELSE EXCLUDED.refill_evidence END", sql)
        self.assertEqual(json.loads(values[-1]), row["refill_evidence"])
        self.assertFalse(values[-2])
        self.assertEqual(build_export([dict(row, refill_evidence=json.loads(values[-1]))])["stores"][0]["eligibility"]["status"], "ended")


class DatabaseUpsertTests(unittest.TestCase):
    refill_columns = (
        "refill_evidence", "refill_items", "refill_type",
        "refill_conditions", "is_confirmed_refill",
    )

    def setUp(self):
        from src.core.database import DatabaseManager
        connection = patch("src.core.database.psycopg2.connect",
                           side_effect=AssertionError("Real DB access forbidden"))
        self.connect = connection.start()
        self.addCleanup(connection.stop)
        self.manager = DatabaseManager.__new__(DatabaseManager)
        self.manager.pg_conn = Mock()
        self.cursor = self.manager.pg_conn.cursor.return_value
        self.cursor.fetchone.return_value = (7,)

    def upsert(self, row):
        self.cursor.reset_mock()
        before = json.dumps(row, sort_keys=True)
        self.assertEqual(self.manager.insert_stores_batch([row]), [7])
        self.assertEqual(json.dumps(row, sort_keys=True), before)
        self.cursor.execute.assert_called_once()
        self.cursor.close.assert_called_once()
        self.connect.assert_not_called()
        sql, values = self.cursor.execute.call_args.args
        self.assertEqual(sql.count("%s"), len(values))
        columns = re.search(r"INSERT INTO stores \((.*?)\) VALUES", sql, re.S)[1]
        params = dict(zip((column.strip() for column in columns.split(",")), values))
        return " ".join(sql.split()), params

    def assert_refill_guards(self, sql):
        # Check the emitted SQL, not a Python reimplementation of the merge.
        predicate = (
            "WHEN EXCLUDED.refill_evidence->>'parseStatus' IN "
            "('parse_error', 'missing_section', 'legacy_unverified') "
            "AND NOT ( COALESCE(EXCLUDED.refill_evidence->>'status' = 'ended', FALSE) "
            "AND EXISTS ( SELECT 1 FROM "
            "jsonb_array_elements(EXCLUDED.refill_evidence->'evidence') AS item "
            "WHERE item->>'status' = 'ended' AND item->>'kind' <> 'review' "
            "AND NULLIF(BTRIM(item->>'text'), '') IS NOT NULL ) )"
        )
        for column in self.refill_columns:
            self.assertIn(
                f"{column} = CASE {predicate} "
                f"THEN stores.{column} ELSE EXCLUDED.{column} END", sql
            )

    def assert_refill_params(self, params, evidence):
        self.assertEqual(json.loads(params["refill_evidence"]), evidence)
        expected = crawler_fields(evidence)
        for column in self.refill_columns[1:]:
            self.assertEqual(params[column], expected[column])

    def test_failed_and_legacy_extraction_guard_all_five_columns(self):
        for parse_status in ("parse_error", "missing_section", "legacy_unverified"):
            with self.subTest(parse_status=parse_status):
                evidence = empty_evidence("fixture", URL, OBSERVED, parse_status)
                sql, params = self.upsert({
                    "name": "Fixture", "diningcode_place_id": "fixture",
                    "refill_evidence": evidence, "is_confirmed_refill": True,
                    "refill_items": ["stale incoming item"],
                })
                self.assert_refill_guards(sql)
                self.assert_refill_params(params, evidence)
        sql, params = self.upsert({"name": "Legacy", "diningcode_place_id": "fixture"})
        self.assert_refill_guards(sql)
        self.assertEqual(json.loads(params["refill_evidence"])["parseStatus"], "legacy_unverified")
        self.assertFalse(params["is_confirmed_refill"])

    def test_ended_exception_requires_non_review_nonempty_ended_evidence(self):
        for parse_status in ("parse_error", "missing_section", "legacy_unverified"):
            for kind, status, text in (
                ("mention", "ended", "무한리필 종료"),
                ("menu", "ended", "삼겹살 무한리필 종료"),
                ("review", "ended", "무한리필 종료"),
                ("mention", "needs_review", "무한리필"),
                ("mention", "ended", "   "),
                ("mention", "ended", None),
            ):
                with self.subTest(parse_status=parse_status, kind=kind, status=status, text=text):
                    evidence = empty_evidence("fixture", URL, OBSERVED, parse_status)
                    evidence["status"] = "ended"
                    evidence["evidence"] = [
                        {"kind": kind, "status": status, "text": text, "scope": "unknown"}
                    ]
                    sql, params = self.upsert({"refill_evidence": evidence})
                    self.assert_refill_guards(sql)
                    self.assert_refill_params(params, evidence)
            evidence["evidence"] = []
            sql, params = self.upsert({"refill_evidence": evidence})
            self.assert_refill_guards(sql)
            self.assert_refill_params(params, evidence)

    def test_parsed_needs_review_and_confirmed_values_reach_update_branch(self):
        for html, status in (
            (menu("셀프바"), "needs_review"),
            (menu("삼겹살 무한리필"), "confirmed"),
            (menu("냉면"), "unknown"),
            (menu("삼겹살 무한리필 종료"), "ended"),
        ):
            with self.subTest(status=status):
                evidence = extract(html)
                self.assertEqual((evidence["parseStatus"], evidence["status"]), ("parsed", status))
                sql, params = self.upsert({"refill_evidence": evidence})
                self.assert_refill_guards(sql)
                self.assert_refill_params(params, evidence)

    def test_empty_or_absent_menu_and_hours_preserve_existing_values(self):
        text_columns = ("open_hours", "open_hours_raw", "price", "break_time", "last_order", "holiday")
        array_columns = ("menu_categories", "signature_menu", "price_details")
        for mode in ("absent", "null", "empty", "populated"):
            with self.subTest(mode=mode):
                row = {"refill_evidence": empty_evidence(parse_status="parse_error")}
                if mode != "absent":
                    row.update({column: None if mode == "null" else
                                "fixture value" if mode == "populated" else ""
                                for column in text_columns})
                    row.update({column: None if mode == "null" else
                                ["fixture value"] if mode == "populated" else []
                                for column in array_columns})
                    row["menu_items"] = ([{"name": "냉면", "price": "6000원"}]
                                         if mode == "populated" else None if mode == "null" else [])
                sql, params = self.upsert(row)
                for column in text_columns + array_columns + ("menu_items",):
                    empty = ("'[]'::jsonb" if column == "menu_items" else
                             "'{}'::text[]" if column in array_columns else "''")
                    self.assertIn(
                        f"{column} = COALESCE(NULLIF(EXCLUDED.{column}, {empty}), stores.{column})",
                        sql,
                    )
                    if mode == "populated":
                        actual = json.loads(params[column]) if column == "menu_items" else params[column]
                        self.assertEqual(actual, row[column])
                    else:
                        self.assertIn(params[column], (None, "", []))


if __name__ == "__main__":
    unittest.main()
