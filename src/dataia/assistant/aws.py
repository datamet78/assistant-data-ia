"""Appels AWS de l'assistant : Bedrock (génération du SQL) et Athena (exécution).

Regroupés ici pour être partagés par l'évaluation (eval/evaluer.py) et, à
l'étape 3d, par la Lambda de l'assistant. Les clients boto3 peuvent être
fournis par l'appelant (tests, Lambda) ou créés à la demande.
"""

from __future__ import annotations

import os
import time

import boto3
from botocore.config import Config

from dataia.assistant.prompt import prompt_systeme

REGION = os.environ.get("AWS_REGION", "eu-north-1")
# Modèle retenu par l'évaluation du 15/12/2026 (95 %) ; la Lambda reçoit la même
# valeur de Terraform (variable BEDROCK_MODEL), qui limite aussi son droit d'appel.
MODELE_PAR_DEFAUT = os.environ.get("BEDROCK_MODEL", "eu.amazon.nova-2-lite-v1:0")
WORKGROUP = "dataia-analytics"  # lecture seule, résultats imposés, 1 Go max

# Réessais automatiques avec ralentissement progressif : un compte récent a
# des quotas Bedrock bas, et une rafale de questions peut être limitée
# (ThrottlingException). Le mode « adaptive » espace les appels de lui-même.
CONFIG_CLIENTS = Config(retries={"max_attempts": 6, "mode": "adaptive"})


def client(service: str):
    """Crée un client boto3 dans la Région du projet."""
    return boto3.client(service, region_name=REGION, config=CONFIG_CLIENTS)


def generer_sql(question: str, modele: str = MODELE_PAR_DEFAUT, bedrock=None) -> tuple[str, dict]:
    """Envoie la question au modèle (API Converse) ; renvoie (texte brut, métriques)."""
    bedrock = bedrock or client("bedrock-runtime")
    reponse = bedrock.converse(
        modelId=modele,
        system=[{"text": prompt_systeme()}],
        messages=[{"role": "user", "content": [{"text": question}]}],
        # Température 0 : la requête la plus probable, reproductible.
        inferenceConfig={"temperature": 0, "maxTokens": 500},
    )
    texte = reponse["output"]["message"]["content"][0]["text"]
    return texte, {
        "tokens_entree": reponse["usage"]["inputTokens"],
        "tokens_sortie": reponse["usage"]["outputTokens"],
        "latence_ms": reponse["metrics"]["latencyMs"],
        "arret": reponse["stopReason"],
    }


def executer_athena(sql: str, athena=None) -> tuple[list[str], list[list[str]], dict]:
    """Exécute `sql` dans le workgroup d'analyse.

    Renvoie (noms de colonnes, lignes de valeurs texte, statistiques).
    Lève RuntimeError si la requête échoue (message d'Athena inclus).
    """
    athena = athena or client("athena")
    execution_id = athena.start_query_execution(QueryString=sql, WorkGroup=WORKGROUP)[
        "QueryExecutionId"
    ]
    while True:
        execution = athena.get_query_execution(QueryExecutionId=execution_id)["QueryExecution"]
        etat = execution["Status"]["State"]
        if etat in ("SUCCEEDED", "FAILED", "CANCELLED"):
            break
        time.sleep(0.5)
    if etat != "SUCCEEDED":
        raise RuntimeError(execution["Status"].get("StateChangeReason", etat))

    # Pagination : les résultats arrivent par pages de 1 000 lignes au plus.
    lignes: list[list[str]] = []
    pages = athena.get_paginator("get_query_results").paginate(QueryExecutionId=execution_id)
    for page in pages:
        for ligne in page["ResultSet"]["Rows"]:
            lignes.append([cellule.get("VarCharValue", "") for cellule in ligne["Data"]])
    # Pour un SELECT, Athena renvoie l'en-tête comme première ligne.
    colonnes, valeurs = (lignes[0], lignes[1:]) if lignes else ([], [])
    stats = execution["Statistics"]
    return (
        colonnes,
        valeurs,
        {
            "octets_lus": stats.get("DataScannedInBytes", 0),
            "duree_ms": stats.get("TotalExecutionTimeInMillis", 0),
        },
    )
