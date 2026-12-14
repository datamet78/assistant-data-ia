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
--   - au moins 5 ventes par ligne (secret statistique) : une médiane sur
--     2 ventes ne veut rien dire, et aucune vente individuelle ne peut être
--     retrouvée derrière un agrégat ;
--   - annee_complete = false pour 2021 (second semestre seulement) : l'IA doit
--     le signaler plutôt que conclure à une baisse du marché ;
--   - aucune donnée identifiante (ni adresse, ni parcelle, ni vente unitaire).
-- Exemple : appartements à Versailles en 2024 → 6 585 €/m² (730 ventes,
-- quartiles 5 312 – 7 747 €/m²).
-- Workgroup : dataia-etl.
-- =============================================================================
CREATE TABLE dataia.gold_prix_m2_commune
WITH (
  format            = 'PARQUET',
  write_compression = 'SNAPPY',
  external_location = 's3://${lake_bucket}/gold/prix_m2_commune/'
) AS
SELECT
  annee,
  annee >= 2022                           AS annee_complete,
  departement,
  code_commune,
  nom_commune,
  type_bien,
  count(*)                                AS nb_ventes,
  round(approx_percentile(prix_m2, 0.5))  AS prix_m2_median,
  round(approx_percentile(prix_m2, 0.25)) AS prix_m2_q1,
  round(approx_percentile(prix_m2, 0.75)) AS prix_m2_q3,
  round(approx_percentile(prix, 0.5))     AS prix_median,
  round(approx_percentile(surface, 0.5))  AS surface_mediane
FROM dataia.gold_ventes_logement
GROUP BY annee, departement, code_commune, nom_commune, type_bien
HAVING count(*) >= 5
