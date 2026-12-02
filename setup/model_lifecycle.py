"""Report published AI model retirement dates without changing the catalog.

Uses only the standard library and the approved manifest; no Azure credentials
or notebook runtime dependencies are required.
"""

import argparse
import json
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# APIM Samples imports
from setup.model_catalog import load_models
from shared.python.model_lifecycle import HEADERS, SOURCE_URL, WINDOW_DAYS, Report, check_models, fetch_schedule, render_report

__all__ = ['HEADERS', 'SOURCE_URL', 'WINDOW_DAYS', 'Report', 'check_models', 'fetch_schedule', 'render_report', 'main']


def main() -> int:
    """Persist reports even when retrieval or manifest validation blocks the check."""
    parser = argparse.ArgumentParser(description = __doc__)
    parser.add_argument('--root', type = Path, default = Path(__file__).resolve().parents[1])
    parser.add_argument('--output-dir', type = Path, required = True)
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    try:
        models = load_models(args.root)
        report = check_models(models, fetch_schedule(), now)
    except (OSError, ValueError, urllib.error.URLError) as error:
        report = Report(
            status = 'blocked', checked_at = now.isoformat(), source_url = SOURCE_URL,
            window_days = WINDOW_DAYS, findings = [], errors = [f'{type(error).__name__}: {error}'],
        )
    args.output_dir.mkdir(parents = True, exist_ok = True)
    args.output_dir.joinpath('report.json').write_text(json.dumps(report, indent = 2) + '\n', encoding = 'utf-8', newline = '\n')
    markdown = render_report(report)
    args.output_dir.joinpath('report.md').write_text(markdown, encoding = 'utf-8', newline = '\n')
    print(markdown)
    if report['status'] != 'clear':
        print(f"Model lifecycle check: {report['status']}. See the report for evidence and coverage gaps.", file = sys.stderr)

    return {'clear': 0, 'blocked': 1, 'attention': 2}[report['status']]


if __name__ == '__main__':
    raise SystemExit(main())
