-- =============================================================================
-- GOLD — gold_prix_m2_commune  (table destinée à l'IA, étape 3)
-- -----------------------------------------------------------------------------
-- Source : dataia.gold_ventes_logement
-- Cible  : s3://${lake_bucket}/gold/prix_m2_commune/  (Parquet)
-- Grain  : UNE ligne = une commune × une année × un type de bien
--          (à Paris, une « commune » = un arrondissement)
--
-- Choix :
--   - médianes et quartiles plutôt que moyennes : robustes aux ventes extrêmes ;
--   - calcul EXACT (décidé le 15/12/2026) : approx_percentile donnait des
--     valeurs qui variaient d'une reconstruction à l'autre (ex. Versailles
--     2024 : 6 585 puis 6 632 €/m² pour les mêmes 730 ventes), ce qui gênait
--     les tests et l'évaluation de l'IA. Méthode : interpolation linéaire entre
--     les deux valeurs encadrantes (identique à percentile_cont en SQL standard,
--     PERCENTILE.INCLUS d'Excel ou numpy par défaut). Médiane d'un nombre pair
--     de ventes = moyenne des deux du milieu ;
--   - au moins 5 ventes par ligne (secret statistique) : une médiane sur
--     2 ventes ne veut rien dire, et aucune vente individuelle ne peut être
--     retrouvée derrière un agrégat ;
--   - annee_complete = false pour 2021 (second semestre seulement) : l'IA doit
--     le signaler plutôt que conclure à une baisse du marché ;
--   - aucune donnée identifiante (ni adresse, ni parcelle, ni vente unitaire).
-- Workgroup : dataia-etl.
--
-- Comment fonctionne le calcul exact (Athena n'a pas de percentile exact) :
--   1. « rangs » : dans chaque groupe (année × commune × type), on numérote
--      les ventes de 1 à n par prix au m² croissant (row_number), de même par
--      prix et par surface, et on calcule la position cherchée :
--      pos = 1 + p × (n − 1)   (p = 0,25 ; 0,5 ; 0,75).
--      Ex. n = 730, médiane : pos = 365,5 → entre la 365e et la 366e vente.
--   2. « poids » : chaque vente reçoit un poids : 1 − fraction si son rang est
--      la partie entière de pos, fraction si c'est le rang suivant, 0 sinon.
--   3. le percentile = somme(valeur × poids) dans le groupe.
-- =============================================================================
CREATE TABLE dataia.gold_prix_m2_commune
WITH (
  format            = 'PARQUET',
  write_compression = 'SNAPPY',
  external_location = 's3://${lake_bucket}/gold/prix_m2_commune/'
) AS
WITH rangs AS (
  SELECT
    annee, departement, code_commune, nom_commune, type_bien, prix_m2, prix, surface,
    count(*) OVER (PARTITION BY annee, code_commune, type_bien)                        AS n,
    row_number() OVER (PARTITION BY annee, code_commune, type_bien ORDER BY prix_m2)  AS r_m2,
    row_number() OVER (PARTITION BY annee, code_commune, type_bien ORDER BY prix)     AS r_prix,
    row_number() OVER (PARTITION BY annee, code_commune, type_bien ORDER BY surface)  AS r_surface
  FROM dataia.gold_ventes_logement
),
positions AS (
  SELECT *,
    1 + 0.25 * (n - 1) AS pos_q1,
    1 + 0.5  * (n - 1) AS pos_med,
    1 + 0.75 * (n - 1) AS pos_q3
  FROM rangs
),
poids AS (
  SELECT *,
    CASE WHEN r_m2 = floor(pos_med)          THEN 1 - (pos_med - floor(pos_med))
         WHEN r_m2 = floor(pos_med) + 1      THEN pos_med - floor(pos_med)
         ELSE 0 END                                                   AS w_m2_med,
    CASE WHEN r_m2 = floor(pos_q1)           THEN 1 - (pos_q1 - floor(pos_q1))
         WHEN r_m2 = floor(pos_q1) + 1       THEN pos_q1 - floor(pos_q1)
         ELSE 0 END                                                   AS w_m2_q1,
    CASE WHEN r_m2 = floor(pos_q3)           THEN 1 - (pos_q3 - floor(pos_q3))
         WHEN r_m2 = floor(pos_q3) + 1       THEN pos_q3 - floor(pos_q3)
         ELSE 0 END                                                   AS w_m2_q3,
    CASE WHEN r_prix = floor(pos_med)        THEN 1 - (pos_med - floor(pos_med))
         WHEN r_prix = floor(pos_med) + 1    THEN pos_med - floor(pos_med)
         ELSE 0 END                                                   AS w_prix_med,
    CASE WHEN r_surface = floor(pos_med)     THEN 1 - (pos_med - floor(pos_med))
         WHEN r_surface = floor(pos_med) + 1 THEN pos_med - floor(pos_med)
         ELSE 0 END                                                   AS w_surface_med
  FROM positions
)
SELECT
  annee,
  annee >= 2022                                 AS annee_complete,
  departement,
  code_commune,
  arbitrary(nom_commune)                        AS nom_commune,
  type_bien,
  count(*)                                      AS nb_ventes,
  round(sum(prix_m2 * w_m2_med))                AS prix_m2_median,
  round(sum(prix_m2 * w_m2_q1))                 AS prix_m2_q1,
  round(sum(prix_m2 * w_m2_q3))                 AS prix_m2_q3,
  round(sum(prix * w_prix_med))                 AS prix_median,
  cast(round(sum(surface * w_surface_med)) AS bigint) AS surface_mediane
FROM poids
GROUP BY annee, departement, code_commune, type_bien
HAVING count(*) >= 5
