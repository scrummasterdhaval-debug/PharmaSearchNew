"""A nightly check of the stored products, source by source.

Customers found the problems first: a manufacturer missing or written twice,
an "Open Product" link that opened raw JSON, the same product listed twice.
This looks for those patterns in every stored row, scores each source, keeps
the report, and says what got worse since the last one -- by email too, when
an address is set in PHARMASEARCH_QUALITY_EMAIL.

It cannot tell that a name is factually wrong; it finds the shapes wrong
names take: blank, an address instead of a company, a country, the product's
own name, a sentence.

    python tools/quality_check.py          # run, store, email what got worse
"""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from core.logging_config import get_logger
from repository import get_connection, initialize_database
from services.data_repairs import DUPLICATE_IDENTITY, merge_identical_rows

logger = get_logger(__name__)

EXAMPLES_PER_CHECK = 5
# A rate that rose by this many points, over at least this many rows, is news.
REGRESSION_POINTS = 10.0
REGRESSION_MIN_ROWS = 20
KEY_FIELDS = ("product", "strength", "dosage_form", "registration_number", "status")

CHECKS = {
    "manufacturer_missing": "No manufacturer and no licence holder to show",
    "manufacturer_holder_only": "Only the licence holder shown as manufacturer",
    "manufacturer_suspicious": "Manufacturer looks wrong (an address, a country, the product name, a sentence)",
    "unreadable_link": "Open Product missing or opens raw data",
    "duplicate_rows": "Same product listed more than once",
    "missing_key_fields": "Strength, dosage form, registration number or status empty",
}
# What the score is made of: what a customer sees as broken. Holder-only is
# reported but not scored -- most registers publish no manufacturer at all.
SCORED = ("manufacturer_missing", "manufacturer_suspicious", "unreadable_link", "duplicate_rows", "missing_key_fields")


def _text(value: object) -> str:
    return " ".join(str(value or "").split()).strip()


def _countries() -> set[str]:
    from services.search_pipeline import GLOBAL_COUNTRIES

    return {country.lower() for country in GLOBAL_COUNTRIES}


def manufacturer_problem(row: dict[str, Any], countries: set[str] | None = None) -> str:
    """Which manufacturer check a row fails, or "" when it shows a plausible maker."""
    from services.vendor_display import STREET_WORDS, clean_manufacturer

    raw = _text(row.get("manufacturer_name"))
    company = _text(row.get("company"))
    if not raw:
        return "manufacturer_holder_only" if company else "manufacturer_missing"
    shown = clean_manufacturer(raw)
    if not shown:
        return "manufacturer_suspicious"
    countries = countries if countries is not None else _countries()
    for name in (part.strip() for part in shown.split(";")):
        lowered = name.lower()
        if (
            lowered in countries
            or lowered == _text(row.get("product")).lower()
            or len(name) > 120
            or "@" in name
            or "http" in lowered
            or not re.search(r"[A-Za-z]{2}", name)
            # An address the name cleanup did not recognise.
            or (re.search(r"\d", name) and STREET_WORDS.search(name))
        ):
            return "manufacturer_suspicious"
    return ""


def link_problem(row: dict[str, Any]) -> bool:
    """An Open Product a customer cannot read: none, or raw data once made readable."""
    from services.readable_links import is_raw_data_link, readable_product_link

    url = _text(row.get("product_url")) or _text(row.get("source_url"))
    return not url or is_raw_data_link(readable_product_link(url, row))


def _example(row: dict[str, Any], value: str = "") -> dict[str, str]:
    return {
        "id": str(row.get("id") or ""),
        "substance": _text(row.get("substance")),
        "product": _text(row.get("product")),
        "company": _text(row.get("company")),
        "country": _text(row.get("country")),
        "value": value[:200],
    }


def check_rows(rows: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per source: rows, each check's count and up to five example rows."""
    countries = _countries()
    sources: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"rows": 0, "counts": defaultdict(int), "examples": defaultdict(list), "missing_by_field": defaultdict(int)}
    )
    seen: dict[str, set[tuple[str, ...]]] = defaultdict(set)

    def hit(entry: dict[str, Any], check: str, row: dict[str, Any], value: str = "") -> None:
        entry["counts"][check] += 1
        if len(entry["examples"][check]) < EXAMPLES_PER_CHECK:
            entry["examples"][check].append(_example(row, value))

    for row in rows:
        source = _text(row.get("source")) or "(no source)"
        entry = sources[source]
        entry["rows"] += 1

        problem = manufacturer_problem(row, countries)
        if problem:
            hit(entry, problem, row, _text(row.get("manufacturer_name")) or _text(row.get("company")))
        if link_problem(row):
            hit(entry, "unreadable_link", row, _text(row.get("product_url")) or _text(row.get("source_url")))
        key = tuple(_text(row.get(field)).lower() for field in DUPLICATE_IDENTITY)
        if key in seen[source]:
            hit(entry, "duplicate_rows", row, _text(row.get("registration_number")))
        else:
            seen[source].add(key)
        missing = [field for field in KEY_FIELDS if not _text(row.get(field))]
        for field in missing:
            entry["missing_by_field"][field] += 1
        if any(field != "product" for field in missing):
            hit(entry, "missing_key_fields", row, ", ".join(missing))
    return sources


def _score(rows: int, counts: dict[str, int]) -> int:
    if not rows:
        return 100
    rates = [min(1.0, counts.get(check, 0) / rows) for check in SCORED]
    return round(100 * (1 - sum(rates) / len(rates)))


def source_health(now: datetime | None = None) -> list[dict[str, Any]]:
    """Each source's searches this week and the week before, from source_runs.

    A source that answered last week and has not answered once this week, though
    it was asked, has stopped working.
    """
    now = now or datetime.now(timezone.utc)
    week = (now - timedelta(days=7)).isoformat()
    fortnight = (now - timedelta(days=14)).isoformat()
    stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"runs": 0, "ok": 0, "failed": 0, "ok_before": 0, "last_ok": ""}
    )
    with get_connection() as conn:
        for row in conn.execute(
            "SELECT source, status, checked_at FROM source_runs WHERE checked_at >= ?", (fortnight,)
        ):
            source, status, checked = row["source"], str(row["status"] or ""), str(row["checked_at"] or "")
            entry = stats[source]
            answered = status in ("SUCCESS", "NOT_PUBLISHED")
            if checked >= week:
                entry["runs"] += 1
                entry["ok"] += answered
                entry["failed"] += status == "PARSER_FAILED"
            else:
                entry["ok_before"] += answered
            if answered and checked > entry["last_ok"]:
                entry["last_ok"] = checked
    health = []
    for source, entry in sorted(stats.items()):
        entry["source"] = source
        entry["stopped"] = bool(entry["runs"] and not entry["ok"] and entry["ok_before"])
        health.append(entry)
    return health


def _stored_rows() -> Iterable[dict[str, Any]]:
    columns = "id, source, substance, product, company, country, status, strength, dosage_form, pack_size, " \
              "registration_number, manufacturer_name, product_url, source_url"
    with get_connection() as conn:
        for row in conn.execute(f"SELECT {columns} FROM product_details"):
            yield dict(row)


def build_report(rows: Iterable[dict[str, Any]] | None = None, health: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    checked = check_rows(_stored_rows() if rows is None else rows)
    sources = []
    for source, entry in sorted(checked.items()):
        counts = dict(entry["counts"])
        sources.append(
            {
                "source": source,
                "rows": entry["rows"],
                "score": _score(entry["rows"], counts),
                "counts": {check: counts.get(check, 0) for check in CHECKS},
                "rates": {
                    check: round(100 * counts.get(check, 0) / entry["rows"], 1) if entry["rows"] else 0.0
                    for check in CHECKS
                },
                "missing_by_field": dict(entry["missing_by_field"]),
                "examples": {check: rows for check, rows in entry["examples"].items()},
            }
        )
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rows": sum(item["rows"] for item in sources),
        "sources": sources,
        "health": source_health() if health is None else health,
    }


def regressions(report: dict[str, Any], previous: dict[str, Any] | None) -> list[dict[str, Any]]:
    """What got clearly worse since the previous report."""
    found = []
    for item in report.get("health", []):
        if item.get("stopped"):
            found.append({"source": item["source"], "check": "stopped", "before": "answering", "now": "no answers this week"})
    if not previous:
        return found
    before = {item["source"]: item for item in previous.get("sources", [])}
    for item in report.get("sources", []):
        old = before.get(item["source"])
        if not old:
            continue
        for check in CHECKS:
            rise = item["rates"].get(check, 0.0) - old.get("rates", {}).get(check, 0.0)
            if rise >= REGRESSION_POINTS and item["counts"].get(check, 0) >= REGRESSION_MIN_ROWS:
                found.append({
                    "source": item["source"],
                    "check": check,
                    "before": f"{old['rates'].get(check, 0.0)}%",
                    "now": f"{item['rates'][check]}%",
                })
    return found


def _ensure_table(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS quality_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            generated_at TEXT NOT NULL,
            report TEXT NOT NULL
        )
        """
    )


def save_report(report: dict[str, Any]) -> None:
    with get_connection() as conn:
        _ensure_table(conn)
        conn.execute(
            "INSERT INTO quality_reports (generated_at, report) VALUES (?, ?)",
            (report["generated_at"], json.dumps(report, ensure_ascii=False)),
        )
        # Ninety nights is plenty to see a trend; older reports go.
        conn.execute(
            "DELETE FROM quality_reports WHERE id NOT IN (SELECT id FROM quality_reports ORDER BY id DESC LIMIT 90)"
        )


def latest_reports(count: int = 2) -> list[dict[str, Any]]:
    """The newest reports, newest first."""
    initialize_database()
    with get_connection() as conn:
        _ensure_table(conn)
        rows = conn.execute("SELECT report FROM quality_reports ORDER BY id DESC LIMIT ?", (count,)).fetchall()
    return [json.loads(row["report"]) for row in rows]


def alert_recipients() -> list[str]:
    return [item.strip() for item in (os.getenv("PHARMASEARCH_QUALITY_EMAIL") or "").split(",") if "@" in item]


def email_regressions(found: list[dict[str, Any]], report: dict[str, Any]) -> int:
    """Mail what got worse to PHARMASEARCH_QUALITY_EMAIL; the number of messages sent."""
    from html import escape

    from services.admin_auth import _deliver, email_is_configured

    recipients = alert_recipients()
    if not found or not recipients or not email_is_configured():
        return 0
    base = (os.getenv("PHARMASEARCH_BASE_URL") or "").rstrip("/")
    lines = [
        f"- {item['source']}: {CHECKS.get(item['check'], 'stopped answering')} -- {item['before']} -> {item['now']}"
        for item in found
    ]
    text = (
        f"The nightly data quality check ({report['generated_at']}) found {len(found)} thing(s) that got worse:\n\n"
        + "\n".join(lines)
        + (f"\n\nDetails and example rows: {base}/admin/quality\n" if base else "\n")
    )
    html = "<p>The nightly data quality check found what got worse:</p><ul>" + "".join(
        f"<li>{escape(line[2:])}</li>" for line in lines
    ) + "</ul>" + (f'<p><a href="{escape(base)}/admin/quality">Details and example rows</a></p>' if base else "")
    sent = 0
    for to in recipients:
        try:
            sent += bool(_deliver(to, f"PharmaSearch data quality: {len(found)} thing(s) got worse", text, html))
        except Exception:
            logger.exception("Could not send the data quality alert to %s", to)
    return sent


def run_check(send_email: bool = True) -> dict[str, Any]:
    """Check, store, and mail what got worse. Returns the report with its regressions."""
    initialize_database()
    previous = (latest_reports(1) or [None])[0]
    # Fixed before the count, where a fix is safe: rows identical in every
    # column a customer sees are merged into the fullest copy. Raw-data links
    # need no fix in the store -- the pages open them readably.
    fixed = {"duplicate_rows_merged": merge_identical_rows()["copies_removed"]}
    report = build_report()
    report["fixed"] = fixed
    report["regressions"] = regressions(report, previous)
    save_report(report)
    report["emails_sent"] = email_regressions(report["regressions"], report) if send_email else 0
    logger.info(
        "Data quality: %s rows, %s sources, %s duplicate(s) merged, %s regression(s), %s email(s)",
        report["rows"], len(report["sources"]), fixed["duplicate_rows_merged"],
        len(report["regressions"]), report["emails_sent"],
    )
    return report
