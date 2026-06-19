"""
Trustnet fund factsheet scraper.

Captures from a Trustnet factsheet URL:
  - Fund title (H1)
  - Relative performance: 3m, 6m, 1y, 3y, 5y  (fund % minus sector %)
  - Fund explicit performance: 3m, 6m, 1y, 3y, 5y
  - Sector explicit performance: 3m, 6m, 1y, 3y, 5y
  - Quartile ranking: 3m, 6m, 1y, 3y, 5y

Usage:
    python trustnet_scraper.py [URL]

If no URL is provided the default BNY Mellon fund is used.

Dependencies:
    pip install playwright
    playwright install chromium
"""

import asyncio
import json
import sys
from dataclasses import dataclass, field, asdict
from typing import Optional

try:
    from playwright.async_api import async_playwright, Page
except ImportError:
    print("Playwright not found. Install it with:")
    print("  pip install playwright && playwright install chromium")
    sys.exit(1)


DEFAULT_URL = (
    "https://www.trustnet.com/factsheets/O/GQIZ/"
    "bny-mellon-multi-asset-balanced-inst-w-acc"
)

# Canonical period labels used throughout this script
PERIODS = ["3m", "6m", "1yr", "3yr", "5yr"]

# Map every header variant Trustnet uses -> canonical label
PERIOD_MAP: dict[str, str] = {
    "3m": "3m",   "3 m": "3m",   "3mth": "3m",  "3 mth": "3m",
    "6m": "6m",   "6 m": "6m",   "6mth": "6m",  "6 mth": "6m",
    "1y": "1yr",  "1 y": "1yr",  "1yr": "1yr",  "1 yr": "1yr",  "1year": "1yr",
    "3y": "3yr",  "3 y": "3yr",  "3yr": "3yr",  "3 yr": "3yr",  "3year": "3yr",
    "5y": "5yr",  "5 y": "5yr",  "5yr": "5yr",  "5 yr": "5yr",  "5year": "5yr",
}


@dataclass
class PerformanceData:
    period: str
    fund: Optional[str] = None       # absolute fund return %
    sector: Optional[str] = None     # sector average return %
    relative: Optional[str] = None   # fund % minus sector %
    quartile: Optional[str] = None   # quartile rank (1–4)
    position: Optional[str] = None   # rank within sector, e.g. "191/232"


@dataclass
class FundData:
    title: str = ""
    url: str = ""
    performance: list[PerformanceData] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Page interaction
# ---------------------------------------------------------------------------

async def _extract_title(page: Page) -> str:
    h1 = await page.query_selector("h1")
    return (await h1.inner_text()).strip() if h1 else ""


async def _all_tables(page: Page) -> list[list[list[str]]]:
    """Return every <table> as a list of rows, each row a list of cell texts."""
    return await page.evaluate(
        """() => {
            const result = [];
            document.querySelectorAll('table').forEach(table => {
                const rows = [];
                table.querySelectorAll('tr').forEach(tr => {
                    const cells = Array.from(tr.querySelectorAll('th, td'))
                                       .map(c => c.innerText.trim());
                    if (cells.length) rows.push(cells);
                });
                if (rows.length) result.push(rows);
            });
            return result;
        }"""
    )


# ---------------------------------------------------------------------------
# Table parsing
# ---------------------------------------------------------------------------

def _map_period(raw: str) -> Optional[str]:
    return PERIOD_MAP.get(raw.strip())


def _safe_float(text: str) -> Optional[float]:
    try:
        return float(text.replace("%", "").strip())
    except (ValueError, AttributeError):
        return None


def _find_cumulative_table(
    tables: list[list[list[str]]],
) -> Optional[tuple[list[list[str]], dict[str, int]]]:
    """
    Return the first table whose header row contains at least 4 recognisable
    period labels (3m/6m/1y/3y/5y), plus a mapping of period -> column index.
    """
    for table in tables:
        if not table:
            continue
        header = table[0]
        col_map: dict[str, int] = {}
        for i, cell in enumerate(header):
            p = _map_period(cell)
            if p:
                col_map[p] = i
        if len(col_map) >= 4:
            return table, col_map
    return None


def _classify_row(label: str) -> Optional[str]:
    """Identify what kind of data row this is."""
    lo = label.lower()
    if "quartile" in lo:
        return "quartile"
    if "position" in lo or "rank" in lo:
        return "position"
    # Everything else (named or empty label) is a fund/sector data row
    return "data"


def _parse_cumulative_table(
    table: list[list[str]],
    col_map: dict[str, int],
    fund_title: str,
) -> list[PerformanceData]:
    """
    Parse the cumulative performance table into PerformanceData objects.

    Row classification strategy:
      - Rows labelled 'Position'/'Rank' -> position data
      - Rows labelled 'Quartile'/'Quartile Ranking' -> quartile data
      - First unlabelled / named data row -> fund returns
      - Second data row -> sector returns
    """
    results: dict[str, PerformanceData] = {p: PerformanceData(period=p) for p in PERIODS}
    data_rows_seen = 0  # counts fund + sector rows encountered

    for row in table[1:]:  # skip header
        if not row:
            continue
        label = row[0].strip()
        rtype = _classify_row(label)

        if rtype == "position":
            for period, col in col_map.items():
                if col < len(row):
                    results[period].position = row[col]

        elif rtype == "quartile":
            for period, col in col_map.items():
                if col < len(row):
                    results[period].quartile = row[col]

        elif rtype == "data":
            data_rows_seen += 1
            for period, col in col_map.items():
                if col < len(row):
                    val = row[col].strip()
                    if data_rows_seen == 1:
                        results[period].fund = val
                    elif data_rows_seen == 2:
                        results[period].sector = val

    # Calculate relative = fund - sector
    for p in PERIODS:
        pd = results[p]
        f = _safe_float(pd.fund or "")
        s = _safe_float(pd.sector or "")
        if f is not None and s is not None:
            pd.relative = f"{f - s:+.2f}"

    return [results[p] for p in PERIODS]


# ---------------------------------------------------------------------------
# Main scrape function
# ---------------------------------------------------------------------------

async def scrape(url: str) -> FundData:
    fund = FundData(url=url)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        context = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1440, "height": 900},
        )
        page = await context.new_page()

        print(f"Loading: {url}")
        await page.goto(url, wait_until="networkidle", timeout=60_000)
        # Extra settle time for any deferred JS rendering
        await page.wait_for_timeout(3_000)

        fund.title = await _extract_title(page)
        print(f"Title:   {fund.title}")

        tables = await _all_tables(page)
        print(f"Tables found in DOM: {len(tables)}")

        match = _find_cumulative_table(tables)
        if match is None:
            print("ERROR: Could not find a cumulative performance table.")
            await browser.close()
            return fund

        table, col_map = match
        print(f"Performance columns: {col_map}")
        fund.performance = _parse_cumulative_table(table, col_map, fund.title)

        await browser.close()

    return fund


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def print_fund_data(fund: FundData) -> None:
    print("\n" + "=" * 72)
    print(f"  Fund    : {fund.title}")
    print(f"  URL     : {fund.url}")
    print("=" * 72)

    if not fund.performance:
        print("  No performance data extracted.")
        return

    cw = 12
    print(
        f"\n  {'Period':<6}"
        f"{'Fund %':>{cw}}"
        f"{'Sector %':>{cw}}"
        f"{'Relative':>{cw}}"
        f"{'Quartile':>{cw}}"
        f"{'Position':>{cw}}"
    )
    print("  " + "-" * (6 + cw * 5))

    for p in fund.performance:
        print(
            f"  {p.period:<6}"
            f"{(p.fund     or 'n/a'):>{cw}}"
            f"{(p.sector   or 'n/a'):>{cw}}"
            f"{(p.relative or 'n/a'):>{cw}}"
            f"{(p.quartile or 'n/a'):>{cw}}"
            f"{(p.position or 'n/a'):>{cw}}"
        )
    print()


def export_json(fund: FundData, path: str = "fund_data.json") -> None:
    data = {
        "title": fund.title,
        "url": fund.url,
        "performance": [asdict(p) for p in fund.performance],
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    print(f"Data saved to {path}")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def main() -> None:
    url = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_URL
    fund = await scrape(url)
    print_fund_data(fund)
    export_json(fund)


if __name__ == "__main__":
    asyncio.run(main())
