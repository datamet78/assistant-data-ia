"""Construction du prompt système de l'assistant text-to-SQL (étape 3).

Le prompt est assemblé à partir de deux fichiers versionnés, rangés à côté de
ce module :
  - consignes_sql.md : rôle, schéma commenté de la table, règles, exemples ;
  - communes.csv     : export Athena de la liste des communes
                       (colonnes departement, code_commune, nom_commune).

Pourquoi une liste de communes dans le prompt ? Les noms DVF sont écrits sans
accents, avec l'article en fin de nom (« Celle-Saint-Cloud (La) ») et les
arrondissements en « Paris 07 ». Plutôt que d'espérer que le modèle devine ces
formats, on lui donne la correspondance nom → code et on lui impose de filtrer
sur code_commune (décision à documenter dans l'ADR 0003).
"""

from __future__ import annotations

import csv
from functools import lru_cache
from pathlib import Path

# Version du prompt : à incrémenter à chaque modification des consignes, pour
# pouvoir rattacher chaque réponse journalisée et chaque évaluation à une
# version précise.
PROMPT_VERSION = "sql-v2"

DOSSIER = Path(__file__).parent
FICHIER_CONSIGNES = DOSSIER / "consignes_sql.md"
FICHIER_COMMUNES = DOSSIER / "communes.csv"

MARQUEUR_COMMUNES = "{{COMMUNES}}"


def lire_communes(chemin: Path = FICHIER_COMMUNES) -> list[tuple[str, str]]:
    """Renvoie la liste triée des couples (code_commune, nom_commune).

    `utf-8-sig` ignore l'éventuel BOM ajouté par certains exports CSV.
    """
    with chemin.open(encoding="utf-8-sig", newline="") as f:
        communes = {
            (ligne["code_commune"].strip(), ligne["nom_commune"].strip())
            for ligne in csv.DictReader(f)
        }
    return sorted(communes)


@lru_cache(maxsize=1)
def prompt_systeme() -> str:
    """Assemble le prompt système complet (mis en cache : les fichiers ne
    changent pas pendant la vie d'une Lambda)."""
    consignes = FICHIER_CONSIGNES.read_text(encoding="utf-8")
    if MARQUEUR_COMMUNES not in consignes:
        raise ValueError(f"Marqueur {MARQUEUR_COMMUNES} absent de {FICHIER_CONSIGNES.name}")
    liste = "\n".join(f"{code} | {nom}" for code, nom in lire_communes())
    return consignes.replace(MARQUEUR_COMMUNES, liste)
