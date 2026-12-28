"""Run the data quality check once: score every source, store the report,
and email what got worse to PHARMASEARCH_QUALITY_EMAIL.

    python tools/quality_check.py
    python tools/quality_check.py --no-email
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from services.data_quality import CHECKS, run_check  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-email", action="store_true", help="store the report but send no email")
    args = parser.parse_args(argv)
    report = run_check(send_email=not args.no_email)
    print(f"{report['rows']} rows checked across {len(report['sources'])} sources")
    for item in sorted(report["sources"], key=lambda entry: entry["score"]):
        print(f"  {item['score']:3d}  {item['source']}  ({item['rows']} rows)")
    for item in report["regressions"]:
        print(f"WORSE  {item['source']}: {CHECKS.get(item['check'], item['check'])}  {item['before']} -> {item['now']}")
    print(f"{report['emails_sent']} email(s) sent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
