-- =============================================================================
-- TEST DE NON-RÉGRESSION — deux ventes connues, résultat attendu écrit d'avance
-- -----------------------------------------------------------------------------
-- Renvoie UNE ligne par écart constaté : 0 ligne = test réussi.
--   - 2021-710328 (Saint-Germain-en-Laye) : 1 appartement de 88 m² + 3
--     dépendances, prix 375 000 € répété sur 4 lignes → 4 261 €/m², une seule
--     fois, avec_dependance = true ;
--   - 2021-710333 (Galluis) : une maison de 142 m² répétée sur 2 parcelles
--     → 142 m² (et non 284), 3 471 €/m², avec_dependance = false.
-- Workgroup : dataia-analytics.
-- =============================================================================
WITH attendu AS (
  SELECT * FROM (
    VALUES
      ('2021-710328', 'Appartement', 375000.0, 88,  4261.0, true),
      ('2021-710333', 'Maison',      492900.0, 142, 3471.0, false)
  ) AS t (id_mutation, type_bien, prix, surface, prix_m2, avec_dependance)
)
SELECT
  a.id_mutation,
  'attendu : ' || a.type_bien || ' ' || cast(a.surface AS varchar) || ' m2, '
    || cast(a.prix_m2 AS varchar) || ' EUR/m2'  AS attendu,
  CASE WHEN g.id_mutation IS NULL THEN 'vente absente de gold'
       ELSE 'obtenu : ' || g.type_bien || ' ' || cast(g.surface AS varchar) || ' m2, '
            || cast(g.prix_m2 AS varchar) || ' EUR/m2'
  END                                           AS obtenu
FROM attendu a
LEFT JOIN dataia.gold_ventes_logement g ON g.id_mutation = a.id_mutation
WHERE g.id_mutation IS NULL
   OR g.type_bien <> a.type_bien
   OR g.prix <> a.prix
   OR g.surface <> a.surface
   OR g.prix_m2 <> a.prix_m2
   OR g.avec_dependance <> a.avec_dependance
