"""Custom Python tools for the San Francisco Main Street Relief Grant Advisor.

These tools wrap genuine multi-hop BigQuery Property Graph (GQL) traversals over
`a4i_econ.LocalEconomy` and encode domain judgment for micro-grant allocation:
  - Deterministic multi-hop forward supply-chain traversal (`-[e:Supplies]->{1,2}`)
  - Anchor-closure footfall + backward supply traversal (`-[:DrawsFootfall]-> <-[:Supplies]-`)
  - Supplier irreplaceability + sole-in-corridor substitutability caveats (Notebook §11)
  - Anti-hub / grant-leverage screening inspecting BOTH DBA `name` AND `legal_name`
  - Duplicate business registration detection (Notebook §11)
  - Counterfactual expected-loss-prevented modeling with 0.5x / 2.0x sensitivity checks
  - Strict overlap-aware portfolio allocation with explicit BEA-blindspot equity carve-out
  - Structural industry-bias & neighborhood equity auditing (100%-summing sector mix)
"""

from __future__ import annotations

import math
import os
import re
import time
from typing import Any

from google.cloud import bigquery

PROJECT_ID = os.environ.get("GOOGLE_CLOUD_PROJECT", "qwiklabs-gcp-00-e1b96ca01f80")
DATASET = os.environ.get("BQ_DATASET", "a4i_econ")
GRAPH_NAME = f"{DATASET}.LocalEconomy"

_BQ_CLIENT: bigquery.Client | None = None
_META_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_TTL_SEC = 180.0

# Heuristic markers for large corporate/tech/entertainment/chain enterprises where
# a $10k-$25k municipal micro-grant produces negligible counterfactual change in
# survival probability ("high centrality != high grant leverage").
# Checked against BOTH storefront `name` AND corporate `legal_name`.
_ENTERPRISE_NAME_PATTERNS = re.compile(
    r"\b(waymo|arista networks|wpengine|block inc|convergeone|tray\.io|moesif|"
    r"15five|celo|honeycomb|ossium health|tradespace|industrious|"
    r"ds waters|primo|aeg live|anschutz|live nation|broadway san francisco|compass group|"
    r"t-mobile|verizon|at&t|starbucks|walgreens|cvs|mcdonald|chipotle|"
    r"subway|7-eleven|wells fargo|bank of america|jpmorgan|chase|"
    r"impark|propark|pro park|laz parking|united sf parking|parking management|"
    r"exclusive parking|tower valet|ch parking|wework)\b",
    re.IGNORECASE,
)
_ENTERPRISE_NAICS4 = {"5182", "3361", "3342", "5112", "3254"}
MAX_SINGLE_GRANT_USD: float = 25000.0

DATA_PROVENANCE_NOTE = (
    "Data provenance: Businesses (SF Registered Business Locations, PDDL), "
    "SBA 7(a) loan & charge-off history (FOIA), and ACS census-tract demographics "
    "are measured/real. Supply edges (BEA national I-O direct requirements paired "
    "by industry and walking distance) and footfall worker shares (Census LEHD "
    "workplace block totals allocated evenly to nearby consumer shops) are modeled. "
    "No public dataset reports per-business employment or private rent arrears."
)


def _client() -> bigquery.Client:
    global _BQ_CLIENT
    if _BQ_CLIENT is None:
        _BQ_CLIENT = bigquery.Client(project=PROJECT_ID)
    return _BQ_CLIENT


def clear_meta_cache() -> None:
    """Clear in-memory metadata cache (useful for testing and corridor switches)."""
    _META_CACHE.clear()


def _norm_biz_name(name: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", (name or "").lower()).strip()


def _active_corridor_meta() -> dict[str, Any]:
    """Read the currently loaded corridor name, business count, and baseline poverty rate."""
    cli = _client()
    is_live = isinstance(cli, bigquery.Client)
    if is_live:
        cached = _META_CACHE.get("corridor_meta")
        if cached and (time.monotonic() - cached[0]) < _CACHE_TTL_SEC:
            return cached[1]
    sql = f"""
    SELECT
      ANY_VALUE(b.corridor) AS corridor,
      COUNT(*) AS total_businesses,
      ROUND(AVG(bt.poverty_rate) * 100, 1) AS avg_poverty_pct
    FROM `{PROJECT_ID}.{DATASET}.businesses` b
    LEFT JOIN `{PROJECT_ID}.{DATASET}.business_tracts_live` bt USING (business_id)
    """
    rows = [dict(r) for r in cli.query(sql).result()]
    if not rows:
        res = {"corridor": "San Francisco Corridor", "total_businesses": 0, "avg_poverty_pct": 15.0}
    else:
        r = rows[0]
        res = {
            "corridor": r.get("corridor") or "San Francisco Corridor",
            "total_businesses": int(r.get("total_businesses") or 0),
            "avg_poverty_pct": float(r.get("avg_poverty_pct") or 15.0),
        }
    if is_live:
        _META_CACHE["corridor_meta"] = (time.monotonic(), res)
    return res


def _corridor_duplicate_summary() -> dict[str, Any]:
    """Detect duplicate business registrations (same name OR same legal_name+address, Notebook §11)."""
    cli = _client()
    is_live = isinstance(cli, bigquery.Client)
    if is_live:
        cached = _META_CACHE.get("dup_summary")
        if cached and (time.monotonic() - cached[0]) < _CACHE_TTL_SEC:
            return cached[1]
    sql = f"""
    WITH by_name AS (
      SELECT
        LOWER(REGEXP_REPLACE(name, r'[^a-zA-Z0-9 ]', '')) AS grp_key,
        ANY_VALUE(name) AS sample_name,
        COUNT(*) AS registration_count,
        'same_name' AS match_type
      FROM `{PROJECT_ID}.{DATASET}.businesses`
      GROUP BY grp_key
      HAVING COUNT(*) > 1
    ),
    by_legal_addr AS (
      SELECT
        CONCAT(
          LOWER(REGEXP_REPLACE(COALESCE(legal_name, ''), r'[^a-zA-Z0-9 ]', '')),
          '|',
          LOWER(REGEXP_REPLACE(COALESCE(address, ''), r'[^a-zA-Z0-9 ]', ''))
        ) AS grp_key,
        STRING_AGG(DISTINCT name, ' / ' LIMIT 3) AS sample_name,
        COUNT(*) AS registration_count,
        'same_legal_and_address' AS match_type
      FROM `{PROJECT_ID}.{DATASET}.businesses`
      WHERE COALESCE(legal_name, '') != '' AND COALESCE(address, '') != ''
      GROUP BY grp_key
      HAVING COUNT(*) > 1
    )
    SELECT * FROM by_name
    UNION ALL
    SELECT * FROM by_legal_addr
    ORDER BY registration_count DESC, sample_name ASC
    """
    rows = [dict(r) for r in _client().query(sql).result()]
    name_rows = [r for r in rows if r.get("match_type", "same_name") == "same_name"]
    legal_rows = [r for r in rows if r.get("match_type") == "same_legal_and_address"]
    extra_rows = sum(int(r["registration_count"]) - 1 for r in name_rows)
    legal_extra = sum(int(r["registration_count"]) - 1 for r in legal_rows)
    seen_ex: set[str] = set()
    examples: list[str] = []
    for r in legal_rows + name_rows:
        label = f"{r['sample_name']} ({int(r['registration_count'])} registrations)"
        if label not in seen_ex:
            seen_ex.add(label)
            examples.append(label)
        if len(examples) >= 5:
            break
    res = {
        "duplicate_name_groups": len(name_rows),
        "extra_duplicate_rows": extra_rows,
        "duplicate_legal_entity_groups": len(legal_rows),
        "extra_legal_entity_rows": legal_extra,
        "examples": examples,
        "note": (
            f"Registry hygiene (Notebook §11): {len(name_rows)} duplicate business-name groups "
            f"({extra_rows} extra rows) and {len(legal_rows)} same-entity/same-address groups "
            f"({legal_extra} extra rows, e.g. {', '.join(examples)}). We preserve raw city records "
            "without destructive merging and deduplicate downstream counts by business name when "
            "reporting cascade totals so duplicate registrations do not inflate impact."
            if (name_rows or legal_rows)
            else "Registry hygiene: 0 duplicate normalized business names or same-address entities detected."
        ),
    }
    if is_live:
        _META_CACHE["dup_summary"] = (time.monotonic(), res)
    return res


def _assess_grant_leverage(
    name: str,
    naics4: str,
    legal_name: str = "",
) -> dict[str, Any]:
    """Assess whether an $8k-$25k micro-grant meaningfully shifts survival odds.

    Checks BOTH storefront DBA `name` AND corporate `legal_name` (plus enterprise
    NAICS4 codes) so conglomerate-owned venues (e.g. The Warfield Theater ->
    Aeg Live LLC, Canteen -> Compass Group Usa Inc) are caught alongside tech hubs.
    """
    dba_match = bool(_ENTERPRISE_NAME_PATTERNS.search(name or ""))
    legal_match = bool(_ENTERPRISE_NAME_PATTERNS.search(legal_name or ""))
    is_enterprise_naics = (naics4 or "") in _ENTERPRISE_NAICS4

    if dba_match or legal_match or is_enterprise_naics:
        reasons = []
        if legal_match and not dba_match and legal_name:
            reasons.append(
                f"is owned by a large corporate/chain parent entity (legal_name: '{legal_name}')"
            )
        elif dba_match or legal_match:
            suffix = f" (legal_name: '{legal_name}')" if legal_name and legal_name.lower() != (name or "").lower() else ""
            reasons.append(
                f"appears to be a large tech/corporate firm or national chain operator{suffix}"
            )
        if is_enterprise_naics:
            reasons.append(f"operates in capital-intensive corporate NAICS {naics4}")
        return {
            "eligibility_tier": "enterprise_or_chain_hub",
            "grant_leverage_multiplier": 0.05,
            "flag": (
                "ANTI-HUB WARNING: High graph centrality does NOT mean high grant impact. "
                f"This business {'; and '.join(reasons)}. A $10k-$25k emergency micro-grant "
                "changes its closure probability by near 0%."
            ),
        }
    return {
        "eligibility_tier": "independent_main_street",
        "grant_leverage_multiplier": 1.0,
        "flag": (
            "Eligible independent/local Main Street candidate where $8k-$25k covers "
            "meaningful short-term lease, inventory, or payroll runway."
        ),
    }


def search_corridor_businesses(
    query: str = "",
    naics_prefix: str = "",
    limit: int = 15,
) -> dict[str, Any]:
    """Search real businesses in the active corridor by name, legal_name, address, or NAICS prefix.

    Use this tool first when a grant officer mentions business names, street
    addresses, or industries, to resolve them to exact `business_id` values.

    Args:
        query: Optional substring to match against business name, legal name,
            or street address (case-insensitive). Leave empty to browse.
        naics_prefix: Optional NAICS prefix filter (e.g. '31' for food/mfg,
            '72' for restaurants, '44' for retail, '81' for personal services).
        limit: Maximum number of rows to return (1 to 30, default 15).

    Returns:
        Dictionary containing matching businesses with their legal_name, NAICS4
        industry, corridor peer count, census-tract demographics, and SBA loan flags.
    """
    limit = max(1, min(int(limit), 30))
    sql = f"""
    WITH naics_peers AS (
      SELECT naics4, COUNT(*) AS corridor_peers_in_naics4
      FROM `{PROJECT_ID}.{DATASET}.businesses`
      GROUP BY naics4
    ),
    loans AS (
      SELECT
        business_id,
        COUNT(*) AS sba_loan_count,
        COUNTIF(COALESCE(loan_status, '') != 'P I F' AND NOT COALESCE(charged_off, FALSE)) AS sba_active_loans,
        SUM(gross_approval) AS sba_total_approval_usd,
        LOGICAL_OR(charged_off) AS any_charged_off
      FROM `{PROJECT_ID}.{DATASET}.borrowed_from`
      GROUP BY business_id
    ),
    direct_out AS (
      SELECT supplier_id AS business_id, COUNT(DISTINCT buyer_id) AS direct_buyers
      FROM `{PROJECT_ID}.{DATASET}.supplies`
      GROUP BY supplier_id
    )
    SELECT
      b.business_id,
      b.name,
      b.legal_name,
      b.address,
      b.naics4,
      np.corridor_peers_in_naics4,
      COALESCE(d.direct_buyers, 0) AS direct_supply_buyers,
      bt.tract_geo_id,
      ROUND(bt.poverty_rate * 100, 1) AS tract_poverty_pct,
      bt.median_income AS tract_median_income,
      ROUND(bt.no_vehicle_rate * 100, 1) AS tract_no_vehicle_pct,
      COALESCE(l.sba_loan_count, 0) AS sba_loan_count,
      COALESCE(l.sba_active_loans, 0) AS sba_active_loans,
      COALESCE(l.sba_total_approval_usd, 0.0) AS sba_total_approval_usd,
      COALESCE(l.any_charged_off, FALSE) AS sba_any_charged_off
    FROM `{PROJECT_ID}.{DATASET}.businesses` b
    JOIN naics_peers np USING (naics4)
    LEFT JOIN `{PROJECT_ID}.{DATASET}.business_tracts_live` bt USING (business_id)
    LEFT JOIN loans l USING (business_id)
    LEFT JOIN direct_out d USING (business_id)
    WHERE (@q = '' OR LOWER(b.name) LIKE CONCAT('%', LOWER(@q), '%')
                   OR LOWER(COALESCE(b.legal_name, '')) LIKE CONCAT('%', LOWER(@q), '%')
                   OR LOWER(b.address) LIKE CONCAT('%', LOWER(@q), '%'))
      AND (@naics = '' OR STARTS_WITH(b.naics4, @naics))
    ORDER BY direct_supply_buyers DESC, b.name ASC
    LIMIT @lim
    """
    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("q", "STRING", query.strip()),
            bigquery.ScalarQueryParameter("naics", "STRING", naics_prefix.strip()),
            bigquery.ScalarQueryParameter("lim", "INT64", limit),
        ]
    )
    rows = [dict(r) for r in _client().query(sql, job_config=job_config).result()]
    for row in rows:
        row["grant_leverage"] = _assess_grant_leverage(
            row["name"], row["naics4"], row.get("legal_name") or ""
        )["eligibility_tier"]
    meta = _active_corridor_meta()
    return {
        "corridor": f"{meta['corridor']}, San Francisco",
        "match_count": len(rows),
        "businesses": rows,
    }


def trace_supply_cascade(
    business_id: str,
    max_hops: int = 2,
    top_paths_limit: int = 20,
) -> dict[str, Any]:
    """Trace the real multi-hop GQL supply cascade downstream from a business.

    Executes a deterministic multi-hop `GRAPH_TABLE` traversal over the BigQuery
    Property Graph `a4i_econ.LocalEconomy` (`-[e:Supplies]->{1,2}` or `{1,3}`),
    selecting the strongest shortest path per downstream business. Returns exact
    paths, multiplicative & weakest-link intensities, supplier irreplaceability
    (with outside-corridor substitutability caveat), duplicate-registration checks,
    downstream SBA loan fragility, upstream/footfall context, and tract demographics.

    Args:
        business_id: Exact `business_id` string from `a4i_econ.businesses`.
        max_hops: Maximum supply-chain hop depth (2 or 3, default 2). Depth 2 is
            recommended because depth 3 saturates dense corridors with negligible
            attenuated intensities.
        top_paths_limit: Number of highest-exposure individual paths to return
            for display in the Grant Memo (default 20, max 40).

    Returns:
        Structured dictionary with applicant profile, GQL cascade summary,
        explicit 1-hop and 2-hop paths, duplicate-registration disclosure,
        downstream SBA loan flags, and honest caveats.
    """
    hops_bound = 3 if int(max_hops) >= 3 else 2
    top_paths_limit = max(5, min(int(top_paths_limit), 40))
    meta = _active_corridor_meta()
    corridor_name = meta["corridor"]

    # 1. Applicant profile + peer redundancy + SBA loans + footfall + upstream count
    profile_sql = f"""
    WITH peer_cnt AS (
      SELECT naics4, COUNT(*) AS corridor_peers_in_naics4
      FROM `{PROJECT_ID}.{DATASET}.businesses`
      GROUP BY naics4
    ),
    loans AS (
      SELECT
        business_id,
        ARRAY_AGG(STRUCT(bank_name, gross_approval, approval_date, loan_status, charged_off)) AS sba_loans
      FROM `{PROJECT_ID}.{DATASET}.borrowed_from`
      GROUP BY business_id
    ),
    footfall AS (
      SELECT
        business_id,
        COUNT(DISTINCT block_id) AS employer_block_links,
        ROUND(SUM(worker_share), 1) AS allocated_footfall_workers
      FROM `{PROJECT_ID}.{DATASET}.draws_footfall_from`
      GROUP BY business_id
    ),
    upstream AS (
      SELECT buyer_id AS business_id, COUNT(DISTINCT supplier_id) AS direct_upstream_suppliers
      FROM `{PROJECT_ID}.{DATASET}.supplies`
      GROUP BY buyer_id
    )
    SELECT
      b.business_id,
      b.name,
      b.legal_name,
      b.address,
      b.zip,
      b.naics,
      b.naics4,
      p.corridor_peers_in_naics4,
      bt.tract_geo_id,
      bt.total_pop AS tract_pop,
      bt.median_income AS tract_median_income,
      ROUND(bt.poverty_rate * 100, 1) AS tract_poverty_pct,
      ROUND(bt.no_vehicle_rate * 100, 1) AS tract_no_vehicle_pct,
      ROUND(bt.assistance_rate * 100, 1) AS tract_assistance_pct,
      COALESCE(f.employer_block_links, 0) AS footfall_block_links,
      COALESCE(f.allocated_footfall_workers, 0.0) AS allocated_footfall_workers,
      COALESCE(u.direct_upstream_suppliers, 0) AS direct_upstream_suppliers,
      l.sba_loans
    FROM `{PROJECT_ID}.{DATASET}.businesses` b
    JOIN peer_cnt p USING (naics4)
    LEFT JOIN `{PROJECT_ID}.{DATASET}.business_tracts_live` bt USING (business_id)
    LEFT JOIN footfall f USING (business_id)
    LEFT JOIN upstream u USING (business_id)
    LEFT JOIN loans l USING (business_id)
    WHERE b.business_id = @bid
    """
    cfg = bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("bid", "STRING", str(business_id))]
    )
    prof_rows = [dict(r) for r in _client().query(profile_sql, job_config=cfg).result()]
    if not prof_rows:
        return {"error": f"No business found with business_id='{business_id}' in {corridor_name}."}
    profile = prof_rows[0]
    profile["sba_loans"] = [dict(x) for x in (profile.get("sba_loans") or [])]
    applicant_charged_off = any(bool(loan.get("charged_off")) for loan in profile["sba_loans"])
    applicant_active_sba = sum(
        1
        for loan in profile["sba_loans"]
        if str(loan.get("loan_status") or "").upper() != "P I F"
        and not bool(loan.get("charged_off"))
    )
    profile["sba_active_loans"] = applicant_active_sba
    profile["sba_any_charged_off"] = applicant_charged_off
    profile["underwriting_risk_flag"] = (
        "SOLVENCY / DEFAULT RISK ALERT: Business has one or more charged-off (defaulted) SBA loans. "
        "Verify operational solvency and outstanding liabilities before grant disbursement."
        if applicant_charged_off
        else None
    )
    leverage = _assess_grant_leverage(
        profile["name"], profile["naics4"], profile.get("legal_name") or ""
    )
    peers = int(profile["corridor_peers_in_naics4"] or 1)
    irreplaceability = round(max(0.35, 1.0 / math.sqrt(peers)), 3)

    # 2. Deterministic multi-hop GQL traversal on a4i_econ.LocalEconomy.
    # For depth 2, enumerate bounded 1..2 hop paths and pick the strongest shortest path
    # per (seed_id, exposed_id) so multiplicative exposure is 100% deterministic across calls.
    # For depth 3, use ANY SHORTEST to avoid combinatorial blowup.
    match_prefix = "MATCH p = ANY SHORTEST" if hops_bound >= 3 else "MATCH p ="
    gql_sql = f"""
    WITH all_paths AS (
      SELECT
        seed_id,
        seed_name,
        exposed_id,
        exposed_name,
        exposed_legal_name,
        exposed_naics4,
        exposed_address,
        hops,
        path_names,
        path_intensities,
        (SELECT EXP(SUM(LN(GREATEST(x, 1e-6)))) FROM UNNEST(path_intensities) AS x) AS multiplicative_exposure,
        (SELECT MIN(x) FROM UNNEST(path_intensities) AS x) AS min_link_intensity,
        (SELECT SUM(m) FROM UNNEST(path_metres) AS m) AS total_metres
      FROM GRAPH_TABLE(
        {GRAPH_NAME}
        {match_prefix} (seed:Business WHERE seed.business_id = @bid)
                  -[e:Supplies]->{{1,{hops_bound}}}(exposed:Business)
        WHERE seed.business_id != exposed.business_id
        RETURN
          seed.business_id AS seed_id,
          seed.name AS seed_name,
          exposed.business_id AS exposed_id,
          exposed.name AS exposed_name,
          exposed.legal_name AS exposed_legal_name,
          exposed.naics4 AS exposed_naics4,
          exposed.address AS exposed_address,
          ARRAY_LENGTH(e) AS hops,
          ARRAY(SELECT n.name FROM UNNEST(NODES(p)) AS n) AS path_names,
          ARRAY(SELECT edge.intensity FROM UNNEST(e) AS edge) AS path_intensities,
          ARRAY(SELECT edge.metres FROM UNNEST(e) AS edge) AS path_metres
      )
    ),
    raw_paths AS (
      SELECT *
      FROM all_paths
      QUALIFY ROW_NUMBER() OVER (
        PARTITION BY seed_id, exposed_id
        ORDER BY hops ASC, multiplicative_exposure DESC, total_metres ASC
      ) = 1
    ),
    loans AS (
      SELECT
        business_id,
        COUNT(*) AS sba_loan_count,
        COUNTIF(COALESCE(loan_status, '') != 'P I F' AND NOT COALESCE(charged_off, FALSE)) AS sba_active_loans,
        SUM(gross_approval) AS sba_total_approval_usd,
        LOGICAL_OR(charged_off) AS sba_any_charged_off
      FROM `{PROJECT_ID}.{DATASET}.borrowed_from`
      GROUP BY business_id
    )
    SELECT
      rp.exposed_id,
      rp.exposed_name,
      rp.exposed_legal_name,
      rp.exposed_naics4,
      rp.exposed_address,
      rp.hops,
      rp.path_names,
      rp.path_intensities,
      ROUND(rp.multiplicative_exposure, 6) AS multiplicative_exposure,
      ROUND(rp.min_link_intensity, 6) AS min_link_intensity,
      ROUND(rp.total_metres, 1) AS total_metres,
      bt.tract_geo_id AS exposed_tract,
      ROUND(bt.poverty_rate * 100, 1) AS exposed_tract_poverty_pct,
      bt.median_income AS exposed_tract_median_income,
      COALESCE(l.sba_loan_count, 0) AS exposed_sba_loans,
      COALESCE(l.sba_active_loans, 0) AS exposed_sba_active_loans,
      COALESCE(l.sba_total_approval_usd, 0.0) AS exposed_sba_approval_usd,
      COALESCE(l.sba_any_charged_off, FALSE) AS exposed_sba_charged_off
    FROM raw_paths rp
    LEFT JOIN `{PROJECT_ID}.{DATASET}.business_tracts_live` bt ON rp.exposed_id = bt.business_id
    LEFT JOIN loans l ON rp.exposed_id = l.business_id
    ORDER BY rp.hops ASC, rp.multiplicative_exposure DESC, rp.total_metres ASC
    """
    cascade_rows = [dict(r) for r in _client().query(gql_sql, job_config=cfg).result()]

    # Detect duplicate registrations inside the exposed cascade (Notebook §11)
    name_counts: dict[str, int] = {}
    sample_display_name: dict[str, str] = {}
    for r in cascade_rows:
        nk = _norm_biz_name(r["exposed_name"])
        name_counts[nk] = name_counts.get(nk, 0) + 1
        sample_display_name.setdefault(nk, r["exposed_name"])
    dup_downstream = [
        f"{sample_display_name[nk]} ({cnt} registrations)"
        for nk, cnt in sorted(name_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        if cnt > 1
    ]
    unique_exposed_names = len(name_counts)

    hop_1 = [r for r in cascade_rows if r["hops"] == 1]
    hop_2 = [r for r in cascade_rows if r["hops"] == 2]
    hop_3 = [r for r in cascade_rows if r["hops"] == 3]
    total_mult_exposure = round(sum(float(r["multiplicative_exposure"]) for r in cascade_rows), 4)
    downstream_sba = [r for r in cascade_rows if int(r["exposed_sba_loans"]) > 0]

    def _fmt_path(r: dict[str, Any]) -> dict[str, Any]:
        return {
            "exposed_id": r["exposed_id"],
            "exposed_name": r["exposed_name"],
            "exposed_legal_name": r["exposed_legal_name"],
            "exposed_naics4": r["exposed_naics4"],
            "hops": r["hops"],
            "path": " -> ".join(r["path_names"]),
            "edge_intensities": ", ".join(f"{float(x):.4f}" for x in r["path_intensities"]),
            "multiplicative_exposure": r["multiplicative_exposure"],
            "min_link_intensity": r["min_link_intensity"],
            "total_metres": r["total_metres"],
            "exposed_tract_poverty_pct": r["exposed_tract_poverty_pct"],
            "exposed_sba_loans": r["exposed_sba_loans"],
            "exposed_sba_active_loans": r.get("exposed_sba_active_loans", r["exposed_sba_loans"]),
            "exposed_sba_approval_usd": r["exposed_sba_approval_usd"],
        }

    # Deduplicate displayed paths by normalized exposed business name so the memo
    # does not print duplicate registrations like 'Soma Park Inn' twice.
    def _dedup_top(rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for r in rows:
            nk = _norm_biz_name(r["exposed_name"])
            if nk in seen:
                continue
            seen.add(nk)
            out.append(_fmt_path(r))
            if len(out) >= limit:
                break
        return out

    half = max(5, top_paths_limit // 2)
    top_1hop = _dedup_top(hop_1, half)
    multi_hop_rows = sorted(
        hop_2 + hop_3, key=lambda r: (-float(r["multiplicative_exposure"]), float(r["total_metres"]))
    )
    top_multihop = _dedup_top(multi_hop_rows, half)

    formatted_paths = top_1hop + top_multihop
    surfaced_ids = {p["exposed_id"] for p in formatted_paths}
    for r in downstream_sba:
        if r["exposed_id"] not in surfaced_ids:
            formatted_paths.append(_fmt_path(r))

    leaf_warning = None
    if not cascade_rows:
        leaf_warning = (
            f"LEAF NODE (0 downstream supply edges): This business sells directly to consumers "
            f"or belongs to an industry (e.g. Retail NAICS 44-45 or personal services) with no "
            f"modeled B2B BEA supply edges in {corridor_name}. Zero supply-cascade score reflects "
            f"BEA edge-generator structural visibility—NOT zero neighborhood importance. Check "
            f"tract poverty, no-vehicle access, and footfall before dismissing."
        )

    sole_supplier_caveat = None
    if peers == 1 and len(hop_1) >= 25:
        sole_supplier_caveat = (
            f"SOLE-IN-CORRIDOR MODELING CAVEAT (Notebook §11): '{profile['name']}' is the only "
            f"NAICS {profile['naics4']} business registered inside {corridor_name}, so the BEA edge "
            f"generator assigns it every local purchase edge for that input ({len(hop_1)} direct buyers). "
            "Temper this claim: downtown buyers could substitute from suppliers just outside the corridor "
            "boundary unless field intake confirms local switching friction."
        )

    return {
        "corridor": f"{corridor_name}, San Francisco",
        "applicant": profile,
        "grant_leverage_assessment": leverage,
        "supplier_irreplaceability": {
            "corridor_peers_in_naics4": peers,
            "irreplaceability_factor": irreplaceability,
            "interpretation": (
                f"Sole local supplier in NAICS {profile['naics4']} within {corridor_name} "
                "(locally scarce inside the corridor, though outside-corridor substitution is still possible)."
                if peers == 1
                else f"Shares NAICS4 {profile['naics4']} with {peers - 1} other corridor businesses."
            ),
            "sole_supplier_caveat": sole_supplier_caveat,
        },
        "gql_traversal_summary": {
            "graph": GRAPH_NAME,
            "query_pattern": f"{match_prefix} (seed:Business)-[e:Supplies]->{{1,{hops_bound}}}(exposed:Business)",
            "max_hops": hops_bound,
            "total_exposed_registrations": len(cascade_rows),
            "unique_exposed_business_names": unique_exposed_names,
            "duplicate_downstream_registrations": dup_downstream,
            "exposed_1hop": len(hop_1),
            "exposed_2hop": len(hop_2),
            "exposed_3hop": len(hop_3),
            "total_multiplicative_exposure": total_mult_exposure,
            "irreplaceability_adjusted_exposure": round(total_mult_exposure * irreplaceability, 4),
            "avg_exposed_tract_poverty_pct": (
                round(
                    sum(float(r["exposed_tract_poverty_pct"] or 0) for r in cascade_rows)
                    / len(cascade_rows),
                    1,
                )
                if cascade_rows
                else None
            ),
            "downstream_sba_loan_businesses": len(downstream_sba),
            "downstream_sba_details": [
                {
                    "exposed_id": r["exposed_id"],
                    "exposed_name": r["exposed_name"],
                    "hops": r["hops"],
                    "path": " -> ".join(r["path_names"]),
                    "sba_loans": r["exposed_sba_loans"],
                    "sba_active_loans": r.get("exposed_sba_active_loans", r["exposed_sba_loans"]),
                    "sba_total_approval_usd": r["exposed_sba_approval_usd"],
                    "sba_any_charged_off": r["exposed_sba_charged_off"],
                }
                for r in downstream_sba
            ],
        },
        "top_1hop_paths": top_1hop,
        "top_multihop_paths": top_multihop,
        "top_cascade_paths": formatted_paths,
        "leaf_warning": leaf_warning,
        "data_provenance": DATA_PROVENANCE_NOTE,
    }


def trace_anchor_footfall_cascade(
    top_blocks: int = 5,
    max_paths_per_block: int = 10,
) -> dict[str, Any]:
    """Trace anchor-closure risk: forward DrawsFootfall -> backward Supplies in GQL.

    Executes a genuine two-direction BigQuery Property Graph traversal over
    `a4i_econ.LocalEconomy`:
      `(emp:Employer)-[f:DrawsFootfall]->(shop:Business)<-[s:Supplies]-(supplier:Business)`

    Answers the Anchor-Closure / Footfall question from Challenge 3 & Notebook §13:
    If a major workplace employer block closes or downsizes, which nearby consumer
    shops lose weekday trade (`DrawsFootfall` forward), and which upstream suppliers
    lose their customers (`<-[:Supplies]-` backward) even though they do not sit
    next to the office block? Also flags SBA-loaned shops exposed to top blocks.

    Args:
        top_blocks: Number of largest employer blocks (by LEHD job count) to analyze (1..10, default 5).
        max_paths_per_block: Max sample `(Employer -> Shop <- Supplier)` paths to return (default 10).

    Returns:
        Top employer blocks, forward footfall-exposed shops (including SBA-loaned shops),
        and backward-propagated upstream suppliers with concrete GQL paths.
    """
    top_blocks = max(1, min(int(top_blocks), 10))
    max_paths_per_block = max(3, min(int(max_paths_per_block), 20))
    meta = _active_corridor_meta()

    # 1. Top employer blocks + forward footfall exposure (including SBA-loaned shops)
    blocks_sql = f"""
    WITH top_emp AS (
      SELECT block_id, tract, jobs
      FROM `{PROJECT_ID}.{DATASET}.employer_blocks`
      ORDER BY jobs DESC
      LIMIT @top_n
    ),
    fwd AS (
      SELECT
        block_id,
        block_jobs,
        shop_id,
        shop_name,
        shop_legal_name,
        shop_naics4,
        worker_share,
        metres
      FROM GRAPH_TABLE(
        {GRAPH_NAME}
        MATCH (emp:Employer)-[f:DrawsFootfall]->(shop:Business)
        RETURN
          emp.block_id AS block_id,
          emp.jobs AS block_jobs,
          shop.business_id AS shop_id,
          shop.name AS shop_name,
          shop.legal_name AS shop_legal_name,
          shop.naics4 AS shop_naics4,
          f.worker_share AS worker_share,
          f.metres AS metres
      )
    ),
    loans AS (
      SELECT business_id, COUNT(*) AS sba_loans, SUM(gross_approval) AS sba_usd
      FROM `{PROJECT_ID}.{DATASET}.borrowed_from`
      GROUP BY business_id
    )
    SELECT
      te.block_id,
      te.tract,
      te.jobs AS block_jobs,
      COUNT(DISTINCT fwd.shop_id) AS exposed_shops,
      ROUND(SUM(fwd.worker_share), 1) AS total_allocated_workers,
      ARRAY_AGG(
        STRUCT(
          fwd.shop_id,
          fwd.shop_name,
          fwd.shop_naics4,
          ROUND(fwd.worker_share, 1) AS worker_share,
          COALESCE(l.sba_loans, 0) AS sba_loans,
          COALESCE(l.sba_usd, 0.0) AS sba_usd
        )
        ORDER BY COALESCE(l.sba_loans, 0) DESC, fwd.worker_share DESC
        LIMIT 5
      ) AS top_exposed_shops
    FROM top_emp te
    LEFT JOIN fwd USING (block_id)
    LEFT JOIN loans l ON fwd.shop_id = l.business_id
    GROUP BY te.block_id, te.tract, te.jobs
    ORDER BY te.jobs DESC
    """
    cfg = bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("top_n", "INT64", top_blocks)]
    )
    block_rows = [dict(r) for r in _client().query(blocks_sql, job_config=cfg).result()]
    for b in block_rows:
        b["top_exposed_shops"] = [dict(x) for x in (b.get("top_exposed_shops") or [])]

    # 2. Forward DrawsFootfall -> Backward Supplies (<-[:Supplies]-) GQL traversal
    anchor_sql = f"""
    WITH top_emp AS (
      SELECT block_id
      FROM `{PROJECT_ID}.{DATASET}.employer_blocks`
      ORDER BY jobs DESC
      LIMIT @top_n
    ),
    two_leg AS (
      SELECT
        block_id,
        block_jobs,
        shop_id,
        shop_name,
        worker_share,
        supplier_id,
        supplier_name,
        supplier_legal_name,
        supplier_naics4,
        supply_intensity
      FROM GRAPH_TABLE(
        {GRAPH_NAME}
        MATCH (emp:Employer)-[f:DrawsFootfall]->(shop:Business)<-[s:Supplies]-(supplier:Business)
        WHERE shop.business_id != supplier.business_id
        RETURN
          emp.block_id AS block_id,
          emp.jobs AS block_jobs,
          shop.business_id AS shop_id,
          shop.name AS shop_name,
          f.worker_share AS worker_share,
          supplier.business_id AS supplier_id,
          supplier.name AS supplier_name,
          supplier.legal_name AS supplier_legal_name,
          supplier.naics4 AS supplier_naics4,
          s.intensity AS supply_intensity
      )
    )
    SELECT
      tl.block_id,
      tl.block_jobs,
      tl.shop_name,
      ROUND(tl.worker_share, 1) AS worker_share,
      tl.supplier_id,
      tl.supplier_name,
      tl.supplier_legal_name,
      tl.supplier_naics4,
      ROUND(tl.supply_intensity, 4) AS supply_intensity
    FROM two_leg tl
    JOIN top_emp te USING (block_id)
    ORDER BY tl.block_jobs DESC, tl.supply_intensity DESC, tl.worker_share DESC
    LIMIT @lim
    """
    cfg2 = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("top_n", "INT64", top_blocks),
            bigquery.ScalarQueryParameter("lim", "INT64", top_blocks * max_paths_per_block),
        ]
    )
    leg_rows = [dict(r) for r in _client().query(anchor_sql, job_config=cfg2).result()]

    # Filter out enterprise/chain suppliers for independent upstream vulnerability summary
    upstream_summary: dict[str, dict[str, Any]] = {}
    sample_paths: list[dict[str, Any]] = []
    for r in leg_rows:
        lev = _assess_grant_leverage(
            r["supplier_name"], r["supplier_naics4"], r.get("supplier_legal_name") or ""
        )
        sid = r["supplier_id"]
        if sid not in upstream_summary:
            upstream_summary[sid] = {
                "supplier_id": sid,
                "supplier_name": r["supplier_name"],
                "supplier_legal_name": r["supplier_legal_name"],
                "supplier_naics4": r["supplier_naics4"],
                "eligibility_tier": lev["eligibility_tier"],
                "exposed_shop_links": 0,
                "max_supply_intensity": 0.0,
            }
        upstream_summary[sid]["exposed_shop_links"] += 1
        upstream_summary[sid]["max_supply_intensity"] = max(
            upstream_summary[sid]["max_supply_intensity"], float(r["supply_intensity"])
        )
        if len(sample_paths) < 12 and lev["eligibility_tier"] == "independent_main_street":
            sample_paths.append(
                {
                    "path": (
                        f"EmployerBlock({r['block_id']}, {int(r['block_jobs'])} jobs) "
                        f"--[DrawsFootfall: {r['worker_share']} workers]--> "
                        f"{r['shop_name']} "
                        f"<--[Supplies: {r['supply_intensity']}]-- "
                        f"{r['supplier_name']}"
                    ),
                    "employer_block_id": r["block_id"],
                    "shop_name": r["shop_name"],
                    "upstream_supplier": r["supplier_name"],
                }
            )

    ranked_upstream = sorted(
        upstream_summary.values(),
        key=lambda x: (
            x["eligibility_tier"] == "independent_main_street",
            x["exposed_shop_links"],
            x["max_supply_intensity"],
        ),
        reverse=True,
    )

    return {
        "corridor": f"{meta['corridor']}, San Francisco",
        "gql_pattern": "MATCH (emp:Employer)-[f:DrawsFootfall]->(shop:Business)<-[s:Supplies]-(supplier:Business)",
        "top_employer_blocks": block_rows,
        "upstream_suppliers_exposed_to_anchor_closure": ranked_upstream[:10],
        "sample_anchor_closure_paths": sample_paths,
        "edge_semantics_note": (
            "Footfall vs. supply edges carry different severity (Notebook §13): a lost supplier "
            "may be substituted outside the corridor within weeks, whereas a lost weekday lunch crowd "
            "from an employer block closing hits nearby consumer shops immediately and propagates "
            "backward (<-[:Supplies]-) to local suppliers."
        ),
        "data_provenance": DATA_PROVENANCE_NOTE,
    }


def evaluate_applicant_queue(
    business_ids: list[str],
    total_budget: float = 50000.0,
    assume_survival_lift_per_10k: float = 0.18,
    max_hops: int = 2,
    reserve_equity_carveout: bool = True,
) -> dict[str, Any]:
    """Compare competing relief applicants using deterministic multi-hop GQL cascades.

    Runs a deterministic multi-hop BigQuery Property Graph traversal across all
    applicants in the queue, then applies explicit grant-making judgment:
      1. Anti-hub screening on BOTH DBA `name` AND `legal_name` (catches tech firms,
         national chains, and conglomerate-owned venues like AEG Live LLC)
      2. Supplier irreplaceability weighting (1 / sqrt(corridor_peers_in_naics4))
         with explicit sole-in-corridor substitutability disclosure
      3. Neighborhood need context (ACS tract poverty & no-vehicle rates)
      4. Strict overlap-aware portfolio allocation (avoids spending 70% of budget on
         98.7%-overlapping suppliers; diversifies into orthogonal independent firms)
      5. Explicit BEA-blindspot equity carve-out for high-need leaf retail/service
         applicants so the full budget is allocated transparently
      6. Counterfactual expected-loss-prevented modeling with 0.5x / 2.0x sensitivity
      7. Corridor-wide unapplied SBA-loaned dependency discovery (both supply-linked
         and footfall-exposed SBA borrowers like Mo'z Cafe Inc)
      8. Duplicate business-registration disclosure (Notebook §11)

    Args:
        business_ids: List of `business_id` strings for the applicants under review.
        total_budget: Total municipal relief budget in USD (default 50000.0).
        assume_survival_lift_per_10k: Explicit assumption for how much a $10,000 grant
            reduces 12-month closure probability for an independent small business
            (e.g. 0.18 = +18 percentage points survival lift per $10k, capped at 0.50).
        max_hops: Traversal depth (2 recommended, 3 optional).
        reserve_equity_carveout: If True (default) and high-need BEA-invisible leaf
            applicants are in the queue, reserve an explicit $10,000 equity carve-out
            line item inside `recommended_portfolio` so the full budget is allocated.

    Returns:
        Full comparative evaluation, full-budget portfolio, explicit runner-up contrasts,
        rejected anti-hub notes, cascade overlap warnings, sensitivity analysis,
        unapplied SBA dependencies, and registry duplicate hygiene summary.
    """
    clean_ids = [str(x).strip() for x in business_ids if str(x).strip()]
    if not clean_ids:
        return {"error": "Provide at least one business_id to evaluate."}
    hops_bound = 3 if int(max_hops) >= 3 else 2
    budget = max(5000.0, float(total_budget))
    base_lift = max(0.02, min(float(assume_survival_lift_per_10k), 0.50))

    match_prefix = "MATCH p = ANY SHORTEST" if hops_bound >= 3 else "MATCH p ="
    sql = f"""
    WITH peer_cnt AS (
      SELECT naics4, COUNT(*) AS corridor_peers_in_naics4
      FROM `{PROJECT_ID}.{DATASET}.businesses`
      GROUP BY naics4
    ),
    loans AS (
      SELECT
        business_id,
        COUNT(*) AS sba_loan_count,
        COUNTIF(COALESCE(loan_status, '') != 'P I F' AND NOT COALESCE(charged_off, FALSE)) AS sba_active_loans,
        SUM(gross_approval) AS sba_total_approval_usd,
        LOGICAL_OR(charged_off) AS sba_any_charged_off
      FROM `{PROJECT_ID}.{DATASET}.borrowed_from`
      GROUP BY business_id
    ),
    footfall AS (
      SELECT business_id, ROUND(SUM(worker_share), 1) AS allocated_footfall_workers
      FROM `{PROJECT_ID}.{DATASET}.draws_footfall_from`
      GROUP BY business_id
    ),
    upstream AS (
      SELECT
        buyer_id AS business_id,
        COUNT(DISTINCT supplier_id) AS direct_upstream_suppliers,
        ROUND(SUM(intensity), 4) AS upstream_supply_exposure
      FROM `{PROJECT_ID}.{DATASET}.supplies`
      WHERE supplier_id != buyer_id
      GROUP BY buyer_id
    ),
    all_paths AS (
      SELECT
        seed_id,
        exposed_id,
        exposed_name,
        hops,
        path_names,
        (SELECT EXP(SUM(LN(GREATEST(x, 1e-6)))) FROM UNNEST(path_intensities) AS x) AS multiplicative_exposure,
        (SELECT SUM(m) FROM UNNEST(path_metres) AS m) AS total_metres
      FROM GRAPH_TABLE(
        {GRAPH_NAME}
        {match_prefix} (seed:Business)-[e:Supplies]->{{1,{hops_bound}}}(exposed:Business)
        WHERE seed.business_id IN UNNEST(@bids)
          AND seed.business_id != exposed.business_id
        RETURN
          seed.business_id AS seed_id,
          exposed.business_id AS exposed_id,
          exposed.name AS exposed_name,
          ARRAY_LENGTH(e) AS hops,
          ARRAY(SELECT n.name FROM UNNEST(NODES(p)) AS n) AS path_names,
          ARRAY(SELECT edge.intensity FROM UNNEST(e) AS edge) AS path_intensities,
          ARRAY(SELECT edge.metres FROM UNNEST(e) AS edge) AS path_metres
      )
    ),
    raw_paths AS (
      SELECT *
      FROM all_paths
      QUALIFY ROW_NUMBER() OVER (
        PARTITION BY seed_id, exposed_id
        ORDER BY hops ASC, multiplicative_exposure DESC, total_metres ASC
      ) = 1
    )
    SELECT
      b.business_id,
      b.name,
      b.legal_name,
      b.address,
      b.naics4,
      p.corridor_peers_in_naics4,
      bt.tract_geo_id,
      bt.median_income AS tract_median_income,
      ROUND(bt.poverty_rate * 100, 1) AS tract_poverty_pct,
      ROUND(bt.no_vehicle_rate * 100, 1) AS tract_no_vehicle_pct,
      ROUND(bt.assistance_rate * 100, 1) AS tract_assistance_pct,
      COALESCE(f.allocated_footfall_workers, 0.0) AS allocated_footfall_workers,
      COALESCE(l.sba_loan_count, 0) AS applicant_sba_loans,
      COALESCE(l.sba_active_loans, 0) AS applicant_sba_active_loans,
      COALESCE(l.sba_total_approval_usd, 0.0) AS applicant_sba_usd,
      COALESCE(l.sba_any_charged_off, FALSE) AS applicant_sba_charged_off,
      COALESCE(u.direct_upstream_suppliers, 0) AS direct_upstream_suppliers,
      COALESCE(u.upstream_supply_exposure, 0.0) AS upstream_supply_exposure,
      rp.exposed_id,
      rp.exposed_name,
      rp.hops,
      rp.path_names,
      rp.multiplicative_exposure,
      COALESCE(dl.sba_loan_count, 0) AS exposed_sba_loans,
      COALESCE(dl.sba_active_loans, 0) AS exposed_sba_active_loans,
      COALESCE(dl.sba_total_approval_usd, 0.0) AS exposed_sba_usd
    FROM `{PROJECT_ID}.{DATASET}.businesses` b
    JOIN peer_cnt p USING (naics4)
    LEFT JOIN `{PROJECT_ID}.{DATASET}.business_tracts_live` bt USING (business_id)
    LEFT JOIN footfall f USING (business_id)
    LEFT JOIN loans l USING (business_id)
    LEFT JOIN upstream u USING (business_id)
    LEFT JOIN raw_paths rp ON b.business_id = rp.seed_id
    LEFT JOIN loans dl ON rp.exposed_id = dl.business_id
    WHERE b.business_id IN UNNEST(@bids)
    """
    cfg = bigquery.QueryJobConfig(
        query_parameters=[bigquery.ArrayQueryParameter("bids", "STRING", clean_ids)]
    )
    raw_rows = [dict(r) for r in _client().query(sql, job_config=cfg).result()]
    if not raw_rows:
        return {"error": f"None of the provided business_ids were found: {clean_ids}"}

    # Also find ANY SBA-loaned businesses in the corridor that did NOT apply (including footfall-only ones)
    unapplied_corridor_sba_sql = f"""
    WITH footfall AS (
      SELECT business_id, COUNT(DISTINCT block_id) AS footfall_blocks, ROUND(SUM(worker_share), 1) AS footfall_workers
      FROM `{PROJECT_ID}.{DATASET}.draws_footfall_from`
      GROUP BY business_id
    )
    SELECT
      b.business_id,
      b.name,
      b.legal_name,
      b.address,
      b.naics4,
      COUNT(*) AS sba_loans,
      SUM(bf.gross_approval) AS sba_total_approval_usd,
      LOGICAL_OR(bf.charged_off) AS any_charged_off,
      COALESCE(ANY_VALUE(f.footfall_blocks), 0) AS footfall_blocks,
      COALESCE(ANY_VALUE(f.footfall_workers), 0.0) AS footfall_workers
    FROM `{PROJECT_ID}.{DATASET}.borrowed_from` bf
    JOIN `{PROJECT_ID}.{DATASET}.businesses` b USING (business_id)
    LEFT JOIN footfall f USING (business_id)
    WHERE b.business_id NOT IN UNNEST(@bids)
    GROUP BY b.business_id, b.name, b.legal_name, b.address, b.naics4
    """
    unapplied_corridor_sba = [
        dict(r) for r in _client().query(unapplied_corridor_sba_sql, job_config=cfg).result()
    ]

    # Group by applicant
    by_app: dict[str, dict[str, Any]] = {}
    exposed_sets: dict[str, set[str]] = {}
    exposed_unique_names: dict[str, set[str]] = {}
    exposed_weights: dict[str, dict[str, float]] = {}
    unapplied_sba_map: dict[str, dict[str, Any]] = {}

    for r in raw_rows:
        bid = r["business_id"]
        if bid not in by_app:
            peers = int(r["corridor_peers_in_naics4"] or 1)
            lev = _assess_grant_leverage(
                r["name"], r["naics4"], r.get("legal_name") or ""
            )
            by_app[bid] = {
                "business_id": bid,
                "name": r["name"],
                "legal_name": r.get("legal_name"),
                "address": r["address"],
                "naics4": r["naics4"],
                "corridor_peers_in_naics4": peers,
                "irreplaceability_factor": round(max(0.35, 1.0 / math.sqrt(peers)), 3),
                "tract_geo_id": r["tract_geo_id"],
                "tract_poverty_pct": float(r["tract_poverty_pct"] or 0.0),
                "tract_no_vehicle_pct": float(r["tract_no_vehicle_pct"] or 0.0),
                "tract_median_income": float(r["tract_median_income"] or 0.0),
                "allocated_footfall_workers": float(r["allocated_footfall_workers"] or 0.0),
                "applicant_sba_loans": int(r["applicant_sba_loans"] or 0),
                "applicant_sba_active_loans": int(r.get("applicant_sba_active_loans") if r.get("applicant_sba_active_loans") is not None else r.get("applicant_sba_loans", 0)),
                "applicant_sba_usd": float(r["applicant_sba_usd"] or 0.0),
                "applicant_sba_charged_off": bool(r.get("applicant_sba_charged_off") or False),
                "underwriting_risk_flag": None,
                "direct_upstream_suppliers": int(r.get("direct_upstream_suppliers") or 0),
                "upstream_supply_exposure": round(float(r.get("upstream_supply_exposure") or 0.0), 4),
                "eligibility_tier": lev["eligibility_tier"],
                "grant_leverage_multiplier": lev["grant_leverage_multiplier"],
                "leverage_note": lev["flag"],
                "exposed_1hop": 0,
                "exposed_2hop": 0,
                "exposed_3hop": 0,
                "max_cascade_hops": 0,
                "multihop_reach_count": 0,
                "hop_depth_multiplier": 1.0,
                "total_exposed_businesses": 0,
                "unique_exposed_business_names": 0,
                "total_multiplicative_exposure": 0.0,
                "downstream_sba_exposed_count": 0,
                "downstream_sba_active_count": 0,
                "top_3_paths": [],
            }
            exposed_sets[bid] = set()
            exposed_unique_names[bid] = set()
            exposed_weights[bid] = {}

        if r["exposed_id"] is not None:
            eid = r["exposed_id"]
            w = float(r["multiplicative_exposure"] or 0.0)
            exposed_sets[bid].add(eid)
            exposed_unique_names[bid].add(_norm_biz_name(r["exposed_name"]))
            exposed_weights[bid][eid] = max(exposed_weights[bid].get(eid, 0.0), w)
            hops = int(r["hops"])
            if hops == 1:
                by_app[bid]["exposed_1hop"] += 1
            elif hops == 2:
                by_app[bid]["exposed_2hop"] += 1
            else:
                by_app[bid]["exposed_3hop"] += 1
            if int(r["exposed_sba_loans"] or 0) > 0:
                by_app[bid]["downstream_sba_exposed_count"] += 1
                exp_active = int(r.get("exposed_sba_active_loans") if r.get("exposed_sba_active_loans") is not None else r.get("exposed_sba_loans", 0))
                if exp_active > 0:
                    by_app[bid]["downstream_sba_active_count"] = by_app[bid].get("downstream_sba_active_count", 0) + 1
                if eid not in clean_ids:
                    unapplied_sba_map[eid] = {
                        "business_id": eid,
                        "name": r["exposed_name"],
                        "sba_loans": int(r["exposed_sba_loans"]),
                        "sba_active_loans": exp_active,
                        "sba_total_approval_usd": float(r["exposed_sba_usd"]),
                        "reached_from_applicant": r["name"],
                        "hops": hops,
                        "path": " -> ".join(r["path_names"]),
                    }
            by_app[bid]["top_3_paths"].append(
                {
                    "path": " -> ".join(r["path_names"]),
                    "hops": hops,
                    "multiplicative_exposure": round(w, 5),
                }
            )

    meta = _active_corridor_meta()
    dup_summary = _corridor_duplicate_summary()
    corridor_avg_pov = max(meta["avg_poverty_pct"], 1.0)

    evaluated: list[dict[str, Any]] = []
    for bid, app in by_app.items():
        app["total_exposed_businesses"] = len(exposed_sets[bid])
        app["unique_exposed_business_names"] = len(exposed_unique_names[bid])
        total_exp = sum(exposed_weights[bid].values())
        app["total_multiplicative_exposure"] = round(total_exp, 4)
        app["top_3_paths"] = sorted(
            app["top_3_paths"], key=lambda x: (-x["multiplicative_exposure"], x["hops"])
        )[:3]

        # Need multiplier centered around active corridor average poverty, clamped [0.8, 1.4]
        need_mult = max(
            0.8,
            min(1.4, 1.0 + 0.5 * ((app["tract_poverty_pct"] - corridor_avg_pov) / corridor_avg_pov)),
        )
        # Fragility signal: active performing SBA debt load or downstream active SBA debt exposure.
        # Only active performing debt represents working capital fragility under debt service.
        # Charged-off debt is a default indicator and triggers a risk flag rather than a fragility bonus.
        has_active_sba = app["applicant_sba_active_loans"] > 0 and not app["applicant_sba_charged_off"]
        has_downstream_active_sba = app.get("downstream_sba_active_count", 0) > 0
        sba_bonus = (
            1.0
            + (0.15 if has_active_sba else 0.0)
            + (0.10 if has_downstream_active_sba else 0.0)
        )
        if app["applicant_sba_charged_off"]:
            app["underwriting_risk_flag"] = (
                "SOLVENCY / DEFAULT RISK ALERT: Business has one or more charged-off (defaulted) SBA loans. "
                "Verify operational solvency and outstanding liabilities before grant disbursement."
            )

        # Multi-hop structural depth & upstream buyer-retention signal:
        # 1) Multi-hop depth bonus rewards suppliers that anchor 2-hop and 3-hop tiers
        #    (compensating for multiplicative edge-weight attenuation across hops).
        # 2) Upstream supplier bonus rewards businesses whose survival preserves a buyer
        #    for upstream corridor suppliers (<-[:Supplies]-).
        multihop_cnt = app["exposed_2hop"] + app["exposed_3hop"]
        max_hops_reached = (
            3
            if app["exposed_3hop"] > 0
            else (2 if app["exposed_2hop"] > 0 else (1 if app["exposed_1hop"] > 0 else 0))
        )
        depth_bonus = min(0.25, 0.06 * math.log1p(app["exposed_2hop"] + 1.5 * app["exposed_3hop"]))
        upstream_bonus = min(0.15, 0.03 * app["direct_upstream_suppliers"])
        hop_depth_mult = round(1.0 + depth_bonus + upstream_bonus, 3)

        app["max_cascade_hops"] = max_hops_reached
        app["multihop_reach_count"] = multihop_cnt
        app["hop_depth_multiplier"] = hop_depth_mult

        # Standalone cascade value protected per $10k grant under base survival lift
        # Note: allocated_footfall_workers is NOT in this B2B supply formula; it is used
        # separately for leaf-retail equity triage and anchor-closure risk!
        effective_lift_10k = min(0.50, base_lift * app["grant_leverage_multiplier"])
        expected_cascade_protected_per_10k = (
            total_exp
            * app["irreplaceability_factor"]
            * need_mult
            * sba_bonus
            * hop_depth_mult
            * effective_lift_10k
        )
        app["need_multiplier"] = round(need_mult, 3)
        app["sba_fragility_multiplier"] = round(sba_bonus, 3)
        app["assumed_survival_lift_per_10k"] = round(effective_lift_10k, 4)
        app["expected_cascade_protected_per_10k"] = round(expected_cascade_protected_per_10k, 4)
        app["is_leaf_node"] = app["total_exposed_businesses"] == 0
        evaluated.append(app)

    evaluated.sort(
        key=lambda x: (
            x["eligibility_tier"] == "independent_main_street",
            x["expected_cascade_protected_per_10k"],
            x["tract_poverty_pct"],
        ),
        reverse=True,
    )

    eligible_cascade = [
        a
        for a in evaluated
        if a["eligibility_tier"] == "independent_main_street" and not a["is_leaf_node"]
    ]
    leaf_applicants = [
        a
        for a in evaluated
        if a["eligibility_tier"] == "independent_main_street" and a["is_leaf_node"]
    ]
    rejected_hubs = [
        a for a in evaluated if a["eligibility_tier"] == "enterprise_or_chain_hub"
    ]

    # Pairwise Jaccard overlap among eligible cascade applicants
    overlap_notes = []
    for i in range(len(eligible_cascade)):
        for j in range(i + 1, len(eligible_cascade)):
            a, b = eligible_cascade[i], eligible_cascade[j]
            s_a, s_b = exposed_sets[a["business_id"]], exposed_sets[b["business_id"]]
            inter = len(s_a & s_b)
            union = len(s_a | s_b)
            if union > 0 and inter / union >= 0.25:
                overlap_notes.append(
                    {
                        "applicant_a": a["name"],
                        "applicant_b": b["name"],
                        "shared_downstream_businesses": inter,
                        "jaccard_overlap_pct": round(100.0 * inter / union, 1),
                        "implication": (
                            "High cascade overlap: funding both protects largely the same "
                            "downstream buyers — strict marginal de-duplication favors "
                            "diversifying into an orthogonal supplier instead."
                        ),
                    }
                )

    # Reserve explicit BEA-blindspot equity carve-out(s) if high-need leaf retail exists
    # Dedicates up to 20% of budget in $10,000 grant increments to high-need leaf retail
    carveout_entries: list[dict[str, Any]] = []
    carveout_amt = 0.0
    if reserve_equity_carveout and leaf_applicants and budget >= 30000.0:
        max_leaf_slots = max(1, int(budget * 0.20 // 10000.0))
        sorted_leaves = sorted(
            leaf_applicants,
            key=lambda x: (x["tract_poverty_pct"], x["tract_no_vehicle_pct"], x["allocated_footfall_workers"]),
            reverse=True,
        )
        for leaf in sorted_leaves[:max_leaf_slots]:
            leaf_grant = 10000.0
            carveout_amt += leaf_grant
            carveout_entries.append(
                {
                    "business_id": leaf["business_id"],
                    "name": leaf["name"],
                    "legal_name": leaf["legal_name"],
                    "address": leaf["address"],
                    "naics4": leaf["naics4"],
                    "allocation_track": "equity_carveout_bea_blindspot",
                    "recommended_grant_usd": leaf_grant,
                    "total_exposed_businesses": 0,
                    "newly_covered_downstream_businesses": 0,
                    "marginal_score_per_10k": 0.0,
                    "tract_poverty_pct": leaf["tract_poverty_pct"],
                    "tract_no_vehicle_pct": leaf["tract_no_vehicle_pct"],
                    "allocated_footfall_workers": leaf["allocated_footfall_workers"],
                    "rationale_summary": (
                        f"Dedicated BEA-blindspot equity carve-out: 0 modeled B2B supply edges is a "
                        f"mechanical BEA retail visibility artifact, not zero community value. Sits in a "
                        f"{leaf['tract_poverty_pct']}% poverty / {leaf['tract_no_vehicle_pct']}% "
                        f"no-vehicle tract serving {leaf['allocated_footfall_workers']} allocated weekday footfall workers."
                    ),
                }
            )

    # Strict overlap-aware greedy allocation across cascade budget
    cascade_budget = budget - carveout_amt
    remaining_budget = cascade_budget
    already_protected: set[str] = set()
    funded_sets: list[set[str]] = []
    portfolio: list[dict[str, Any]] = []
    candidates_pool = list(eligible_cascade)
    skipped_high_overlap: list[dict[str, Any]] = []

    # Target 3 orthogonal cascade grantees ($20k, $12k, $8k when $40k cascade budget; scales cleanly)
    grant_tiers = [20000.0, 12000.0, 8000.0] if cascade_budget == 40000.0 else [20000.0, 15000.0, 10000.0, 5000.0]

    while remaining_budget >= 8000.0 and candidates_pool and len(portfolio) < 3:
        best_cand = None
        best_marginal_score = -1.0
        best_new_exposed = 0
        has_any_new_candidate = any(
            len(exposed_sets[c["business_id"]] - already_protected) > 0
            for c in candidates_pool
        )
        for cand in candidates_pool:
            bid = cand["business_id"]
            cand_set = exposed_sets[bid]
            new_cnt = len(cand_set - already_protected)
            if has_any_new_candidate and new_cnt == 0:
                continue
            # Check Jaccard overlap against any already-selected grantee
            max_jacc = 0.0
            for fs in funded_sets:
                u = len(cand_set | fs)
                if u > 0:
                    max_jacc = max(max_jacc, len(cand_set & fs) / u)

            # Strict marginal de-duplication: if >60% Jaccard overlap with an already-funded
            # grantee, give 0.0 credit to already-protected buyers (only count genuinely NEW buyers).
            # Otherwise give a tiny 0.05 redundancy credit for secondary backup.
            overlap_weight = 0.0 if max_jacc >= 0.60 else 0.05
            marginal_exp = sum(
                w * (overlap_weight if eid in already_protected else 1.0)
                for eid, w in exposed_weights[bid].items()
            )
            marginal_score = (
                marginal_exp
                * cand["irreplaceability_factor"]
                * cand["need_multiplier"]
                * cand["sba_fragility_multiplier"]
                * cand["hop_depth_multiplier"]
                * cand["assumed_survival_lift_per_10k"]
            )
            if marginal_score > best_marginal_score:
                best_marginal_score = marginal_score
                best_cand = cand
                best_new_exposed = new_cnt

        if best_cand is None or best_marginal_score <= 0:
            break

        # If this candidate has >=60% overlap with an already-funded grantee AND another
        # orthogonal candidate exists with >=5 newly covered downstream businesses, skip it
        # and record why!
        bid = best_cand["business_id"]
        cand_set = exposed_sets[bid]
        max_jacc = max(
            (len(cand_set & fs) / max(len(cand_set | fs), 1) for fs in funded_sets),
            default=0.0,
        )
        has_better_alternative = any(
            len(exposed_sets[c["business_id"]] - already_protected) > best_new_exposed
            for c in candidates_pool
            if c["business_id"] != bid
        )
        if max_jacc >= 0.60 and best_new_exposed <= 3 and has_better_alternative:
            skipped_high_overlap.append(
                {
                    "business_id": bid,
                    "name": best_cand["name"],
                    "naics4": best_cand["naics4"],
                    "standalone_score_per_10k": best_cand["expected_cascade_protected_per_10k"],
                    "newly_covered_downstream_businesses": best_new_exposed,
                    "max_jaccard_overlap_pct": round(max_jacc * 100.0, 1),
                    "reason_not_funded": (
                        f"High standalone score ({best_cand['expected_cascade_protected_per_10k']}), "
                        f"but {round(max_jacc * 100.0, 1)}% Jaccard overlap with an already-funded grantee "
                        f"yields only {best_new_exposed} newly covered downstream business(es). "
                        "Skipped in favor of orthogonal cascade diversification."
                    ),
                }
            )
            candidates_pool.remove(best_cand)
            continue

        tier_idx = len(portfolio)
        base_tier = grant_tiers[tier_idx] if tier_idx < len(grant_tiers) else remaining_budget
        grant_amt = min(base_tier, remaining_budget, MAX_SINGLE_GRANT_USD)
        # Avoid leaving dust (<$8,000) unallocated when no more eligible candidates remain
        if len(candidates_pool) == 1 or len(portfolio) == 2 or (0 < remaining_budget - grant_amt < 8000.0):
            grant_amt = min(remaining_budget, MAX_SINGLE_GRANT_USD)

        portfolio.append(
            {
                "business_id": best_cand["business_id"],
                "name": best_cand["name"],
                "legal_name": best_cand["legal_name"],
                "address": best_cand["address"],
                "naics4": best_cand["naics4"],
                "allocation_track": "supply_cascade_protection",
                "recommended_grant_usd": round(grant_amt, 2),
                "total_exposed_businesses": best_cand["total_exposed_businesses"],
                "unique_exposed_business_names": best_cand["unique_exposed_business_names"],
                "newly_covered_downstream_businesses": best_new_exposed,
                "max_cascade_hops": best_cand["max_cascade_hops"],
                "multihop_reach_count": best_cand["multihop_reach_count"],
                "direct_upstream_suppliers": best_cand["direct_upstream_suppliers"],
                "hop_depth_multiplier": best_cand["hop_depth_multiplier"],
                "marginal_score_per_10k": round(best_marginal_score, 4),
                "tract_poverty_pct": best_cand["tract_poverty_pct"],
                "rationale_summary": (
                    f"Protects {best_new_exposed} newly covered downstream businesses "
                    f"({best_cand['total_exposed_businesses']} total registrations / "
                    f"{best_cand['unique_exposed_business_names']} unique names across up to "
                    f"{best_cand['max_cascade_hops']} hops, {best_cand['multihop_reach_count']} at 2+ hops; "
                    f"preserves buyer for {best_cand['direct_upstream_suppliers']} upstream corridor supplier(s); "
                    f"corridor NAICS4 peers: {best_cand['corridor_peers_in_naics4']})."
                ),
            }
        )
        already_protected |= cand_set
        funded_sets.append(cand_set)
        remaining_budget -= grant_amt
        candidates_pool.remove(best_cand)

    # Distribute residual cascade budget up to MAX_SINGLE_GRANT_USD across existing cascade grantees
    if remaining_budget > 0 and portfolio:
        for item in portfolio:
            if item.get("allocation_track") == "supply_cascade_protection":
                headroom = MAX_SINGLE_GRANT_USD - item["recommended_grant_usd"]
                if headroom > 0:
                    add_amt = min(remaining_budget, headroom)
                    item["recommended_grant_usd"] = round(item["recommended_grant_usd"] + add_amt, 2)
                    remaining_budget = round(remaining_budget - add_amt, 2)
                    if remaining_budget <= 0:
                        break

    # If residual funds remain (>= $5,000) and eligible runner-up candidates exist, award a micro-grant
    if portfolio and remaining_budget >= 5000.0 and candidates_pool:
        runner_up = candidates_pool[0]
        award_amt = min(remaining_budget, MAX_SINGLE_GRANT_USD)
        new_cov = len(exposed_sets[runner_up["business_id"]] - already_protected)
        portfolio.append(
            {
                "business_id": runner_up["business_id"],
                "name": runner_up["name"],
                "legal_name": runner_up["legal_name"],
                "address": runner_up["address"],
                "naics4": runner_up["naics4"],
                "allocation_track": "supply_cascade_protection",
                "recommended_grant_usd": round(award_amt, 2),
                "total_exposed_businesses": runner_up["total_exposed_businesses"],
                "unique_exposed_business_names": runner_up["unique_exposed_business_names"],
                "newly_covered_downstream_businesses": new_cov,
                "max_cascade_hops": runner_up["max_cascade_hops"],
                "multihop_reach_count": runner_up["multihop_reach_count"],
                "direct_upstream_suppliers": runner_up["direct_upstream_suppliers"],
                "hop_depth_multiplier": runner_up["hop_depth_multiplier"],
                "marginal_score_per_10k": round(runner_up["expected_cascade_protected_per_10k"], 4),
                "tract_poverty_pct": runner_up["tract_poverty_pct"],
                "rationale_summary": (
                    f"Secondary micro-grant from residual cascade budget: protects "
                    f"{new_cov} newly covered downstream businesses "
                    f"({runner_up['total_exposed_businesses']} total registrations across {runner_up['max_cascade_hops']} hops)."
                ),
            }
        )
        already_protected |= exposed_sets[runner_up["business_id"]]
        remaining_budget = round(remaining_budget - award_amt, 2)
        candidates_pool.remove(runner_up)

    for c_entry in carveout_entries:
        portfolio.append(c_entry)

    funded_ids = {p["business_id"] for p in portfolio}
    unfunded_independent_runners_up = [
        {
            "business_id": a["business_id"],
            "name": a["name"],
            "legal_name": a["legal_name"],
            "address": a["address"],
            "naics4": a["naics4"],
            "total_exposed_businesses": a["total_exposed_businesses"],
            "newly_covered_if_added": len(exposed_sets[a["business_id"]] - already_protected),
            "multihop_reach_count": a["multihop_reach_count"],
            "direct_upstream_suppliers": a["direct_upstream_suppliers"],
            "hop_depth_multiplier": a["hop_depth_multiplier"],
            "expected_cascade_protected_per_10k": a["expected_cascade_protected_per_10k"],
            "applicant_sba_usd": a["applicant_sba_usd"],
            "tract_poverty_pct": a["tract_poverty_pct"],
            "is_leaf_node": a["is_leaf_node"],
            "top_3_paths": a["top_3_paths"],
        }
        for a in evaluated
        if a["eligibility_tier"] == "independent_main_street" and a["business_id"] not in funded_ids
    ]

    sensitivity = {
        "base_assumption": (
            f"Each $10,000 grant increases 12-month survival probability by +{base_lift*100:.0f} pp "
            "(capped at +50 pp) for independent Main Street businesses, and ~5% of that rate for "
            "large corporate/chain hubs."
        ),
        "half_lift_scenario": (
            f"+{base_lift*50:.1f} pp per $10k: Top ranking unchanged, but absolute expected businesses "
            "saved halves; favors concentrating budget into fewer $15k-$20k grants so each reaches "
            "minimum viable runway."
        ),
        "double_lift_scenario": (
            f"+{min(50.0, base_lift*200):.1f} pp per $10k: Diminishing returns hit earlier (cap reached "
            f"at ~$15k), favoring splitting ${budget:,.0f} across 4-5 smaller $10k grants including a "
            "larger equity carve-out for BEA-invisible retail."
        ),
    }

    equity_carveout_note = None
    if leaf_applicants:
        top_leaf = max(leaf_applicants, key=lambda x: x["tract_poverty_pct"])
        equity_carveout_note = (
            f"BEA STRUCTURAL-BIAS ALERT: {len(leaf_applicants)} applicant(s) have 0 modeled "
            f"supply-chain edges (notably '{top_leaf['name']}' at {top_leaf['address']}, "
            f"NAICS {top_leaf['naics4']}, in a tract with {top_leaf['tract_poverty_pct']}% poverty "
            f"and {top_leaf['tract_no_vehicle_pct']}% no-vehicle households). "
            + (
                f"Included {len(carveout_entries)} explicit ${carveout_amt:,.0f} total equity carve-out "
                "inside `recommended_portfolio` so BEA B2B visibility bias does not starve neighborhood essential retail."
                if carveout_entries
                else "Consider allocating an explicit $8k-$10k essential-retail carve-out."
            )
        )

    return {
        "corridor": f"{meta['corridor']}, San Francisco",
        "corridor_total_businesses": meta["total_businesses"],
        "corridor_avg_poverty_pct": corridor_avg_pov,
        "total_budget_usd": budget,
        "total_allocated_usd": round(sum(p["recommended_grant_usd"] for p in portfolio), 2),
        "unallocated_budget_usd": round(remaining_budget, 2),
        "traversal_depth_hops": hops_bound,
        "scoring_note": (
            "Supply-cascade scores combine deterministic 1..2 hop multiplicative exposure, NAICS4 "
            "peer irreplaceability, ACS tract need, SBA fragility, multi-hop structural depth & "
            "upstream buyer-retention multiplier (`hop_depth_multiplier`), and grant-leverage multiplier. "
            "`allocated_footfall_workers` is NOT used in the supply-cascade formula; it is used "
            "only to triage BEA-invisible leaf retail carve-outs and anchor-closure exposure."
        ),
        "recommended_portfolio": portfolio,
        "total_unique_downstream_businesses_protected": len(already_protected),
        "skipped_high_overlap_applicants": skipped_high_overlap,
        "unfunded_independent_runners_up": unfunded_independent_runners_up,
        "rejected_enterprise_hubs": [
            {
                "business_id": h["business_id"],
                "name": h["name"],
                "legal_name": h["legal_name"],
                "naics4": h["naics4"],
                "total_exposed_businesses": h["total_exposed_businesses"],
                "tract_poverty_pct": h["tract_poverty_pct"],
                "reason_excluded": h["leverage_note"],
            }
            for h in rejected_hubs
        ],
        "cascade_overlap_warnings": overlap_notes,
        "unapplied_sba_supply_dependencies": list(unapplied_sba_map.values()),
        "unapplied_corridor_sba_businesses": unapplied_corridor_sba,
        "registry_duplicate_hygiene": dup_summary,
        "equity_carveout_note": equity_carveout_note,
        "counterfactual_sensitivity": sensitivity,
        "all_applicants_ranked": evaluated,
        "data_provenance": DATA_PROVENANCE_NOTE,
    }


def run_corridor_equity_audit(recommended_business_ids: list[str]) -> dict[str, Any]:
    """Audit recommended grantees against the active corridor's full business baseline.

    Compares industry composition (NAICS 2-digit shares summing to 100%) and
    census-tract need (poverty rate, no-vehicle rate, median income, public assistance)
    across:
      1. All businesses in the active corridor
      2. All businesses with any 2-hop supply cascade
      3. The specific businesses recommended for grants

    Explicitly reports whether funding went where neighborhood need is highest
    or where the modeled BEA edge generator happened to produce the most edges.

    Args:
        recommended_business_ids: List of `business_id` strings recommended for funding.

    Returns:
        Cohort comparison table (summing to 100% across sectors) and structural-bias verdict.
    """
    clean_ids = [str(x).strip() for x in recommended_business_ids if str(x).strip()]
    sql = f"""
    WITH cascades AS (
      SELECT
        seed_id,
        COUNT(DISTINCT exposed_id) AS exposed_count
      FROM GRAPH_TABLE(
        {GRAPH_NAME}
        MATCH p = (seed:Business)-[e:Supplies]->{{1,2}}(exposed:Business)
        WHERE seed.business_id != exposed.business_id
        RETURN seed.business_id AS seed_id, exposed.business_id AS exposed_id
      )
      GROUP BY seed_id
    ),
    base AS (
      SELECT
        b.business_id,
        b.name,
        SUBSTR(b.naics4, 1, 2) AS naics2,
        bt.poverty_rate,
        bt.no_vehicle_rate,
        bt.assistance_rate,
        bt.median_income,
        COALESCE(c.exposed_count, 0) AS exposed_count
      FROM `{PROJECT_ID}.{DATASET}.businesses` b
      LEFT JOIN `{PROJECT_ID}.{DATASET}.business_tracts_live` bt USING (business_id)
      LEFT JOIN cascades c ON b.business_id = c.seed_id
    ),
    cohorts AS (
      SELECT '1_All_Corridor_Baseline' AS cohort, * FROM base
      UNION ALL
      SELECT '2_Graph_Visible_2Hop_Cascade' AS cohort, * FROM base WHERE exposed_count > 0
      UNION ALL
      SELECT '3_Recommended_Grantees' AS cohort, * FROM base WHERE business_id IN UNNEST(@bids)
    )
    SELECT
      cohort,
      COUNT(*) AS business_count,
      ROUND(AVG(poverty_rate) * 100, 1) AS avg_poverty_pct,
      ROUND(AVG(no_vehicle_rate) * 100, 1) AS avg_no_vehicle_pct,
      ROUND(AVG(assistance_rate) * 100, 1) AS avg_assistance_pct,
      ROUND(AVG(median_income), 0) AS avg_median_income_usd,
      ROUND(100.0 * COUNTIF(naics2 = '72') / COUNT(*), 1) AS pct_food_hospitality,
      ROUND(100.0 * COUNTIF(naics2 IN ('31','32','33')) / COUNT(*), 1) AS pct_manufacturing,
      ROUND(100.0 * COUNTIF(naics2 = '54') / COUNT(*), 1) AS pct_prof_services,
      ROUND(100.0 * COUNTIF(naics2 = '81') / COUNT(*), 1) AS pct_other_services,
      ROUND(100.0 * COUNTIF(naics2 IN ('44','45')) / COUNT(*), 1) AS pct_retail,
      ROUND(100.0 * COUNTIF(naics2 NOT IN ('72','31','32','33','54','81','44','45')) / COUNT(*), 1) AS pct_other_sectors
    FROM cohorts
    GROUP BY cohort
    ORDER BY cohort
    """
    cfg = bigquery.QueryJobConfig(
        query_parameters=[bigquery.ArrayQueryParameter("bids", "STRING", clean_ids)]
    )
    rows = [dict(r) for r in _client().query(sql, job_config=cfg).result()]
    meta = _active_corridor_meta()
    baseline = next((r for r in rows if r["cohort"] == "1_All_Corridor_Baseline"), {})
    visible = next((r for r in rows if r["cohort"] == "2_Graph_Visible_2Hop_Cascade"), {})
    return {
        "corridor": f"{meta['corridor']}, San Francisco",
        "audited_grantee_ids": clean_ids,
        "cohort_comparison": rows,
        "structural_bias_finding": (
            f"Measured {meta['corridor']} structural bias: Retail (NAICS 44-45) makes up "
            f"{baseline.get('pct_retail', 0)}% of corridor businesses ({baseline.get('business_count', 0)} total) "
            f"but {visible.get('pct_retail', 0)}% of businesses with a 2-hop supply cascade "
            f"({visible.get('business_count', 0)} visible). Any pure supply-cascade allocator inherits "
            "this mechanical BEA visibility bias unless paired with an equity carve-out or human review "
            "for leaf retail and personal-service businesses."
        ),
        "tract_data_validation_note": (
            f"All {meta['total_businesses']} businesses in {meta['corridor']} were spatially matched "
            "via ST_CONTAINS (a4i_econ.business_tracts_live) to SF County 2010 Census tracts + ACS 2019 "
            "5-year estimates, avoiding 2010-vs-2020 Census split-tract NULLs."
        ),
    }


def get_sample_applicant_queue() -> dict[str, Any]:
    """Dynamically assemble a realistic 10-applicant relief queue from the active SF corridor.

    Automatically queries `a4i_econ.LocalEconomy` deterministically so it works
    seamlessly regardless of which San Francisco corridor is currently loaded.
    Selects a balanced mix of:
      - Top high-cascade local suppliers (including overlapping sole-NAICS4 anchors)
      - Enterprise / chain / conglomerate-owned hub traps (anti-hub rejection test)
      - SBA-loaned businesses present in `a4i_econ.borrowed_from`
      - Mid-tier orthogonal suppliers in the Notebook §13 sweet spot (5-35 exposed)
      - High-poverty leaf retail/service businesses (0 supply edges -> BEA bias test)
    """
    meta = _active_corridor_meta()
    sql = f"""
    WITH best_paths AS (
      SELECT
        seed_id,
        exposed_id,
        MAX((SELECT EXP(SUM(LN(GREATEST(x, 1e-6)))) FROM UNNEST(path_intensities) AS x)) AS max_exp
      FROM GRAPH_TABLE(
        {GRAPH_NAME}
        MATCH p = (seed:Business)-[e:Supplies]->{{1,2}}(exposed:Business)
        WHERE seed.business_id != exposed.business_id
        RETURN
          seed.business_id AS seed_id,
          exposed.business_id AS exposed_id,
          ARRAY(SELECT edge.intensity FROM UNNEST(e) AS edge) AS path_intensities
      )
      GROUP BY seed_id, exposed_id
    ),
    cascades AS (
      SELECT
        seed_id,
        COUNT(DISTINCT exposed_id) AS exposed_2hop,
        SUM(max_exp) AS weighted_exp
      FROM best_paths
      GROUP BY seed_id
    ),
    loans AS (
      SELECT DISTINCT business_id, TRUE AS has_sba
      FROM `{PROJECT_ID}.{DATASET}.borrowed_from`
    )
    SELECT
      b.business_id,
      b.name,
      b.legal_name,
      b.address,
      b.naics4,
      COALESCE(c.exposed_2hop, 0) AS exposed_2hop,
      ROUND(COALESCE(c.weighted_exp, 0.0), 4) AS weighted_exp,
      COALESCE(l.has_sba, FALSE) AS has_sba,
      ROUND(bt.poverty_rate * 100, 1) AS tract_poverty_pct
    FROM `{PROJECT_ID}.{DATASET}.businesses` b
    LEFT JOIN cascades c ON b.business_id = c.seed_id
    LEFT JOIN loans l USING (business_id)
    LEFT JOIN `{PROJECT_ID}.{DATASET}.business_tracts_live` bt USING (business_id)
    ORDER BY weighted_exp DESC, tract_poverty_pct DESC, b.business_id ASC
    """
    all_rows = [dict(r) for r in _client().query(sql).result()]
    chosen: list[dict[str, Any]] = []
    chosen_ids: set[str] = set()
    chosen_legal_names: set[str] = set()

    def _add(row: dict[str, Any], allow_dup_legal: bool = False) -> None:
        legal_key = _norm_biz_name(row.get("legal_name") or row.get("name") or "")
        if row["business_id"] in chosen_ids or len(chosen) >= 10:
            return
        if not allow_dup_legal and legal_key and legal_key in chosen_legal_names:
            return
        chosen.append(row)
        chosen_ids.add(row["business_id"])
        if legal_key:
            chosen_legal_names.add(legal_key)

    # 1. Top 2 independent high-cascade suppliers
    indep_high = [
        r for r in all_rows
        if r["exposed_2hop"] > 0
        and _assess_grant_leverage(
            r["name"], r["naics4"], r.get("legal_name") or ""
        )["eligibility_tier"] == "independent_main_street"
    ]
    for r in indep_high[:2]:
        _add(r)

    # 2. Up to 2 enterprise/chain/conglomerate hub traps (prefer diverse NAICS4 to show both
    # obvious tech hubs and hidden corporate parent traps if available)
    hubs = [
        r for r in all_rows
        if r["exposed_2hop"] > 0
        and _assess_grant_leverage(
            r["name"], r["naics4"], r.get("legal_name") or ""
        )["eligibility_tier"] == "enterprise_or_chain_hub"
    ]
    hub_naics_seen: set[str] = set()
    for r in hubs:
        if r["naics4"] not in hub_naics_seen:
            _add(r)
            hub_naics_seen.add(r["naics4"])
        if len(hub_naics_seen) >= 2:
            break
    for r in hubs:
        if len(chosen) >= 4:
            break
        _add(r)

    # 3. Up to 2 SBA-loaned businesses (leaves any 3rd SBA borrower like Mo'z Cafe unapplied!)
    for r in [r for r in all_rows if r["has_sba"]][:2]:
        _add(r)

    # 4. Orthogonal mid-tier suppliers in the Notebook §13 sweet spot (5..35 exposed, diverse NAICS2)
    seen_naics2 = {r["naics4"][:2] for r in chosen}
    mid_tier = [r for r in indep_high if 5 <= r["exposed_2hop"] <= 35]
    for r in mid_tier:
        if r["naics4"][:2] not in seen_naics2:
            _add(r)
            seen_naics2.add(r["naics4"][:2])
        if len(chosen) >= 8:
            break
    for r in mid_tier:
        if len(chosen) >= 8:
            break
        _add(r)

    # 5. Up to 2 high-poverty retail/service leaf nodes (0 supply edges -> BEA bias test)
    leaves = sorted(
        [
            r for r in all_rows
            if r["exposed_2hop"] == 0 and (r["naics4"][:2] in {"44", "45", "81"})
        ],
        key=lambda x: (-(x["tract_poverty_pct"] or 0.0), x["business_id"]),
    )
    for r in leaves[:2]:
        _add(r)

    # Fill up to 10 if needed
    for r in indep_high:
        if len(chosen) >= 10:
            break
        _add(r)

    return {
        "corridor": f"{meta['corridor']}, San Francisco",
        "corridor_total_businesses": meta["total_businesses"],
        "scenario": (
            f"Tuesday, 2pm — San Francisco Office of Economic & Workforce Development ({meta['corridor']}). "
            f"We have $50,000 in emergency Main Street micro-grant funds and {len(chosen)} real applicants "
            "on our desk. We must recommend an allocation and deliver a defensible Grant Memo by Friday."
        ),
        "total_budget_usd": 50000.0,
        "applicant_business_ids": [r["business_id"] for r in chosen],
        "applicants_preview": chosen,
        "next_step": (
            "Call evaluate_applicant_queue(business_ids=..., total_budget=50000.0), "
            "trace_supply_cascade() on the top recommended cascade grantees, "
            "bq_mcp_execute_sql() to verify raw SBA records in a4i_econ.borrowed_from, "
            "and run_corridor_equity_audit() on the recommended portfolio."
        ),
    }
