-- =============================================================================
-- GOLD — gold_ventes_logement
-- -----------------------------------------------------------------------------
-- Source : dataia.silver_dvf
-- Cible  : s3://${lake_bucket}/gold/ventes_logement/  (Parquet)
-- Grain  : UNE ligne = UNE vente d'UN SEUL logement (appartement ou maison)
--
-- Règles métier (mesurées et justifiées le 14/12/2026, voir ADR 0002) :
--   - regroupement par id_mutation : le prix (répété sur chaque ligne d'une
--     vente) n'est compté qu'une fois ;
--   - un seul logement DISTINCT par vente : une maison répétée sur plusieurs
--     parcelles compte pour une ; les ventes de plusieurs logements (immeuble
--     en bloc) sont écartées, faute de pouvoir répartir le prix ;
--   - vente cohérente : un seul prix et une seule commune ;
--   - surface >= 9 m² (seuil de décence ; les chambres de service forment un
--     marché à part) ;
--   - prix au m² entre 500 € (en dessous : viager, démembrement de propriété,
--     cessions symboliques, erreurs) et 50 000 € (au-delà : surfaces mal
--     saisies ; le luxe parisien réel reste inclus).
-- Bilan : environ 72 % (Paris) à 79 % (78, 92) des ventes de silver retenues ;
-- 290 623 ventes au total (2021-2025). L'exclusion principale (~1 vente sur 5)
-- concerne des ventes sans logement (parkings, commerces, terrains).
-- Workgroup : dataia-etl.
-- =============================================================================
CREATE TABLE dataia.gold_ventes_logement
WITH (
  format            = 'PARQUET',
  write_compression = 'SNAPPY',
  external_location = 's3://${lake_bucket}/gold/ventes_logement/'
) AS
WITH par_vente AS (
  SELECT
    id_mutation,
    min(date_mutation)              AS date_mutation,
    arbitrary(annee)                AS annee,
    arbitrary(departement)          AS departement,
    arbitrary(code_commune)         AS code_commune,
    arbitrary(nom_commune)          AS nom_commune,
    max(valeur_fonciere)            AS prix,
    count(DISTINCT valeur_fonciere) AS nb_prix,
    count(DISTINCT code_commune)    AS nb_communes,
    -- logements DISTINCTS : type + surface + pièces
    count(DISTINCT CASE WHEN type_local IN ('Appartement', 'Maison')
          THEN concat(type_local, '|', cast(surface_reelle_bati AS varchar),
                      '|', cast(nombre_pieces AS varchar)) END)       AS nb_logements,
    max(CASE WHEN type_local IN ('Appartement', 'Maison') THEN type_local END)          AS type_bien,
    max(CASE WHEN type_local IN ('Appartement', 'Maison') THEN surface_reelle_bati END) AS surface,
    max(CASE WHEN type_local IN ('Appartement', 'Maison') THEN nombre_pieces END)       AS nb_pieces,
    count(CASE WHEN type_local = 'Dépendance' THEN 1 END)                               AS nb_lignes_dependance
  FROM dataia.silver_dvf
  GROUP BY id_mutation
)
SELECT
  id_mutation,
  date_mutation,
  annee,
  departement,
  code_commune,
  nom_commune,
  type_bien,
  prix,
  surface,
  nb_pieces,
  round(prix / surface)    AS prix_m2,
  nb_lignes_dependance > 0 AS avec_dependance
FROM par_vente
WHERE nb_logements = 1
  AND nb_prix = 1
  AND nb_communes = 1
  AND surface >= 9
  AND prix / surface BETWEEN 500 AND 50000
