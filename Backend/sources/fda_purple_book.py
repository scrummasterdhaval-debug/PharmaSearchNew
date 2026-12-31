"""FDA Purple Book: every licensed biological product, from FDA's monthly data file.

Like the Orange Book, the connector used to read the search page and only ever
returned the registry handoff: the page is a script. FDA publishes the book as
a monthly CSV, listed on https://purplebooksearch.fda.gov/downloads:

    .../drugsatfda_docs/PurpleBook/<year>/purplebook-search-<month>-data-download.csv

The file opens with that month's changes and then lists every product, each
section under its own header row (Applicant, BLA Number, Proprietary Name,
Proper Name, BLA Type, Strength, Dosage Form, ...). Both sections are read and
each product kept once.
"""

from __future__ import annotations

import csv
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Iterator

import requests

from sources.open_registers import DOWNLOAD_TIMEOUT, OpenRegister, _match_text, add_register, search_register

DOWNLOADS_PAGE = "https://purplebooksearch.fda.gov/downloads"
OVERVIEW_URL = "https://www.accessdata.fda.gov/scripts/cder/daf/index.cfm?event=overview.process&ApplNo={}"
BROWSER = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140 Safari/537.36"
MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december")
_FILE = re.compile(r'href="([^"]+/(\d{4})/purplebook-search-([a-z]+)-data-download\.csv)"', re.IGNORECASE)

STATUS = {"rx": "Marketed (prescription)", "otc": "Marketed (OTC)", "disc": "Discontinued"}


def newest_file(page: str) -> str:
    """The latest month's CSV listed on the downloads page."""
    files = [
        (int(year), MONTHS.index(month.lower()), url)
        for url, year, month in _FILE.findall(page)
        if month.lower() in MONTHS
    ]
    if not files:
        raise ValueError("No Purple Book data file is listed on the downloads page")
    return max(files)[2]


def fetch(register: OpenRegister, workdir: Path) -> Path:
    page = requests.get(DOWNLOADS_PAGE, headers={"User-Agent": BROWSER}, timeout=DOWNLOAD_TIMEOUT)
    page.raise_for_status()
    response = requests.get(newest_file(page.text), headers={"User-Agent": BROWSER}, timeout=DOWNLOAD_TIMEOUT)
    response.raise_for_status()
    path = workdir / "purple_book.csv"
    path.write_bytes(response.content)
    return path


def read_records(register: OpenRegister, path: Path) -> Iterator[dict[str, Any]]:
    """Every product row under any section's header row, each product once."""
    seen = set()
    header: list[str] = []
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as handle:
        for row in csv.reader(handle):
            cells = [cell.strip() for cell in row]
            if "BLA Number" in cells and "Proper Name" in cells:
                header = cells
                continue
            if not header or len([cell for cell in cells if cell]) < 5:
                continue
            record = dict(zip(header, cells))
            key = (record.get("BLA Number"), record.get("Product Number"), record.get("Product Presentation"))
            if key in seen:
                continue
            seen.add(key)
            yield record


def _iso(value: str) -> str:
    """"13-Jan-26" (the changes section) or "November 15, 2019" (the full list)."""
    text = (value or "").strip()
    for layout in ("%d-%b-%y", "%B %d, %Y", "%b %d, %Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(text, layout).date().isoformat()
        except ValueError:
            continue
    return text


def _missing(value: object) -> bool:
    return str(value or "").strip().upper() in ("", "N/A")


def build_rows(records: Iterable[dict[str, Any]], fetched_at: str) -> Iterator[tuple[str, dict[str, Any]]]:
    for record in records:
        proper = str(record.get("Proper Name") or "").strip()
        brand = str(record.get("Proprietary Name") or "").strip()
        if not proper or not brand:
            continue
        strength = str(record.get("Strength") or "").strip()
        number = str(record.get("BLA Number") or "").strip()
        marketing = str(record.get("Marketing Status") or "").strip().rstrip("*").lower()
        licensure = str(record.get("Licensure") or "").strip()
        status = STATUS.get(marketing, marketing.title())
        if licensure and licensure.lower() != "licensed":
            status = licensure
        reference = " / ".join(
            value for value in (record.get("Ref. Product Proprietary Name"), record.get("Ref. Product Proper Name"))
            if not _missing(value)
        )
        cder = str(record.get("Center") or "").strip().upper() == "CDER"
        yield _match_text(proper), {
            "substance": proper,
            "active_substance": proper,
            "source_substance": proper,
            "product": " ".join(part for part in (brand, strength) if part),
            "company": str(record.get("Applicant") or "").strip(),
            "country": "United States",
            "region": "US",
            "status": status,
            "authorisation_scope": str(record.get("BLA Type") or "").strip(),
            "strength": strength,
            "dosage_form": str(record.get("Dosage Form") or "").strip(),
            "route": str(record.get("Route of Administration") or "").strip(),
            "pack_size": str(record.get("Product Presentation") or "").strip(),
            "registration_number": f"BLA{number} product {record.get('Product Number', '')}".strip(),
            "application_number": f"BLA{number}",
            "registration_date": _iso(str(record.get("Approval Date") or "")),
            "reference_drug": reference,
            "source": "FDA Purple Book",
            "source_url": "https://purplebooksearch.fda.gov/",
            # Drugs@FDA lists the BLAs CDER reviews; CBER's are on the Purple Book only.
            "product_url": OVERVIEW_URL.format(number) if cder and number else "https://purplebooksearch.fda.gov/",
            "document_type": "FDA Purple Book entry",
            "last_checked": fetched_at,
        }


PURPLE_BOOK = add_register(
    OpenRegister(
        source="FDA Purple Book",
        country="United States",
        region="US",
        url=DOWNLOADS_PAGE,
        slug="fda_purple_book",
        max_age_seconds=7 * 24 * 3600,
        build_rows=build_rows,
        fetch=fetch,
        read_records=read_records,
    )
)


def run_fda_purple_book_search(substance: str) -> list[dict[str, Any]]:
    return search_register(PURPLE_BOOK, substance)
