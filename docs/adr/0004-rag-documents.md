# ADR 0004 — RAG : expliquer les chiffres à partir de documents

- **Statut :** accepté (prototype évalué, non déployé)
- **Date :** 2026-12-16

## Contexte
L'assistant text-to-SQL (ADR 0003) répond à « combien ? ». Il ne sait pas répondre à « pourquoi ? » ni à « que veut dire ? ». L'étape 4 ajoute des réponses tirées de documents, avec leurs sources. Contraintes : quelques centimes par mois au repos, données traitées dans l'UE, et aucune réponse inventée.

## Décisions

### 1. Peu de documents, mais des documents qui expliquent
**Choisi :** les ADR de ce projet, deux guides du Cerema, le vademecum DVF du Groupe national DVF et la note méthodologique Notaires-Insee.
**Écarté :** *la plupart des PDF joints aux données par la DGFiP* : administratifs, ils expliquent peu.
**Contrainte :** ces documents appartiennent à des tiers (le guide « De DVF à DV3F » est en CC BY-NC-SA). Ils restent dans le bucket privé, jamais dans ce dépôt, et les résultats d'évaluation qui en contiennent des extraits non plus.

### 2. Bedrock Knowledge Bases et S3 Vectors
**Choisi :** une Knowledge Base avec S3 Vectors et le modèle d'embedding Titan Text Embeddings V2 (1 024 dimensions).
**Pourquoi :** Bedrock gère la lecture, les vecteurs et la recherche ; S3 Vectors ne facture aucun serveur au repos.
**Écartés :**
- *OpenSearch Serverless* : capacité facturée en permanence, disproportionnée pour quelques documents.
- *Cohere Embed v4* : absent des modèles proposés pour les Knowledge Bases à Stockholm.
- *Mettre tous les documents dans le prompt* : sans doute possible à cette taille, mais payé à chaque question, et sans lien précis entre une réponse et son passage.

### 3. Découpage et recherche choisis par la mesure
Mesure : sur 13 questions, à quel rang arrive le bon passage ? Pour 6 d'entre elles, le passage doit contenir la phrase qui répond ; pour les autres, venir du bon document.

| Réglage | Top 5 | Top 10 | Top 20 |
|---|---|---|---|
| Découpage par défaut | 10/13 | 10/13 | 10/13 |
| Passages de 150 tokens, chevauchement 20 % | 11/13 | 12/13 | 12/13 |
| **150 tokens + deux recherches (projet, général)** | 11/13 | 12/13 | **13/13** |

**Choisi :** 12 passages, 6 par origine. Une métadonnée `origine` sépare les décisions du projet des avis d'experts.
**Cause des échecs du découpage par défaut :** des passages de l'ADR 0002 mélangeaient plusieurs sujets. Leur vecteur n'était proche d'aucune question précise.

### 4. Quatre comportements, pas seulement des réponses
Le modèle (Nova 2 Lite, température 0) choisit un type avant de rédiger : `reponse`, `renvoi_sql` (question de chiffres), `refus` (conseil, vie privée), `absent` (hors des documents).
**Pourquoi :** la recherche renvoie toujours les passages les plus proches, même sans rapport avec la question. C'est à la rédaction de savoir dire non.
**Contrôle par le code :** type connu et sources réellement fournies. Une réponse sans source valable est rejetée.

### 5. Deux niveaux d'évaluation
| Contrôle | Résultat |
|---|---|
| Automatique (type, source, aucun prix dans les pièges) | 19/20 |
| Relecture des 13 réponses | 9 justes, 2 incomplètes, 2 avec une affirmation inexacte |

- **Coût mesuré :** 0,0015 $ par question pour la rédaction.
- **Seul échec automatique :** une comparaison avec la moyenne nationale, classée `refus` au lieu de `absent`. L'explication donnée est correcte.
- **Écarts relevés à la relecture :** une précision sur les échantillons absente des sources (médiane), et le seuil de 9 m² présenté comme défini par le projet alors qu'il vient de la réglementation sur la décence.

**Principe :** le contrôle automatique seul aurait laissé passer ces deux affirmations inexactes.

### 6. La qualité des documents passe avant le prompt
Deux corrections ont été faites dans l'ADR 0002, pas dans le prompt :
- des phrases périmées décrivaient une architecture jamais construite ;
- l'exclusion des VEFA était décidée, mais pas justifiée. Le modèle l'a signalé en répondant « absent ».

## Limites connues
- Le réglage à 12 passages a été choisi avec les questions qui servent à le noter. Il faudra de nouvelles questions.
- La Knowledge Base a été créée à la main : elle n'est ni dans Terraform, ni reproductible par le pipeline.
- Après la modification d'un document, il faut le renvoyer dans S3 et relancer la synchronisation.
- Certaines réponses citent « les passages 2, 4 et 6 », des numéros que l'utilisateur ne voit pas.

## Reste à faire avant une mise en service
1. Knowledge Base, rôle et documents dans Terraform ; synchronisation lancée par le pipeline.
2. Lambda et aiguilleur : envoyer chaque question vers le SQL, le RAG ou un refus.
3. Guardrails Bedrock.
4. Consignes `rag-v2` : ne plus citer de numéros de passages, ne rien ajouter aux sources.
