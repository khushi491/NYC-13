#!/usr/bin/env python3
"""
A4I 2026 - Challenge 3 (NYC-13 Enrichment)
Fetches San Francisco County industry employment & payroll benchmarks from the
US Census Bureau County Business Patterns (CBP) dataset and writes
data/sf_cbp_naics.csv.

WHY THIS EXISTS
---------------
Per-business employee counts and payroll are not published anywhere in US public
data. Rather than guessing, we ground every corridor business in real San Francisco
County (FIPS state=06, county=075) industry averages from the US Census Bureau:

    avg_employees_per_estab      = EMP / ESTAB
    avg_annual_payroll_usd       = (PAYANN * 1000) / ESTAB
    avg_wage_per_employee_usd    = (PAYANN * 1000) / EMP

NOTE ON UNITS: Census CBP reports annual payroll (ap / PAYANN) in THOUSANDS of
dollars ($1,000s). We multiply by 1,000 so every dollar column in the output CSV
and BigQuery table is in plain USD and never silently off by 1,000x.

DATA ACCESS (NO API KEY REQUIRED)
---------------------------------
Downloads the official Census Bureau bulk county ZIP directly from
https://www2.census.gov/programs-surveys/cbp/datasets/<YEAR>/cbp<YY>co.zip
(trying newest vintage first: 2023 -> 2022 -> 2021) and filters to San Francisco
County (fipstate='06', fipscty='075'). If CENSUS_API_KEY is set, you may also
pass --use-api to hit api.census.gov instead.

LICENSE
-------
US Government work — public domain (17 U.S.C. § 105). Commercial use and
derivatives permitted without restriction.

USAGE
-----
    python3 scripts/fetch_cbp.py
"""

import io
import os
import re
import sys
import zipfile
from pathlib import Path

try:
    import requests
    import pandas as pd
except ImportError:
    sys.exit("Needs requests and pandas:  pip3 install requests pandas")

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"

STATE_FIPS = "06"   # California
COUNTY_FIPS = "075" # San Francisco County

CANDIDATE_YEARS = [2023, 2022, 2021]

NAICS_REF_URLS = [
    "https://www2.census.gov/programs-surveys/cbp/technical-documentation/reference/naics-descriptions/naics2017.txt",
    "https://www2.census.gov/programs-surveys/cbp/technical-documentation/reference/naics-descriptions/naics2022.txt",
]


def fetch_naics_labels() -> dict:
    """Fetch official Census NAICS code -> description mapping (best-effort)."""
    labels = {}
    for url in NAICS_REF_URLS:
        try:
            r = requests.get(url, timeout=60)
            if r.status_code != 200:
                continue
            text = r.text
            for line in text.splitlines()[1:]:
                # Formats vary: CSV ('722511,"Full-Service Restaurants"') or fixed/tab
                m = re.match(r'^"?([0-9\-/]+)"?[,\t]+["\']?(.+?)["\']?\s*$', line.strip())
                if m:
                    code = m.group(1).replace("-", "").replace("/", "").strip()
                    desc = m.group(2).strip().strip('"')
                    if code.isdigit() and code not in labels:
                        labels[code] = desc
            if labels:
                print(f"  loaded {len(labels):,} NAICS labels from {url.split('/')[-1]}")
                return labels
        except Exception:  # noqa: BLE001
            continue
    return labels


def fetch_sf_cbp_bulk():
    """Download newest Census CBP county bulk ZIP and filter to San Francisco County."""
    last_err = None
    for year in CANDIDATE_YEARS:
        yy = str(year)[-2:]
        url = f"https://www2.census.gov/programs-surveys/cbp/datasets/{year}/cbp{yy}co.zip"
        print(f"Trying Census CBP {year} bulk file ({url})...")
        try:
            r = requests.get(url, timeout=180, stream=True)
            if r.status_code != 200:
                print(f"  HTTP {r.status_code}, trying older vintage")
                last_err = f"HTTP {r.status_code}"
                continue

            content = r.content
            print(f"  downloaded {len(content) / 1e6:.1f} MB; extracting SF County (06/075)...")
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                txt_name = next(
                    (n for n in zf.namelist() if n.lower().endswith((".txt", ".csv"))),
                    None,
                )
                if txt_name is None:
                    raise RuntimeError(f"No .txt/.csv inside {url}: {zf.namelist()}")

                chunks = []
                with zf.open(txt_name) as fh:
                    for chunk in pd.read_csv(
                        fh,
                        dtype=str,
                        chunksize=200_000,
                        low_memory=False,
                    ):
                        chunk.columns = [c.strip().lower() for c in chunk.columns]
                        sf = chunk[
                            (chunk["fipstate"].str.strip().str.zfill(2) == STATE_FIPS)
                            & (chunk["fipscty"].str.strip().str.zfill(3) == COUNTY_FIPS)
                        ]
                        if len(sf):
                            chunks.append(sf)

                df = pd.concat(chunks, ignore_index=True) if chunks else pd.DataFrame()
                if len(df) < 50:
                    raise RuntimeError(f"Unexpectedly few SF rows ({len(df)}) in {txt_name}")
                print(f"  OK: {len(df):,} raw SF County rows from CBP {year} ({txt_name})")
                return year, df
        except Exception as exc:  # noqa: BLE001
            print(f"  failed ({exc}), trying older vintage")
            last_err = str(exc)

    sys.exit(f"Could not download Census CBP bulk dataset. Last error: {last_err}")


def main():
    year, df = fetch_sf_cbp_bulk()
    labels = fetch_naics_labels()

    # In CBP bulk files, NAICS codes are padded with '-' or '/' to 6 chars, e.g.:
    # '72----' (2-digit), '722///' (3-digit), '7225//' (4-digit), '722511' (6-digit),
    # '------' (all-sector total). The three multi-code 2-digit sectors appear as
    # '31' (31-33 Manufacturing), '44' (44-45 Retail Trade), and '48' (48-49 Transp.).
    # Aliasing their sibling 2-digit prefixes guarantees 100% 2-digit fallback coverage.
    raw_naics = df["naics"].astype(str).str.strip()
    clean_naics = raw_naics.str.replace(r"[-/]+$", "", regex=True)

    df = df.assign(clean_naics=clean_naics)
    # Keep strictly numeric 2- to 6-digit NAICS (drops '------' all-sector total)
    df = df[df["clean_naics"].str.fullmatch(r"\d{2,6}")].copy()

    SECTOR_ALIASES = {
        "31": ["32", "33"],
        "44": ["45"],
        "48": ["49"],
    }
    alias_rows = []
    for base_code, siblings in SECTOR_ALIASES.items():
        sub = df[df["clean_naics"] == base_code]
        if len(sub):
            for sib in siblings:
                if sib not in set(df["clean_naics"]):
                    r_copy = sub.copy()
                    r_copy["clean_naics"] = sib
                    alias_rows.append(r_copy)
    if alias_rows:
        df = pd.concat([df] + alias_rows, ignore_index=True)

    # Standard CBP bulk columns: est (establishments), emp (mid-March employment),
    # ap (annual payroll in $1,000s), empflag (noise/suppression flag if any).
    for col in ("est", "emp", "ap"):
        if col not in df.columns:
            sys.exit(f"Expected column {col!r} in CBP file; got {list(df.columns)}")
        df[col] = pd.to_numeric(df[col], errors="coerce")

    # Drop Census disclosure-suppressed or zero rows
    df = df[(df["est"] > 0) & (df["emp"] > 0) & (df["ap"] > 0)].copy()

    # ap (annual payroll) is reported in $1,000s by Census CBP.
    df["annual_payroll_usd"] = (df["ap"] * 1000.0).round(0).astype("int64")
    df["avg_employees_per_estab"] = (df["emp"] / df["est"]).round(2)
    df["avg_annual_payroll_per_estab_usd"] = (
        df["annual_payroll_usd"] / df["est"]
    ).round(0).astype("int64")
    df["avg_wage_per_employee_usd"] = (
        df["annual_payroll_usd"] / df["emp"]
    ).round(0).astype("int64")

    out = pd.DataFrame({
        "naics": df["clean_naics"].values,
        "naics_digits": df["clean_naics"].str.len().astype("int64").values,
        "naics_label": df["clean_naics"].map(lambda c: labels.get(c, "")).values,
        "establishments": df["est"].astype("int64").values,
        "total_employment": df["emp"].astype("int64").values,
        "annual_payroll_usd": df["annual_payroll_usd"].values,
        "avg_employees_per_estab": df["avg_employees_per_estab"].values,
        "avg_annual_payroll_per_estab_usd": df["avg_annual_payroll_per_estab_usd"].values,
        "avg_wage_per_employee_usd": df["avg_wage_per_employee_usd"].values,
        "cbp_year": int(year),
        "county_fips": f"{STATE_FIPS}{COUNTY_FIPS}",
    })

    out = (out.drop_duplicates(subset=["naics"])
              .sort_values(["naics_digits", "naics"])
              .reset_index(drop=True))

    # Sanity check: SF average annual wage should look like real SF wages ($25k-$400k)
    median_wage = out["avg_wage_per_employee_usd"].median()
    if not (20_000 <= median_wage <= 400_000):
        sys.exit(
            f"Sanity check failed: median avg_wage_per_employee_usd={median_wage:,.0f}. "
            "Check whether 'ap' units changed."
        )

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    out_path = DATA_DIR / "sf_cbp_naics.csv"
    out.to_csv(out_path, index=False)

    print(f"\nWROTE {out_path} ({len(out):,} NAICS rows, CBP year {year})")
    print(f"  by NAICS depth: {out.naics_digits.value_counts().sort_index().to_dict()}")
    print(f"  median SF avg wage/employee: ${median_wage:,.0f}")
    print("\nSample storefront industries (4-digit NAICS):")
    sample_codes = ["7225", "7224", "4451", "8121", "5411", "4244", "3118", "7111"]
    sample = out[out["naics"].isin(sample_codes)][
        ["naics", "naics_label", "establishments", "avg_employees_per_estab",
         "avg_annual_payroll_per_estab_usd", "avg_wage_per_employee_usd"]
    ]
    print(sample.to_string(index=False))


if __name__ == "__main__":
    main()
