-- =============================================================================
-- SILVER — silver_dvf
-- -----------------------------------------------------------------------------
-- Source : dataia.bronze_dvf (CSV gz nationaux, toutes colonnes en texte)
-- Cible  : s3://${lake_bucket}/silver/dvf/  (Parquet, partitionné annee/departement)
-- Grain  : une ligne DVF (une vente peut occuper plusieurs lignes : une par bien)
--
-- Ce que fait la requête :
--   1. filtre le périmètre (départements 75, 78, 92) ;
--   2. ne garde, pour chaque fichier annuel, que son téléchargement le plus
--      récent (fonction de fenêtre sur la date d'ingestion) ;
--   3. ne garde que les ventes (nature_mutation = 'Vente') : les VEFA (neuf sur
--      plan), échanges, adjudications… sont exclus → marché de l'ancien ;
--   4. type les colonnes avec try_cast (une valeur mal formée donne NULL au lieu
--      de faire échouer toute la requête) ;
--   5. minimise les données : ni adresse, ni parcelle, ni coordonnées, ni lots
--      (bronze les conserve si besoin).
-- Mesures du 14/12/2026 : 10 Mo en silver (contre 532 Mo lus en bronze) ;
-- une requête de comptage lit 3 Mo au lieu de 532 Mo (≈ 177 fois moins).
-- Workgroup : dataia-etl (écriture dans le lake autorisée).
-- =============================================================================
CREATE TABLE dataia.silver_dvf
WITH (
  format            = 'PARQUET',
  write_compression = 'SNAPPY',
  external_location = 's3://${lake_bucket}/silver/dvf/',
  partitioned_by    = ARRAY['annee', 'departement']
) AS
WITH bronze AS (
  SELECT
    b.*,
    -- année du FICHIER source, lue dans son chemin S3
    regexp_extract("$path", 'dvf_([0-9]{4})\.csv\.gz', 1) AS annee_fichier
  FROM dataia.bronze_dvf b
  WHERE code_departement IN ('75', '78', '92')
),
avec_derniere_ingestion AS (
  SELECT
    *,
    max(ingestion_date) OVER (PARTITION BY annee_fichier) AS derniere_ingestion
  FROM bronze
)
SELECT
  id_mutation,
  try_cast(date_mutation AS date)                              AS date_mutation,
  numero_disposition,
  nature_mutation,
  try_cast(nullif(valeur_fonciere, '') AS double)              AS valeur_fonciere,
  code_postal,
  code_commune,
  nom_commune,
  try_cast(nullif(nombre_lots, '') AS integer)                 AS nombre_lots,
  code_type_local,
  type_local,
  try_cast(nullif(surface_reelle_bati, '') AS integer)         AS surface_reelle_bati,
  try_cast(nullif(nombre_pieces_principales, '') AS integer)   AS nombre_pieces,
  try_cast(nullif(surface_terrain, '') AS integer)             AS surface_terrain,
  ingestion_date,
  -- colonnes de partition : obligatoirement en dernier
  year(try_cast(date_mutation AS date))                        AS annee,
  code_departement                                             AS departement
FROM avec_derniere_ingestion
WHERE ingestion_date = derniere_ingestion
  AND nature_mutation = 'Vente'
  AND try_cast(nullif(valeur_fonciere, '') AS double) > 0
  AND try_cast(date_mutation AS date) IS NOT NULL
