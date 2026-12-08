#!/usr/bin/env python3
"""
A4I 2026 - Challenge 3 (NYC-13 Enrichment)
Pulls business lifecycle dates (dba_start_date, location_start_date, dba_end_date,
location_end_date) from the San Francisco Registered Business Locations API
(https://data.sf.gov/resource/g8m3-pdis.json) to produce two enrichment tables:

  1. data/sf_business_ages.csv
     Active, privacy-filtered corridor businesses keyed by business_id (ttxid)
     with dba_start_date, location_start_date, business_age_years,
     location_age_years, and age_risk_tier.

  2. data/sf_corridor_industry_churn.csv
     Per-corridor, per-NAICS4 historical churn and closure velocity metrics
     computed from closed registrations (dba_end_date / location_end_date) on
     the exact same commercial street.

PRIVACY & LICENSE
-----------------
Source : City and County of San Francisco Open Data (g8m3-pdis)
License: Open Data Commons Public Domain Dedication and License (PDDL)
Privacy: Active per-business rows apply the exact same privacy filters as
         notebooks/c3_01_load_explore.ipynb Section 4 (corporate suffix in
         ownership_name, non-residential address, storefront NAICS families).
         Churn metrics are aggregate industry counts per corridor only.

USAGE
-----
    python3 scripts/fetch_sf_lifecycle.py                 # Central Market (default)
    python3 scripts/fetch_sf_lifecycle.py --all-corridors # all 10 snapshot corridors
    python3 scripts/fetch_sf_lifecycle.py --corridor "Mission Street"
"""

import argparse
import re
import sys
import time
from pathlib import Path

try:
    import requests
    import pandas as pd
    import numpy as np
except ImportError:
    sys.exit("Needs requests, pandas, numpy:  pip3 install requests pandas numpy")

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"

SOCRATA_URL = "https://data.sf.gov/resource/g8m3-pdis.json"

SNAPSHOT_CORRIDORS = [
    "Central Market",
    "Chinatown",
    "Market/Castro",
    "Mission Street",
    "Union Street",
    "North Beach",
    "Parkside Taraval",
    "24th St",
    "Geary Boulevard",
    "West Portal",
]

# Exact same privacy & storefront filters as notebooks/c3_01_load_explore.ipynb Section 4
CORP_SUFFIX = re.compile(
    r"\b(inc|llc|l\.l\.c|corp|corporation|ltd|limited|lp|llp|company|co)\b\.?",
    re.IGNORECASE,
)
RESIDENTIAL = re.compile(r"\b(apt|unit|ste|suite)\b|#", re.IGNORECASE)
STOREFRONT_PREFIXES = ("44", "45", "71", "72", "81", "54", "51", "62", "31", "32", "33")


def fetch_corridor_all_rows(corridor: str, page_size: int = 5000) -> pd.DataFrame:
    """Fetch ALL active + closed registrations for a San Francisco corridor (paginated)."""
    select_cols = ",".join([
        "ttxid",
        "dba_name",
        "ownership_name",
        "full_business_address",
        "business_corridor",
        "naic_code",
        "naic_code_description",
        "dba_start_date",
        "dba_end_date",
        "location_start_date",
        "location_end_date",
    ])
    # Note: Socrata JSON omits keys whose value is null on a given row, so probe
    # 50 rows and union all keys to reliably discover the live NAICS column name.
    probe = requests.get(
        SOCRATA_URL,
        params={"$where": f"business_corridor='{corridor}'", "$limit": 50},
        timeout=60,
    )
    probe.raise_for_status()
    sample_rows = probe.json()
    if not sample_rows:
        return pd.DataFrame()
    avail = set().union(*(r.keys() for r in sample_rows))
    naics_col = next(
        (c for c in ("self_reported_naics_code", "naic_code", "naics_code") if c in avail),
        None,
    )
    if naics_col is None:
        raise RuntimeError(f"No NAICS column found in SF API response. Available: {sorted(avail)}")

    wanted = [
        c for c in [
            "ttxid",
            "dba_name",
            "ownership_name",
            "full_business_address",
            "business_corridor",
            naics_col,
            "dba_start_date",
            "dba_end_date",
            "location_start_date",
            "location_end_date",
        ]
        if c in avail
    ]

    frames = []
    offset = 0
    while True:
        params = {
            "$select": ",".join(wanted),
            "$where": f"business_corridor='{corridor}'",
            "$limit": page_size,
            "$offset": offset,
            "$order": "ttxid",
        }
        for attempt in range(3):
            try:
                r = requests.get(SOCRATA_URL, params=params, timeout=90)
                r.raise_for_status()
                batch = r.json()
                break
            except Exception as exc:  # noqa: BLE001
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)

        if not batch:
            break
        frames.append(pd.DataFrame(batch))
        if len(batch) < page_size:
            break
        offset += page_size

    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if len(df) and naics_col != "naics_raw":
        df = df.rename(columns={naics_col: "naics_raw"})
    return df


def parse_dates_and_metrics(raw: pd.DataFrame, corridor: str, ref_date: pd.Timestamp):
    if raw.empty:
        return pd.DataFrame(), pd.DataFrame()

    df = raw.copy()
    df["naics"] = df["naics_raw"].astype(str).str.extract(r"(\d+)")[0]
    df = df[df["naics"].notna()].copy()
    df["naics4"] = df["naics"].str[:4]
    df["naics2"] = df["naics"].str[:2]

    # Parse ISO date columns from Socrata
    for col in ("dba_start_date", "dba_end_date", "location_start_date", "location_end_date"):
        if col in df.columns:
            df[col] = pd.to_datetime(df[col], errors="coerce", utc=True).dt.tz_localize(None)
        else:
            df[col] = pd.NaT

    # Effective closure date: whichever ended first (location closing on this street, or DBA closing)
    df["effective_end_date"] = df[["location_end_date", "dba_end_date"]].min(axis=1)
    df["effective_start_date"] = df["location_start_date"].fillna(df["dba_start_date"])
    df["is_active"] = df["location_end_date"].isna() & df["dba_end_date"].isna()

    # Keep storefront industry families for apples-to-apples corridor churn
    is_store = df["naics2"].isin(STOREFRONT_PREFIXES)
    is_corp = df["ownership_name"].astype(str).apply(lambda s: bool(CORP_SUFFIX.search(s)))
    is_home = df["full_business_address"].astype(str).apply(lambda s: bool(RESIDENTIAL.search(s)))

    # ------------------------------------------------------------------
    # 1. Active business ages (exact same privacy filter as businesses)
    # ------------------------------------------------------------------
    active = df[df["is_active"] & is_corp & (~is_home) & is_store].copy()
    active = active.drop_duplicates(subset=["ttxid"])

    active["business_age_years"] = (
        (ref_date - active["dba_start_date"]).dt.days / 365.25
    ).clip(lower=0).round(2)
    active["location_age_years"] = (
        (ref_date - active["location_start_date"]).dt.days / 365.25
    ).clip(lower=0).round(2)

    def age_tier(years):
        if pd.isna(years):
            return "unknown"
        if years < 2.0:
            return "under_2y_high_fragility"
        if years < 5.0:
            return "2_to_5y_elevated_risk"
        if years < 10.0:
            return "5_to_10y_established"
        return "10y_plus_anchor"

    active["age_risk_tier"] = active["business_age_years"].map(age_tier)

    ages_out = pd.DataFrame({
        "business_id": active["ttxid"].astype(str).values,
        "corridor": corridor,
        "naics4": active["naics4"].values,
        "dba_start_date": active["dba_start_date"].dt.strftime("%Y-%m-%d").values,
        "location_start_date": active["location_start_date"].dt.strftime("%Y-%m-%d").values,
        "business_age_years": active["business_age_years"].values,
        "location_age_years": active["location_age_years"].values,
        "age_risk_tier": active["age_risk_tier"].values,
    })

    # ------------------------------------------------------------------
    # 2. Corridor x NAICS4 historical churn (all storefront registrations,
    #    aggregate counts only — no personal or business-level PII)
    # ------------------------------------------------------------------
    sf_store = df[is_store & (~is_home)].copy()
    sf_store["closed_lifespan_years"] = np.where(
        ~sf_store["is_active"],
        ((sf_store["effective_end_date"] - sf_store["effective_start_date"]).dt.days / 365.25),
        np.nan,
    )
    # Drop clearly corrupted negative lifespans or >100-year data-entry anomalies
    sf_store.loc[
        (sf_store["closed_lifespan_years"] < 0) | (sf_store["closed_lifespan_years"] > 100),
        "closed_lifespan_years",
    ] = np.nan

    sf_store["active_age_years"] = np.where(
        sf_store["is_active"],
        ((ref_date - sf_store["effective_start_date"]).dt.days / 365.25),
        np.nan,
    )
    sf_store.loc[
        (sf_store["active_age_years"] < 0) | (sf_store["active_age_years"] > 100),
        "active_age_years",
    ] = np.nan

    cutoff_3y = ref_date - pd.DateOffset(years=3)
    cutoff_5y = ref_date - pd.DateOffset(years=5)
    sf_store["closed_3y"] = (~sf_store["is_active"]) & (sf_store["effective_end_date"] >= cutoff_3y)
    sf_store["closed_5y"] = (~sf_store["is_active"]) & (sf_store["effective_end_date"] >= cutoff_5y)
    sf_store["active_under_3y"] = sf_store["is_active"] & (sf_store["active_age_years"] < 3.0)

    grouped = sf_store.groupby("naics4", as_index=False).agg(
        active_locations=("is_active", "sum"),
        closed_locations_total=("is_active", lambda s: int((~s).sum())),
        closed_last_3y=("closed_3y", "sum"),
        closed_last_5y=("closed_5y", "sum"),
        active_under_3y=("active_under_3y", "sum"),
        median_closed_lifespan_years=("closed_lifespan_years", "median"),
        median_active_age_years=("active_age_years", "median"),
    )

    grouped["corridor"] = corridor
    grouped["total_ever_registered"] = grouped["active_locations"] + grouped["closed_locations_total"]
    grouped["historical_churn_rate"] = (
        grouped["closed_locations_total"] / grouped["total_ever_registered"].clip(lower=1)
    ).round(4)
    grouped["recent_3y_closure_rate"] = (
        grouped["closed_last_3y"] / (grouped["active_locations"] + grouped["closed_last_3y"]).clip(lower=1)
    ).round(4)
    grouped["pct_active_under_3y"] = (
        grouped["active_under_3y"] / grouped["active_locations"].clip(lower=1)
    ).round(4)
    grouped["median_closed_lifespan_years"] = grouped["median_closed_lifespan_years"].round(2)
    grouped["median_active_age_years"] = grouped["median_active_age_years"].round(2)
    grouped["reference_date"] = ref_date.strftime("%Y-%m-%d")

    churn_cols = [
        "corridor",
        "naics4",
        "active_locations",
        "closed_locations_total",
        "closed_last_3y",
        "closed_last_5y",
        "historical_churn_rate",
        "recent_3y_closure_rate",
        "median_closed_lifespan_years",
        "median_active_age_years",
        "pct_active_under_3y",
        "reference_date",
    ]
    churn_out = grouped[churn_cols].sort_values(
        ["corridor", "closed_last_3y", "active_locations"], ascending=[True, False, False]
    )
    return ages_out, churn_out


def main():
    parser = argparse.ArgumentParser(description="Fetch SF business age & corridor churn data.")
    parser.add_argument("--corridor", default="Central Market", help="Single SF corridor name")
    parser.add_argument("--all-corridors", action="store_true", help="Fetch all 10 snapshot corridors")
    args = parser.parse_args()

    corridors = SNAPSHOT_CORRIDORS if args.all_corridors else [args.corridor]
    # Use the max observed date or today as reference date
    ref_date = pd.Timestamp.utcnow().tz_localize(None).normalize()

    all_ages = []
    all_churn = []
    for c in corridors:
        print(f"Fetching SF lifecycle data for: {c}...")
        raw = fetch_corridor_all_rows(c)
        print(f"  raw rows (active + closed): {len(raw):,}")
        ages, churn = parse_dates_and_metrics(raw, c, ref_date)
        print(f"  filtered active ages: {len(ages):,} | NAICS4 churn rows: {len(churn):,}")
        all_ages.append(ages)
        all_churn.append(churn)

    ages_df = pd.concat(all_ages, ignore_index=True) if all_ages else pd.DataFrame()
    churn_df = pd.concat(all_churn, ignore_index=True) if all_churn else pd.DataFrame()

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ages_path = DATA_DIR / "sf_business_ages.csv"
    churn_path = DATA_DIR / "sf_corridor_industry_churn.csv"
    ages_df.to_csv(ages_path, index=False)
    churn_df.to_csv(churn_path, index=False)

    print(f"\nWROTE {ages_path} ({len(ages_df):,} rows)")
    print(f"WROTE {churn_path} ({len(churn_df):,} rows)")
    if len(ages_df):
        print("\nActive business age risk tiers:")
        print(ages_df["age_risk_tier"].value_counts().to_string())
    if len(churn_df):
        print("\nTop churn industries (by recent 3-year closures):")
        print(churn_df.head(10).to_string(index=False))


if __name__ == "__main__":
    main()
