# ADR 0002 — Data lake : données DVF, ingestion et transformations

- **Statut :** accepté
- **Date :** 2026-12-06 (complétée le 2026-12-14)

## Contexte
L'étape 2 doit alimenter le data lake avec des données publiques réelles, les organiser en zones bronze / silver / gold et les rendre interrogeables en SQL. Ces données serviront ensuite aux questions en français (étape 3). Contraintes : coût de quelques dollars par mois, Région `eu-north-1`, tout déployé par le pipeline.

## Décisions

### 1. Jeu de données : DVF géolocalisées (Etalab, data.gouv.fr)
Ventes immobilières en France : date, prix, type de bien, surface, nombre de pièces, commune, coordonnées.
**Pourquoi :** CSV propre (séparateur virgule, UTF-8), un fichier compressé par année (environ 70 à 135 Mo), mise à jour deux fois par an (avril et octobre), questions métier naturelles (« prix médian au m² à Versailles en 2024 ? »).
**Accès :** les fichiers sont découverts via l'API publique de data.gouv.fr, qui liste les ressources du jeu avec leur date de mise à jour ; le téléchargement se fait par le lien stable `https://www.data.gouv.fr/datasets/r/<identifiant de ressource>`. Aucune URL n'est écrite en dur : si data.gouv.fr publie un nouveau fichier, l'ingestion le trouve seule.
**Écartés :**
- *DVF brut (DGFiP)* : format texte avec séparateur `|`, fichiers nationaux volumineux, colonnes peu lisibles.
- *DVF+ (Cerema)* : plus riche, mais distribué sous forme de base de données, trop lourd pour démarrer.
- *Données d'énergie* : intéressantes, à ajouter plus tard comme second jeu.

### 2. Périmètre : 3 départements, 5 années
Départements **78, 92 et 75** ; années **2021 à 2025**. Le périmètre est un paramètre de configuration : on l'élargit sans changer le code. Élargir le périmètre demande de modifier la requête silver, son contrôle qualité et les prompts de l'assistant, mais pas de retélécharger les données.
**Où s'applique le filtre :** les fichiers étant nationaux, la zone **bronze garde le fichier national tel quel** (principe du brut : on ne modifie rien à l'arrivée) ; le filtre sur les départements est appliqué lors du passage en **silver**, par la requête Athena.
**Pourquoi :** bronze reste une copie fidèle de la source (on peut tout reconstruire sans retélécharger), et élargir le périmètre ne demande qu'une nouvelle transformation. Volumes et coûts restent négligeables : environ 0,5 Go en bronze (moins de 2 centimes par mois de stockage), quelques Mo en silver et gold.

### 3. Organisation du data lake
Un seul bucket (`dataia-<compte>-lake`), trois préfixes, partitions au format `clé=valeur` (reconnues automatiquement par Glue et Athena) :

| Zone | Contenu | Format | Exemple de chemin |
|---|---|---|---|
| bronze | fichiers nationaux tels que téléchargés | CSV compressé | `bronze/source=data-gouv/dataset=dvf/ingestion_date=2026-12-06/dvf_2024.csv.gz` |
| silver | données nettoyées et typées | Parquet | `silver/dvf/annee=2024/departement=78/…parquet` |
| gold | agrégats prêts à l'usage (schéma en étoile) | Parquet | `gold/fait_ventes/…`, `gold/dim_commune/…` |
| gold | ventes fiables et agrégats par commune | Parquet | `gold/ventes_logement/…`, `gold/prix_m2_commune/…` |

S3 n'a pas de vrais dossiers : les « zones » sont des débuts de noms d'objets (préfixes). Les droits, les règles de cycle de vie et les tables Athena s'appliquent par préfixe ; par exemple, la Lambda d'ingestion n'a le droit d'écrire que sous `bronze/`.
**Écartés :**
- *Un bucket par zone* : droits, chiffrement et cycle de vie propres à chaque zone, mais trois fois plus de ressources et de politiques, sans bénéfice à cette échelle (une personne, un environnement).
- *Un bucket ou un compte AWS par environnement (dev / prod)* : la pratique attendue pour un vrai client ; inutile ici avec un seul environnement. Le multi-comptes demanderait aussi d'activer les fonctionnalités avancées du compte.
- *Tables Iceberg (S3 Tables)* : mises à jour ligne par ligne et retour dans le temps, mais davantage de concepts à maîtriser d'un coup ; à reconsidérer si les données doivent être corrigées en place.

### 4. Ingestion : Lambda Python, première étape du workflow mensuel
Une Lambda interroge l'API de data.gouv.fr, repère les fichiers annuels du périmètre et télécharge ceux qui sont nouveaux ou ont été mis à jour, en les envoyant directement vers bronze (en flux, sans tout charger en mémoire). Elle est lancée **une fois par mois** par le workflow (voir 5 bis) : les données changent deux fois par an, et une exécution qui ne trouve rien de nouveau ne fait rien (comparaison de la date de mise à jour annoncée par l'API avec celle enregistrée lors du dernier téléchargement).
**Écartés :**
- *Glue Python Shell* : facturé à la minute avec un minimum, surdimensionné pour télécharger quelques fichiers.
- *EC2 avec cron* : un serveur qui tourne en permanence pour quelques minutes de travail par mois.

### 5. Transformations bronze → silver → gold : SQL avec Athena
- **Bronze** est exposé par une table Glue « externe » `bronze_dvf` (CSV compressés lus sur place, toutes les colonnes en texte, partition `ingestion_date`). Aucune donnée n'est copiée.
- **Silver** est produit par une requête `CREATE TABLE AS SELECT` qui filtre le périmètre (départements, ventes uniquement, prix renseigné), type les colonnes (texte → date, nombre), ne garde que les colonnes utiles, ne retient pour chaque année que le téléchargement le plus récent, et écrit du Parquet partitionné par `annee` et `departement`.
- **Gold** est produit de la même façon à partir de silver (agrégats, schéma en étoile).
- **Reconstruction complète** à chaque exécution (suppression de la table et de ses fichiers, puis recréation) : le traitement est idempotent, sans mise à jour partielle à gérer. À reconsidérer (traitement incrémental par partition) si les volumes grandissent.
- Les requêtes sont des fichiers `.sql` versionnés dans le dépôt et relus en pull request.
- **Gold** est produit de la même façon à partir de silver, en deux tables : les ventes fiables, puis les agrégats par commune. Un schéma en étoile reste une évolution possible.

**Pourquoi :** aucun code ni bibliothèque lourde à empaqueter, transformations lisibles en SQL, coût proportionnel aux données lues (quelques centimes à cette échelle).

**Piège connu des DVF :** une vente (`id_mutation`) peut occuper plusieurs lignes (une par bien : appartement, cave, parking…) et sa `valeur_fonciere` totale est **répétée sur chaque ligne**. Sommer ou moyenner les prix ligne par ligne compterait plusieurs fois la même vente. Gold regroupe donc par `id_mutation` avant tout calcul de prix, et un contrôle qualité le vérifie.
**Écartés :**
- *Lambda avec pandas / pyarrow* : bibliothèques lourdes à empaqueter, limites de mémoire et de durée.
- *Glue ETL (Spark)* : puissant mais coûteux et lent à démarrer pour quelques Mo ; Spark sera pratiqué à l'étape Databricks.

### 5 bis. Orchestration : AWS Step Functions
Un workflow Step Functions enchaîne les étapes : **ingestion (Lambda) → bronze vers silver (Athena) → contrôles qualité (Athena) → silver vers gold (Athena)**. EventBridge Scheduler déclenche le workflow une fois par mois (et non plus la Lambda directement).
**Pourquoi :** chaque étape est visible dans la console, un échec arrête la chaîne au bon endroit (gold n'est jamais publié si les contrôles échouent), les reprises et alertes sont déclaratives, et Step Functions sait lancer une requête Athena et attendre son résultat sans code. Coût négligeable pour une exécution par mois.
**Écarté :** *la Lambda d'ingestion enchaîne elle-même les requêtes Athena* : une ressource de moins, mais la logique d'enchaînement serait cachée dans le code, et un échec au milieu serait difficile à diagnostiquer et à reprendre.

### 6. Catalogue et requêtes : Glue Data Catalog + workgroup Athena dédié
Une base Glue `dataia`, des tables déclarées par Terraform, un workgroup Athena avec :
- un emplacement de résultats dans le bucket du lake (préfixe `athena-results/`, purgé après 7 jours) ;
- une **limite de données lues par requête**, pour qu'une requête mal écrite ne coûte jamais cher.

### 7. Qualité des données
Contrôles automatiques après chaque transformation : prix strictement positifs, dates dans la période attendue, codes département dans le périmètre, absence de doublons sur l'identifiant de mutation. Exécutés comme requêtes Athena ; un échec bloque la publication en gold.

### 8. Conformité (RGPD et conditions d'utilisation DVF)
Les DVF ne contiennent pas de noms, mais décrivent des biens identifiables (adresse, parcelle, prix). Les conditions d'utilisation de la DGFiP interdisent que la réutilisation permette l'indexation par les moteurs de recherche.
**Conséquences :** données hébergées dans l'UE, bucket privé, et la future page web (étape 3) devra empêcher l'indexation (`noindex`) et répondre avec des agrégats plutôt que des ventes individuelles.

### 9. Lake Formation : non retenu pour l'instant (décidé en 2d)
**Choisi :** droits gérés uniquement par IAM ; protection des données sensibles **par conception** (minimisation) : silver ne contient ni adresse, ni parcelle, ni coordonnées ; gold ne contient que des données non identifiantes, et la table destinée à l'IA uniquement des agrégats d'au moins 5 ventes. À l'étape 3, le rôle de l'IA n'aura accès qu'aux tables `gold_*` et au préfixe `gold/`.
**Écarté :** *Lake Formation* (droits par table, colonne, ligne) : un second modèle de droits, des administrateurs à désigner et des interactions délicates avec Terraform et Athena, sans bénéfice pour un usage mono-utilisateur. À activer dès que plusieurs profils aux droits différents consommeront les mêmes tables.

### 10. Une base Glue unique et deux workgroups Athena (décidé en 2d-2e)
- **Une seule base Glue `dataia`**, la zone se lisant dans le nom de la table (`bronze_dvf`, `silver_dvf`, `gold_…`). *Écarté :* une base par zone (`bronze`, `silver`, `gold`), plus fine pour les droits ; à reconsidérer à l'étape 3 si cela simplifie l'accès de l'IA.
- **`dataia-analytics`** (console, IA) : emplacement des résultats **imposé** (`athena-results/`, purgé après 7 jours, anciennes versions comprises).
- **`dataia-etl`** (transformations) : chaque `CREATE TABLE AS SELECT` choisit son emplacement (`silver/…`, `gold/…`). Nécessaire car un workgroup à configuration imposée refuse les CTAS avec `external_location` ; retirer `external_location` aurait fait écrire silver dans `athena-results/`, purgé après 7 jours.
- **Les deux** : limite de 1 Go lu par requête, métriques CloudWatch (coûts séparés par usage).
**Principe :** séparer les usages plutôt qu'affaiblir un garde-fou.

### 11. Définitions métier (mesurées le 14/12/2026)
- **Marché de l'ancien** : silver ne garde que `nature_mutation = 'Vente'` ; les VEFA (neuf sur plan), échanges, adjudications… sont exclus. Effet mesuré en 2024 : −1,7 % de ventes à Paris, −11 % dans les Yvelines, −14 % dans les Hauts-de-Seine (part du neuf plus forte en banlieue). Les réponses doivent préciser « dans l'ancien ».
- **Une vente fiable de logement** (gold) : un seul logement distinct (une maison répétée sur plusieurs parcelles compte pour une), un seul prix, une seule commune, surface ≥ 9 m² (seuil de décence ; les chambres de service forment un marché à part), prix au m² entre 500 € (en dessous : viager, démembrement de propriété, cessions symboliques, erreurs — 3 113 cas à Paris) et 50 000 € (au-delà : surfaces mal saisies ; la borne initiale de 30 000 € écartait 621 ventes de luxe parisiennes réelles).
- **Bilan** : 72,6 % (Paris) à 79 % (78, 92) des ventes de silver retenues, 290 623 ventes au total ; l'exclusion principale (~1 vente sur 5) concerne des ventes sans logement (parkings, commerces, terrains). Les colonnes du bilan s'additionnent exactement au total (rapprochement vérifié).
- **Agrégats** : médianes et quartiles (robustes aux valeurs extrêmes), au moins 5 ventes par case (secret statistique), indicateur `annee_complete` (2021 ne couvre que le second semestre).
- **Validation** : deux ventes connues servent de test de non-régression (`sql/controles/test_gold_cas_connus.sql`) ; le classement des arrondissements parisiens reproduit la hiérarchie connue (6e et 7e en tête vers 14 000 €/m², 19e et 20e en bas vers 8 000 €/m²).

### 12. Gains mesurés de l'architecture médaillon (14/12/2026)
| | Bronze (CSV gz nationaux) | Silver (Parquet partitionné) |
|---|---|---|
| Stockage | 532 Mo | 10 Mo (≈ 53 fois moins) |
| Données lues pour la même requête de comptage | 532 Mo | 3 Mo (≈ 177 fois moins) |
Le coût de transformation (lecture de bronze, ~532 Mo, < 0,3 centime) n'est payé qu'à chaque reconstruction.

### 13. Vérifier la source avant de la décrire
L'en-tête réel des fichiers DVF diffère de la documentation de data.gouv.fr (ordre des colonnes d'adresse, position de `code_departement`, noms `lot1_…`). Pour un CSV, une colonne décalée produit des données silencieusement fausses : la table `bronze_dvf` est déclarée d'après l'en-tête réel, vérifié le 14/12/2026.

## Conséquences
- Le rôle `apply` devra être élargi dans `bootstrap/` : Lambda, Step Functions, EventBridge Scheduler, Glue, Athena, CloudWatch Logs, et IAM limité aux rôles du projet.
- Ajouter un département ou une année se fait par configuration, sans changement de code.
- Les transformations étant du SQL, elles sont versionnées dans le dépôt et relues en pull request comme le reste.
- Ajouter un département demande de modifier quelques fichiers (requête silver, contrôle, prompts) ; bronze contient déjà toute la France.
