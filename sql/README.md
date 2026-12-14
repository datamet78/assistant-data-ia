# Requêtes SQL du data lake (Athena)

Les transformations bronze → silver → gold sont écrites en SQL et exécutées par
Athena (voir ADR 0002). Elles sont versionnées ici et relues en pull request
comme le reste du code.

| Dossier | Contenu | Workgroup Athena |
|---|---|---|
| `silver/` | construction de silver à partir de bronze (CTAS) | `dataia-etl` |
| `gold/` | construction de gold à partir de silver (CTAS) | `dataia-etl` |
| `controles/` | contrôles qualité et tests de non-régression | `dataia-analytics` |

## Conventions
- **Une seule instruction par fichier**, sans rien après le point-virgule
  (Athena n'exécute qu'une instruction à la fois).
- **`${lake_bucket}`** remplace le nom du bucket du data lake. L'orchestration
  (étape 2f) le remplacera automatiquement. Pour lancer un fichier à la main
  dans la console, remplacer `${lake_bucket}` par `dataia-889580843988-lake`.
- **Reconstruction complète** : avant de relancer un `CREATE TABLE AS SELECT`,
  supprimer la table (`DROP TABLE`) ET ses fichiers dans S3
  (`aws s3 rm s3://…/<prefixe>/ --recursive`) : `DROP TABLE` ne supprime que la
  description de la table, pas les fichiers.
- Ordre d'exécution : `silver/silver_dvf.sql` → `gold/gold_ventes_logement.sql`
  → `gold/gold_prix_m2_commune.sql`, puis les contrôles.
