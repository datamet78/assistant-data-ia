"""Prototype de l'assistant text-to-SQL (étape 3b), à lancer depuis ton poste.

Chaîne complète, étape par étape, avec tout affiché :
  question → Bedrock (SQL) → validation → Athena (résultat)

Prérequis :
  aws login --profile dataia-admin && export AWS_PROFILE=dataia-admin
  pip install boto3          (si ce n'est pas déjà fait)

Exemples (depuis la racine du dépôt) :
  python scripts/demander.py "Prix au m² des appartements à Versailles en 2024 ?"
  python scripts/demander.py "Et dans le 7e ?" --modele eu.amazon.nova-pro-v1:0
  python scripts/demander.py "Prix à Lyon ?" --sans-athena

Ce script n'est pas déployé : c'est un outil de mise au point. La logique
réutilisable (prompt, validation) vit dans src/dataia/assistant/ et sera
reprise par la Lambda de l'étape 3d.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import boto3

# Rendre « dataia » importable sans installer le paquet (comme pytest).
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dataia.assistant.prompt import PROMPT_VERSION, prompt_systeme  # noqa: E402
from dataia.assistant.sql import HorsPerimetre, SqlRefuse, extraire, valider  # noqa: E402

REGION = os.environ.get("AWS_REGION", "eu-north-1")
MODELE_PAR_DEFAUT = "eu.amazon.nova-micro-v1:0"
WORKGROUP = "dataia-analytics"  # lecture seule, résultats imposés, 1 Go max


def generer_sql(question: str, modele: str) -> tuple[str, dict]:
    """Appelle Bedrock (API Converse) et renvoie (texte brut, métriques)."""
    bedrock = boto3.client("bedrock-runtime", region_name=REGION)
    reponse = bedrock.converse(
        modelId=modele,
        system=[{"text": prompt_systeme()}],
        messages=[{"role": "user", "content": [{"text": question}]}],
        # Température 0 : on veut la requête la plus probable, reproductible.
        inferenceConfig={"temperature": 0, "maxTokens": 500},
    )
    texte = reponse["output"]["message"]["content"][0]["text"]
    metriques = {
        "tokens_entree": reponse["usage"]["inputTokens"],
        "tokens_sortie": reponse["usage"]["outputTokens"],
        "latence_ms": reponse["metrics"]["latencyMs"],
        "arret": reponse["stopReason"],
    }
    return texte, metriques


def executer_athena(sql: str) -> tuple[list[list[str]], dict]:
    """Exécute la requête dans le workgroup d'analyse et renvoie (lignes, stats)."""
    athena = boto3.client("athena", region_name=REGION)
    execution_id = athena.start_query_execution(QueryString=sql, WorkGroup=WORKGROUP)[
        "QueryExecutionId"
    ]
    # Attente active simple : suffisant pour un outil de mise au point.
    while True:
        execution = athena.get_query_execution(QueryExecutionId=execution_id)["QueryExecution"]
        etat = execution["Status"]["State"]
        if etat in ("SUCCEEDED", "FAILED", "CANCELLED"):
            break
        time.sleep(0.5)
    if etat != "SUCCEEDED":
        raise RuntimeError(execution["Status"].get("StateChangeReason", etat))
    resultats = athena.get_query_results(QueryExecutionId=execution_id)
    lignes = [
        [cellule.get("VarCharValue", "") for cellule in ligne["Data"]]
        for ligne in resultats["ResultSet"]["Rows"]
    ]
    stats = execution["Statistics"]
    return lignes, {
        "octets_lus": stats.get("DataScannedInBytes", 0),
        "duree_ms": stats.get("TotalExecutionTimeInMillis", 0),
    }


def afficher_tableau(lignes: list[list[str]]) -> None:
    """Affiche les lignes (la première est l'en-tête) en colonnes alignées."""
    if len(lignes) <= 1:
        print("  (aucune ligne : moins de 5 ventes, ou filtre trop strict)")
        return
    largeurs = [max(len(ligne[i]) for ligne in lignes) for i in range(len(lignes[0]))]
    for n, ligne in enumerate(lignes):
        print("  " + "  ".join(v.ljust(w) for v, w in zip(ligne, largeurs, strict=True)))
        if n == 0:
            print("  " + "  ".join("-" * w for w in largeurs))


def main() -> int:
    parser = argparse.ArgumentParser(description="Question en français → SQL → Athena")
    parser.add_argument("question")
    parser.add_argument("--modele", default=MODELE_PAR_DEFAUT)
    parser.add_argument("--sans-athena", action="store_true", help="n'exécute pas le SQL")
    args = parser.parse_args()

    print(f"Modèle : {args.modele}   Prompt : {PROMPT_VERSION}   Région : {REGION}\n")

    texte, metriques = generer_sql(args.question, args.modele)
    print(f"1. Réponse brute du modèle :\n  {texte}\n")
    print(
        f"   tokens {metriques['tokens_entree']} in / {metriques['tokens_sortie']} out, "
        f"{metriques['latence_ms']} ms, arrêt = {metriques['arret']}\n"
    )

    extrait = extraire(texte)
    if isinstance(extrait, HorsPerimetre):
        print(f"2. Hors périmètre : {extrait.raison}")
        return 0
    try:
        sql = valider(extrait)
    except SqlRefuse as erreur:
        print(f"2. SQL REFUSÉ par la validation : {erreur}")
        return 1
    print("2. SQL validé.\n")

    if args.sans_athena:
        return 0
    lignes, stats = executer_athena(sql)
    print(f"3. Résultat Athena ({stats['octets_lus']} octets lus, {stats['duree_ms']} ms) :")
    afficher_tableau(lignes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
