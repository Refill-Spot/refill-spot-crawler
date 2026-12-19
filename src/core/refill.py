"""Offline eligibility evidence. Confirmation describes a listing, not current availability."""
import re

KEYWORD = re.compile(r"무한\s*리필|무제한|셀프바|뷔페")
UNLIMITED = re.compile(r"무한\s*리필|무제한")
SIDE = re.compile(r"반찬|공기밥|음료|셀프바|샐러드바|사이드")
MAIN = re.compile(r"고기|삼겹살|소고기|돼지|갈비|초밥|스시|샤브|해산물|족발|보쌈|닭|피자|떡볶이")
NEGATIVE = re.compile(r"종료|중단|폐지|미제공|불가|안\s*(?:합니다|됩니다|해요|함|해)|아닙니다|아님|아니|하지\s*않|없습니다|없음|더\s*이상|(?:무한\s*리필|무제한)\s*[xX×]")
UNCERTAIN = re.compile(r"예정|준비중|한정|이벤트|행사|과거|예전|작년|리뷰|후기|방문|블로그|\d{4}년|\d{4}[-./]\d")
REVIEW = re.compile(r"review|comment|blog|후기|리뷰", re.I)
CONDITION = re.compile(r"이용\s*시간|시간\s*제한|\d+\s*인\s*(?:이상|부터)|추가\s*요금|주문\s*필수")


def empty_evidence(source_id=None, source_url=None, observed_at=None, parse_status="missing_section"):
    return {
        "sourceId": source_id, "sourceUrl": source_url, "observedAt": observed_at,
        "status": "unknown", "scope": "unknown", "parseStatus": parse_status,
        "currentness": "unverified", "evidence": [], "conditions": [], "offerings": [],
    }


def scope_of(text):
    # Mixed side/main clauses are deliberately not promoted to main-meal eligibility.
    if SIDE.search(text):
        return "side_refill"
    if "뷔페" in text:
        return "buffet"
    if MAIN.search(text) and UNLIMITED.search(text):
        return "main_meal"
    return "unknown"


def in_review(node):
    return any(REVIEW.search(" ".join(parent.get("class", [])) + " " + parent.get("id", ""))
               for parent in [node, *node.parents] if hasattr(parent, "get"))


def parse_menu_rows(soup):
    """Return structured listing rows and parse status, never review-derived menus."""
    if soup is None:
        return [], "parse_error"
    rows = []
    status = "missing_section"
    current = [node for node in soup.select("div.menu-info-wrapper") if not in_review(node)]
    for row in current:
        status = "parsed" if status != "parse_error" else status
        name = row.select_one("div.first-line > p.restaurant-menu-item > span.restaurant-menu")
        price = row.select_one("div.first-line > p.restaurant-price")
        if name is None or not name.get_text(strip=True):
            status = "parse_error"
            continue
        rows.append(_menu_row(row, name, price))
    # The heading-based layout remains an explicitly supported listing structure.
    if not current:
        for header in soup.find_all("p"):
            if header.get_text(strip=True) != "메뉴정보" or in_review(header):
                continue
            listing = header.find_next_sibling("ul")
            if listing is None:
                continue
            if status != "parse_error":
                status = "parsed"
            for row in listing.find_all("li", recursive=False):
                if in_review(row):
                    continue
                parts = row.find_all("p")
                if len(parts) < 2 or not parts[0].get_text(strip=True):
                    status = "parse_error"
                    continue
                rows.append(_menu_row(row, parts[0], parts[1]))
    unique = {}
    for row in rows:
        identity = (row["name"], row["price"], row["description"])
        if identity in unique:
            unique[identity]["nodes"].append(row["node"])
        else:
            row["nodes"] = [row["node"]]
            unique[identity] = row
    return list(unique.values()), status


def _menu_row(node, name, price):
    price_text = price.get_text("", strip=True) if price is not None else None
    match = re.fullmatch(r"([\d,]+)\s*원", price_text or "")
    return {
        "node": node,
        "name": name.get_text(" ", strip=True),
        "price": price_text or None,
        "price_numeric": int(match.group(1).replace(",", "")) if match else None,
        "description": " ".join(part.get_text(" ", strip=True)
                                for part in node.select(".menu-description")),
        "text": node.get_text(" ", strip=True),
    }


def extract_menu_items(soup):
    rows, _ = parse_menu_rows(soup)
    return [{key: row[key] for key in ("name", "price", "price_numeric")} for row in rows]


def extract_evidence(soup, source_id=None, source_url=None, observed_at=None):
    result = empty_evidence(source_id, source_url, observed_at)
    try:
        if soup is None:
            raise ValueError("Missing parsed page")
        rows, result["parseStatus"] = parse_menu_rows(soup)
        menu_rows = [node for row in rows for node in row["nodes"]]
        buffet_categories = list(dict.fromkeys(
            node.get_text(" ", strip=True)
            for node in soup.select('a.btxt[class*="category-"]')
            if not in_review(node)
            and any(cls.startswith("category-") for cls in node.get("class", []))
            and node.get_text(" ", strip=True) in ("고기뷔페", "뷔페")
        ))
        candidates = []
        for row in rows:
            name, price, text = row["name"], row["price"], row["text"]
            if KEYWORD.search(text):
                candidates.append((text, "menu", name, price))
        # Non-menu mentions are retained as untrusted evidence, never positive confirmation.
        for node in soup.find_all(string=KEYWORD):
            if node.parent.name in ("script", "style") or any(row in node.parents for row in menu_rows):
                continue
            text = node.parent.get_text(" ", strip=True)
            kind = "review" if in_review(node.parent) else "mention"
            candidate = (text, kind, None, None)
            if candidate not in candidates:
                candidates.append(candidate)
        for text, kind, name, price in candidates:
            scope = scope_of(text)
            if (kind == "menu" and scope == "unknown" and buffet_categories
                    and UNLIMITED.search(text) and re.search(r"\d", price or "")):
                scope = "buffet"
                text = f'{text} [음식점 카테고리: {", ".join(buffet_categories)}]'
            negative = bool(NEGATIVE.search(text))
            explicit = kind == "menu" and scope != "unknown" and (
                UNLIMITED.search(text) or scope == "buffet"
            ) and bool(re.search(r"\d", price or ""))
            status = "ended" if negative and kind != "review" else "needs_review"
            if not negative and explicit and not UNCERTAIN.search(text):
                status = "confirmed"
            result["evidence"].append({"text": text, "kind": kind, "status": status, "scope": scope})
            # Preserve complete qualifying row, including time, person and surcharge restrictions.
            result["conditions"].append(text)
            if status == "confirmed":
                result["offerings"].append({"name": name, "price": price, "scope": scope, "evidenceText": text})
        for node in soup.find_all(string=CONDITION):
            if node.parent.name not in ("script", "style") and not in_review(node.parent):
                text = node.parent.get_text(" ", strip=True)
                if text not in result["conditions"]:
                    result["conditions"].append(text)
        evidence = result["evidence"]
        if any(item["status"] == "ended" for item in evidence):
            result["status"] = "ended"
            result["offerings"] = []
        elif result["offerings"]:
            result["status"] = "confirmed"
        elif evidence:
            result["status"] = "needs_review"
        if result["parseStatus"] == "parse_error":
            if result["status"] != "ended":
                result["status"] = "needs_review" if evidence else "unknown"
            result["offerings"] = []
        if result["status"] == "confirmed" and not all((source_id, source_url, observed_at)):
            result["status"] = "needs_review"
            result["offerings"] = []
        # Only confirmed offerings define confirmed scope; unrelated evidence stays untrusted.
        scope_items = result["offerings"] if result["status"] == "confirmed" else evidence
        scopes = {item["scope"] for item in scope_items if item["scope"] != "unknown"}
        result["scope"] = next(iter(scopes)) if len(scopes) == 1 else "unknown"
    except (AttributeError, TypeError, ValueError):
        result = empty_evidence(source_id, source_url, observed_at, "parse_error")
    return result


def crawler_fields(evidence):
    offerings = evidence["offerings"]
    return {
        "refill_evidence": evidence,
        "refill_items": [item["name"] for item in offerings],
        "refill_menu_items": offerings,
        "refill_menu_summary": offerings,
        "refill_type": evidence["scope"],
        "refill_conditions": "; ".join(evidence["conditions"]),
        "is_confirmed_refill": evidence["status"] == "confirmed" and evidence["scope"] in ("main_meal", "buffet"),
    }
