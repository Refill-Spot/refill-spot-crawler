"""Pure extraction of explicitly marked DiningCode hours from rendered HTML."""
import re

from src.core.refill import in_review


def extract_hours_info(soup):
    result = {key: "" for key in ("open_hours", "open_hours_raw", "holiday", "break_time", "last_order")}
    values = {key: [] for key in result}
    def record(label, text):
        if not text:
            return
        entry = " ".join(part for part in (label, text) if part)
        values["open_hours_raw"].append(entry)
        if re.search(r"라스트\s*오더|주문\s*마감|Last\s*Order", text, re.I):
            key = "last_order"
        elif re.search(r"브레이크\s*타임|휴게\s*시간", text):
            key = "break_time"
        elif re.search(r"휴무|휴일", text):
            key = "holiday"
        elif re.search(r"\d{1,2}:\d{2}\s*[-~–～]\s*\d{1,2}:\d{2}", text):
            key = "open_hours"
        else:
            return
        values[key].append(entry)

    for section in soup.select("li.hour, .hour-info"):
        if in_review(section):
            continue
        if section.name == "li" and "hour" in section.get("class", []):
            today = section.select_one(".hour-main-grid > .open-desc")
            main = section.select_one(".hour-main-grid > #today-main-hours.today-main-hours")
            if main is not None and not in_review(main):
                label = today.get_text(" ", strip=True) if today is not None and not in_review(today) else ""
                record(label, main.get_text(" ", strip=True))
            dates = section.select(".hour-dates-column > .hour_date")
            items = section.select(".hour-times-column > .hour_time_item")
            for index, item in enumerate(items):
                if in_review(item):
                    continue
                # Parallel columns identify dates only when their cardinality agrees.
                date = dates[index] if len(dates) == len(items) else None
                label = date.get_text(" ", strip=True) if date is not None and not in_review(date) else ""
                for span in item.select(".hour_time"):
                    if not in_review(span):
                        record(label, span.get_text(" ", strip=True))
            continue
        date = section.select_one(".hour-date, .hour_date")
        label = date.get_text(" ", strip=True) if date else ""
        for item in section.select(".hour_time_item"):
            if in_review(item):
                continue
            text = item.get_text(" ", strip=True)
            if not text:
                continue
            record(label, text)
    return {key: "; ".join(dict.fromkeys(entries)) for key, entries in values.items()}
