-- Step 1: Data Quality, Graph Key & Duplicate-Registration Validation (a4i_econ)
-- BigQuery Property Graphs do not enforce unique element keys at runtime;
-- duplicate keys silently multiply paths. Run this before creating the graph.
-- Also checks for duplicate business registrations (Notebook Section 11) and
-- 100% spatial tract coverage via business_tracts_live.

SELECT 'businesses' AS check_name, COUNT(*) AS row_count, COUNT(DISTINCT business_id) AS distinct_keys
FROM `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.businesses`
UNION ALL
SELECT 'duplicate_name_groups', COUNT(*), COALESCE(SUM(cnt - 1), 0)
FROM (
  SELECT LOWER(REGEXP_REPLACE(name, r'[^a-zA-Z0-9 ]', '')) AS norm_name, COUNT(*) AS cnt
  FROM `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.businesses`
  GROUP BY norm_name
  HAVING COUNT(*) > 1
)
UNION ALL
SELECT 'employer_blocks', COUNT(*), COUNT(DISTINCT block_id)
FROM `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.employer_blocks`
UNION ALL
SELECT 'supplies', COUNT(*), COUNT(DISTINCT edge_id)
FROM `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.supplies`
UNION ALL
SELECT 'draws_footfall_from', COUNT(*), COUNT(DISTINCT edge_id)
FROM `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.draws_footfall_from`
UNION ALL
SELECT 'supplies_orphan_src', COUNT(*), 0
FROM `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.supplies` s
LEFT JOIN `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.businesses` b ON s.supplier_id = b.business_id
WHERE b.business_id IS NULL
UNION ALL
SELECT 'supplies_orphan_dst', COUNT(*), 0
FROM `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.supplies` s
LEFT JOIN `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.businesses` b ON s.buyer_id = b.business_id
WHERE b.business_id IS NULL
UNION ALL
SELECT 'supplies_self_loops', COUNT(*), 0
FROM `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.supplies`
WHERE supplier_id = buyer_id
UNION ALL
SELECT 'footfall_orphan_blk', COUNT(*), 0
FROM `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.draws_footfall_from` f
LEFT JOIN `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.employer_blocks` e ON f.block_id = e.block_id
WHERE e.block_id IS NULL
UNION ALL
SELECT 'footfall_orphan_biz', COUNT(*), 0
FROM `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.draws_footfall_from` f
LEFT JOIN `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.businesses` b ON f.business_id = b.business_id
WHERE b.business_id IS NULL
UNION ALL
SELECT 'tracts_unmatched', COUNT(*), 0
FROM `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.businesses` b
LEFT JOIN `qwiklabs-gcp-00-e1b96ca01f80.a4i_econ.business_tracts_live` bt USING (business_id)
WHERE bt.tract_geo_id IS NULL;
