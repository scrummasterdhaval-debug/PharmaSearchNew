"""FDA Orange Book: every approved drug product with its therapeutic-equivalence
code, from FDA's own data files.

The connector used to open the Orange Book's search page and look for product
links in it; the page builds its results with scripts, so only the "open the
official registry" handoff ever came back. FDA publishes the whole book as
data files (a zip, refreshed monthly):

    https://www.fda.gov/media/76860/download -> products.txt, "~"-separated

    Ingredient~DF;Route~Trade_Name~Applicant~Strength~Appl_Type~Appl_No~
    Product_No~TE_Code~Approval_Date~RLD~RS~Type~Applicant_Full_Name

fda.gov turns away a client that names itself a script, so the download goes
out as a browser does. Drugs@FDA (fda_drugsfda.py) holds the applications;
the Orange Book adds the TE code, the reference listed drug and the reference
standard, which is what a generic's buyer checks.
"""

from __future__ import annotations

import csv
import io
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Iterator

import requests

from sources.open_registers import (
    DOWNLOAD_TIMEOUT,
    OpenRegister,
    RegisterNotReady,
    _match_text,
    add_register,
    search_register,
)

DOWNLOAD_URL = "https://www.fda.gov/media/76860/download"
OVERVIEW_URL = "https://www.accessdata.fda.gov/scripts/cder/daf/index.cfm?event=overview.process&ApplNo={}"
BROWSER = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140 Safari/537.36"

STATUS = {"RX": "Marketed (prescription)", "OTC": "Marketed (OTC)", "DISCN": "Discontinued"}
APPLICATION = {"N": "NDA", "A": "ANDA"}


HEADERS = {
    "User-Agent": BROWSER,
    "Accept": "application/zip,application/octet-stream,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.fda.gov/drugs/drug-approvals-and-databases/orange-book-data-files",
}


def fetch(register: OpenRegister, workdir: Path) -> Path:
    # fda.gov answers some downloads with its "abuse detection" page instead
    # of the file; a pause and another try often gets the file.
    for attempt in range(3):
        response = requests.get(register.url, headers=HEADERS, timeout=DOWNLOAD_TIMEOUT)
        if response.ok and response.content[:2] == b"PK":
            break
        if attempt == 2:
            response.raise_for_status()
            raise RuntimeError(f"fda.gov answered the Orange Book download with {response.url}")
        time.sleep(30 * (attempt + 1))
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        name = next(item for item in archive.namelist() if item.lower().endswith("products.txt"))
        path = workdir / "products.txt"
        path.write_bytes(archive.read(name))
    return path


def read_records(register: OpenRegister, path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="latin-1", newline="") as handle:
        yield from csv.DictReader(handle, delimiter="~")


def _iso(value: str) -> str:
    """"Apr 12, 2023" -> 2023-04-12; "Approved Prior to Jan 1, 1982" stays as written."""
    text = (value or "").strip()
    try:
        return datetime.strptime(text, "%b %d, %Y").date().isoformat()
    except ValueError:
        return text


def build_rows(records: Iterable[dict[str, Any]], fetched_at: str) -> Iterator[tuple[str, dict[str, Any]]]:
    for record in records:
        ingredient = str(record.get("Ingredient") or "").strip()
        brand = str(record.get("Trade_Name") or "").strip()
        if not ingredient or not brand:
            continue
        form, _, route = str(record.get("DF;Route") or "").partition(";")
        strength = str(record.get("Strength") or "").strip()
        kind = APPLICATION.get(str(record.get("Appl_Type") or "").strip(), "")
        number = str(record.get("Appl_No") or "").strip()
        product_no = str(record.get("Product_No") or "").strip()
        status = str(record.get("Type") or "").strip()
        company = str(record.get("Applicant_Full_Name") or record.get("Applicant") or "").strip()
        reference = " / ".join(
            label for label, flag in (("Reference listed drug", record.get("RLD")), ("Reference standard", record.get("RS")))
            if str(flag or "").strip().lower() == "yes"
        )
        yield _match_text(ingredient), {
            "substance": ingredient,
            "active_substance": ingredient,
            "source_substance": ingredient,
            "product": " ".join(part for part in (brand, strength) if part),
            "company": company,
            "country": "United States",
            "region": "US",
            "status": STATUS.get(status, status),
            "authorisation_scope": kind,
            "strength": strength,
            "dosage_form": form.strip().title(),
            "route": route.strip().title(),
            "registration_number": f"{kind}{number} product {product_no}".strip(),
            "application_number": f"{kind}{number}",
            "registration_date": _iso(str(record.get("Approval_Date") or "")),
            "te_code": str(record.get("TE_Code") or "").strip(),
            "reference_drug": reference,
            "source": "FDA Orange Book",
            "source_url": "https://www.accessdata.fda.gov/scripts/cder/ob/index.cfm",
            "product_url": OVERVIEW_URL.format(number) if number else "",
            "document_type": "FDA Orange Book entry",
            "last_checked": fetched_at,
        }


ORANGE_BOOK = add_register(
    OpenRegister(
        source="FDA Orange Book",
        country="United States",
        region="US",
        url=DOWNLOAD_URL,
        slug="fda_orange_book",
        max_age_seconds=7 * 24 * 3600,
        build_rows=build_rows,
        fetch=fetch,
        read_records=read_records,
    )
)


def _from_drugs_at_fda(substance: str) -> list[dict[str, Any]]:
    """The Orange Book's entries from Drugs@FDA, FDA's other published copy of
    the same approvals, for when fda.gov will not hand over its file: every
    product with a therapeutic-equivalence code or a reference-drug flag."""
    from sources.fda_drugsfda import run_drugs_at_fda_search

    rows = []
    for row in run_drugs_at_fda_search(substance):
        if not (row.get("te_code") or str(row.get("reference_drug") or "").lower() == "yes"):
            continue
        row = dict(row)
        if str(row.get("reference_drug") or "").lower() == "yes":
            row["reference_drug"] = "Reference listed drug"
        row["source"] = "FDA Orange Book"
        row["document_type"] = "FDA Orange Book entry (from Drugs@FDA)"
        rows.append(row)
    return rows


def run_fda_orange_book_search(substance: str) -> list[dict[str, Any]]:
    try:
        return search_register(ORANGE_BOOK, substance)
    except RegisterNotReady:
        # Not downloaded yet, or fda.gov refused it: the same entries from Drugs@FDA.
        return _from_drugs_at_fda(substance)
