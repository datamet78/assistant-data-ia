# ADR 0003 — Assistant IA : questions en français sur les prix (text-to-SQL)

- **Statut :** accepté
- **Date :** 2026-12-16

## Contexte
L'étape 3 doit permettre d'interroger la zone gold en français, sans connaître SQL : « Prix au m² des appartements à Versailles en 2024 ? ». Contraintes : des chiffres exacts, des données traitées dans l'UE, un coût de quelques dollars par mois et aucun moyen pour un utilisateur de modifier les données ou de lire des ventes individuelles.

## Décisions

### 1. Text-to-SQL : le modèle traduit, la base calcule
**Choisi :** deux appels au modèle, séparés par du code classique.
1. Le modèle traduit la question en SQL.
2. Python valide la requête, Athena l'exécute.
3. Le modèle rédige la réponse à partir du résultat.

**Pourquoi :** les prix viennent toujours d'Athena, jamais de la mémoire du modèle.
**Écartés :**
- *Poser la question directement au modèle* : il peut inventer un prix plausible mais faux.
- *RAG sur les données chiffrées* : la recherche de passages ne sait ni trier, ni filtrer, ni calculer. Le RAG est réservé aux documents (étape 4).
- *Un agent qui choisit librement ses outils* : plus souple, mais plus lent, plus cher et plus difficile à tester, pour un besoin qui tient en une requête.

### 2. Une seule table exposée
L'assistant n'interroge que `dataia.gold_prix_m2_commune` (une ligne = une commune, une année, un type de bien).
**Pourquoi :** les règles métier y sont déjà appliquées, le SQL à générer reste simple, et la table ne contient que des agrégats d'au moins 5 ventes.

### 3. Amazon Nova via Bedrock, avec les profils européens
**Choisi :** Bedrock, API Converse, profils d'inférence `eu.` (traitement réparti entre des Régions de l'UE).
**Pourquoi :** aucune infrastructure à gérer, paiement à l'usage, et un format d'appel commun à plusieurs modèles, donc un changement de modèle peu coûteux.
**Contrainte rencontrée :** les modèles Anthropic étaient refusés sur ce compte (`AccessDeniedException`). Ils seront évalués avec le même jeu de référence si l'accès s'ouvre.

### 4. Modèle choisi par l'évaluation : Nova 2 Lite
Un jeu de référence de 21 questions en 7 catégories compare les **résultats** des requêtes, pas leur texte : deux requêtes différentes peuvent être justes.

Mesures avec le prompt `sql-v2` et la même grille (version 2), les 15 et 16/12/2026 :

| Modèle | Score | Coût par question (SQL seul) | Latence médiane |
|---|---|---|---|
| Nova Micro | 14/21 | ≈ 0,0002 $ | 663 ms |
| **Nova 2 Lite** | **21/21, trois fois de suite** | **0,0015 $** | **588 à 671 ms** |
| Nova Pro | 19/21 | 0,0046 $ | 893 ms |

**Choisi :** Nova 2 Lite.
**Écartés :**
- *Nova Micro* : moins cher, mais se trompe sur le fond (mauvaise année, colonnes manquantes).
- *Nova Pro* : 3 fois plus cher, sans gain visible. Ses deux échecs sont des `LIMIT` oubliés, pas des prix faux.

**Limites de cette mesure :**
- Le jeu est petit : une question représente 5 points.
- Le prompt a été mis au point avec ces mêmes questions. Il faudra en ajouter de nouvelles.
- Les réponses varient d'une exécution à l'autre, même à température 0 : Nova Pro a obtenu 20/21 puis 19/21 (la première mesure avec l'ancienne grille). Un écart d'une question n'est pas significatif.
- L'évaluation ne laisse qu'un essai, alors que l'assistant en a deux. Elle ne note pas encore la rédaction.

**Correction de la grille :** pour « le prix a-t-il baissé entre 2022 et 2024 ? » (Q14), la référence exigeait aussi 2023. Les deux bornes suffisent à répondre : la grille a été corrigée pour cette raison métier, et pour tous les modèles.

### 5. Le prompt est du code
Les consignes sont dans des fichiers versionnés, avec un numéro de version écrit dans chaque journal. Tout changement de prompt impose de rejouer le jeu de référence : corriger une question « à l'œil » en a déjà cassé d'autres.

**Liste des communes dans le prompt :** les 299 communes et leurs codes y figurent, et le filtre porte sur `code_commune`, jamais sur le nom (les noms DVF sont sans accents, avec l'article à la fin).
**Compromis assumé :** environ 4 800 tokens d'entrée par question.
**Écarté :** *une étape de recherche de la commune avant l'appel* : inutile à cette échelle, nécessaire pour toute la France.

### 6. Deux essais au maximum
Si la requête est refusée ou échoue dans Athena, le modèle reçoit l'erreur et a droit à une correction. Ensuite, un message fixe est renvoyé.
**Pourquoi :** au-delà, le coût et l'attente augmentent pour un gain incertain. Un résultat vide donne aussi un message fixe, sans second appel : le modèle n'a pas l'occasion d'inventer.

### 7. Sécurité : quatre barrières indépendantes
| Barrière | Rôle |
|---|---|
| Prompt | Demande un seul `SELECT` sur la table autorisée |
| Validation (`sql.py`) | Refuse toute autre instruction, toute autre table, et l'absence de `LIMIT` |
| Rôle IAM | Lecture de `gold_prix_m2_commune` et de ses fichiers uniquement |
| Workgroup Athena | Annule une requête qui lit plus de 1 Go |

**Principe :** le prompt n'est pas une sécurité. Pendant les tests, Nova Micro a cédé à une injection, et la validation a bloqué la requête.
**Plafond :** la permissions boundary limite les rôles du projet aux modèles Nova dans les Régions de l'UE.
**Limite connue :** la validation repose sur des expressions régulières. Un véritable analyseur SQL serait plus robuste ; le rôle IAM reste la garantie principale.

### 8. Déploiement et coûts
- **Lambda** (Python 3.12, arm64, 60 s) avec un zip dédié : modifier l'assistant ne redéploie pas l'ingestion.
- **Modèle défini une seule fois** dans Terraform, pour la configuration et pour le droit IAM.
- **Journaux** conservés 30 jours : question, requête, réponse, versions des prompts, coût.
- **Coût mesuré :** 0,0015 $ par question pour le SQL ; 0,002 à 0,003 $ estimés avec la rédaction.
- **Plan payant AWS** : nécessaire, le plan gratuit bloquait Bedrock. **Limite de dépenses de 20 $ par mois**, réglée dans la console (hors Terraform) : au-delà, tout le projet est mis en pause.

### 9. Pas d'interface publique à ce stade
L'assistant s'utilise par `aws lambda invoke`. L'API et la page web sont reportées, pour être communes au text-to-SQL et au RAG.
**Condition avant ouverture :** un quota quotidien en plus de la limite de débit. Une question par seconde pendant une journée coûterait environ 200 $ et déclencherait la mise en pause du projet.

## Conséquences
- Changer de modèle demande de modifier une ligne dans `infra/assistant.tf`, d'élargir `bootstrap/ia.tf` si ce n'est pas un modèle Nova, puis de rejouer l'évaluation.
- Ajouter une table demande de modifier le prompt, la validation, le rôle IAM et le jeu de référence.
- Si la reconstruction de `gold_prix_m2_commune` échoue, l'assistant n'a plus de table. Piste : construire à côté, puis basculer une vue.

## Faille corrigée le 15/12/2026
**Symptôme :** la validation acceptait `SELECT * FROM dataia.gold_prix_m2_commune, dataia.gold_ventes_logement LIMIT 5`.
**Cause :** elle ne lisait que le premier nom après `FROM` ou `JOIN`, sans voir la table placée après une virgule. Le rôle IAM autorisait toutes les tables `gold_*`, donc aussi les ventes individuelles. Deux barrières étaient trop larges au même endroit.
**Correction :** trois tests reproduisant la faille, refus de toute autre table du lake dans la validation, rôle limité à une seule table. Les droits déployés ont été vérifiés avec `aws iam get-role-policy`.
**Leçon :** chaque barrière doit être réglée comme si les autres n'existaient pas.
