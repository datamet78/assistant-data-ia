-- =============================================================================
-- CONTRÔLE QUALITÉ — silver_dvf
-- -----------------------------------------------------------------------------
-- Renvoie UNE ligne par anomalie détectée : 0 ligne = contrôle réussi.
-- Exécuté par le workflow juste après la reconstruction de silver : si une
-- ligne revient, le workflow s'arrête, gold n'est pas reconstruit, et une
-- alerte est envoyée.
-- Workgroup : dataia-etl (dans le workflow) ou dataia-analytics (à la main).
-- =============================================================================
SELECT 'table vide' AS anomalie, cast(0 AS bigint) AS nb
FROM (SELECT count(*) AS n FROM dataia.silver_dvf) t
WHERE t.n = 0

UNION ALL
SELECT 'departement hors perimetre', count(*)
FROM dataia.silver_dvf
WHERE departement NOT IN ('75', '78', '92')
HAVING count(*) > 0

UNION ALL
SELECT 'nature de mutation autre que Vente', count(*)
FROM dataia.silver_dvf
WHERE nature_mutation <> 'Vente'
HAVING count(*) > 0

UNION ALL
SELECT 'prix absent ou non positif', count(*)
FROM dataia.silver_dvf
WHERE valeur_fonciere IS NULL OR valeur_fonciere <= 0
HAVING count(*) > 0

UNION ALL
SELECT 'date absente ou hors periode', count(*)
FROM dataia.silver_dvf
WHERE date_mutation IS NULL
   OR date_mutation < DATE '2021-01-01'
   OR date_mutation > current_date
HAVING count(*) > 0

UNION ALL
SELECT 'moins de 5 annees presentes', count(DISTINCT annee)
FROM dataia.silver_dvf
HAVING count(DISTINCT annee) < 5
