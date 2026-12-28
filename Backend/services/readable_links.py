"""Where "Open Product" takes a person, when a source links its raw data.

Some regulators publish their register as an API, and a row's link is the API
record: JSON, which a browser shows as code. A customer clicking Open Product
wants a page. Health Canada's opens PharmaSearch's own page built from the
record; the FDA's opens the FDA's own pages for the application.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlsplit

from sources.health_canada import drug_code_of

DRUGS_AT_FDA = "https://www.accessdata.fda.gov/scripts/cder/daf/index.cfm?event=overview.process&ApplNo={number}"
DAILYMED_SEARCH = "https://dailymed.nlm.nih.gov/dailymed/search.cfm?labeltype=all&query={query}"
_FDA_APPLICATION = re.compile(r"\b(?:NDA|ANDA|BLA)\s*0*(\d{3,7})\b", re.IGNORECASE)


def _fda_page(url: str, row: dict[str, Any] | None) -> str:
    """The FDA page for an openFDA label record: Drugs@FDA for an application,
    else a DailyMed search for the product's name."""
    search = " ".join(parse_qs(urlsplit(url).query).get("search", []))
    match = _FDA_APPLICATION.search(search)
    if match:
        return DRUGS_AT_FDA.format(number=match.group(1))
    name = str((row or {}).get("product") or "").strip()
    if not name:
        terms = re.findall(r'"([^"]+)"', search)
        name = terms[0] if terms else ""
    return DAILYMED_SEARCH.format(query=quote_plus(name)) if name else "https://dailymed.nlm.nih.gov/dailymed/"


def readable_product_link(url: str, row: dict[str, Any] | None = None) -> str:
    """The page a person should land on for this product link."""
    url = str(url or "").strip()
    code = drug_code_of(url)
    if code:
        return f"/product/health-canada/{code}"
    if url.startswith("https://api.fda.gov/"):
        return _fda_page(url, row)
    return url


def is_raw_data_link(url: str) -> bool:
    """A link a browser shows as code, after readable_product_link."""
    lowered = str(url or "").lower()
    return (
        "type=json" in lowered
        or "format=json" in lowered
        or lowered.split("?")[0].endswith(".json")
        or lowered.startswith("https://api.")
    )


def readable_product_address(url: str, row: dict[str, Any] | None = None) -> str:
    """readable_product_link as a full address, for a link that leaves the site
    (the Excel download). PharmaSearch's own pages need the site's address in
    PHARMASEARCH_BASE_URL; without it the original link is kept."""
    import os

    readable = readable_product_link(url, row)
    if readable.startswith("/"):
        base = (os.getenv("PHARMASEARCH_BASE_URL") or "").strip().rstrip("/")
        return f"{base}{readable}" if base else str(url or "")
    return readable
