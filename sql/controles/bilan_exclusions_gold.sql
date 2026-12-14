-- =============================================================================
-- CONTRÔLE QUALITÉ — bilan des exclusions de gold, par département
-- -----------------------------------------------------------------------------
-- Pour chaque vente de silver, indique pourquoi elle est gardée ou écartée.
-- Les colonnes doivent s'additionner pour redonner ventes_total
-- (rapprochement : aucune vente perdue ni comptée deux fois).
-- Résultat du 14/12/2026 (bornes 9 m², 500 – 50 000 €/m²) :
--   75 : 184 470 ventes, 133 851 gardées (72,6 %)
--   78 :  93 066 ventes,  73 361 gardées (78,8 %)
--   92 : 105 604 ventes,  83 411 gardées (79,0 %)
-- Workgroup : dataia-analytics.
-- =============================================================================
WITH par_vente AS (
  SELECT
    id_mutation,
    arbitrary(departement)          AS departement,
    max(valeur_fonciere)            AS prix,
    count(DISTINCT valeur_fonciere) AS nb_prix,
    count(DISTINCT code_commune)    AS nb_communes,
    count(DISTINCT CASE WHEN type_local IN ('Appartement', 'Maison')
          THEN concat(type_local, '|', cast(surface_reelle_bati AS varchar),
                      '|', cast(nombre_pieces AS varchar)) END)  AS nb_logements,
    max(CASE WHEN type_local IN ('Appartement', 'Maison') THEN surface_reelle_bati END) AS surface
  FROM dataia.silver_dvf
  GROUP BY id_mutation
),
coherentes AS (
  SELECT *, (nb_logements = 1 AND nb_prix = 1 AND nb_communes = 1) AS est_coherente
  FROM par_vente
)
SELECT
  departement,
  count(*)                                                        AS ventes_total,
  count_if(nb_logements = 0)                                      AS sans_logement,
  count_if(nb_logements > 1)                                      AS plusieurs_logements,
  count_if(nb_logements = 1 AND NOT est_coherente)                AS incoherentes,
  count_if(est_coherente AND (surface IS NULL OR surface < 9))    AS moins_de_9m2,
  count_if(est_coherente AND surface >= 9 AND prix / surface < 500)   AS prix_m2_sous_500,
  count_if(est_coherente AND surface >= 9 AND prix / surface > 50000) AS prix_m2_sur_50000,
  count_if(est_coherente AND surface >= 9
           AND prix / surface BETWEEN 500 AND 50000)              AS gardees
FROM coherentes
GROUP BY departement
ORDER BY departement
