"""L'assistant complet : question en français → réponse en français (étape 3d).

Chaîne :
  1. le modèle écrit le SQL (prompt consignes_sql.md) ;
  2. validation (sql.py) ; en cas de refus ou d'erreur Athena, UN réessai en
     montrant au modèle sa requête et l'erreur ;
  3. exécution dans Athena (workgroup dataia-analytics, lecture seule) ;
  4. le modèle rédige la réponse à partir du résultat (consignes_reponse.md) ;
  5. tout est journalisé en une ligne JSON (CloudWatch Logs dans la Lambda).

Point d'entrée de la Lambda : lambda_handler. Événement attendu :
  {"question": "Prix au m² des appartements à Versailles en 2024 ?"}
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from dataia.assistant import aws
from dataia.assistant.evaluation import cout_dollars
from dataia.assistant.prompt import PROMPT_VERSION
from dataia.assistant.sql import HorsPerimetre, SqlRefuse, extraire, valider

REPONSE_PROMPT_VERSION = "reponse-v1"
CONSIGNES_REPONSE = (Path(__file__).parent / "consignes_reponse.md").read_text(encoding="utf-8")

LONGUEUR_MAX_QUESTION = 500  # au-delà : refus (coût, abus, injection longue)
LIGNES_MAX_POUR_REDACTION = 50  # le SQL est déjà limité à 50 lignes

MESSAGE_AUCUNE_DONNEE = (
    "Je n'ai pas trouvé de données pour cette question. Les prix ne sont publiés que "
    "lorsqu'il y a au moins 5 ventes pour une commune, une année et un type de bien."
)
MESSAGE_ECHEC = (
    "Je n'ai pas réussi à traduire cette question en une requête fiable. "
    "Essayez de préciser la commune, l'année et le type de bien."
)

journal = logging.getLogger("dataia.assistant")
journal.setLevel(logging.INFO)

# Clients créés une fois par conteneur Lambda et réutilisés d'un appel à l'autre.
_clients: dict = {}


def _client(service: str):
    if service not in _clients:
        _clients[service] = aws.client(service)
    return _clients[service]


def _tableau_texte(colonnes: list[str], lignes: list[list[str]]) -> str:
    """Résultat sous forme de texte compact (une ligne par enregistrement)."""
    entete = " | ".join(colonnes)
    corps = "\n".join(" | ".join(ligne) for ligne in lignes[:LIGNES_MAX_POUR_REDACTION])
    return f"{entete}\n{corps}"


def _rediger(question: str, colonnes, lignes, modele: str, bedrock) -> tuple[str, dict]:
    """Second appel au modèle : rédaction de la réponse à partir du résultat."""
    contenu = (
        f"Question : {question}\n\nRésultat de la requête :\n{_tableau_texte(colonnes, lignes)}"
    )
    reponse = bedrock.converse(
        modelId=modele,
        system=[{"text": CONSIGNES_REPONSE}],
        messages=[{"role": "user", "content": [{"text": contenu}]}],
        inferenceConfig={"temperature": 0, "maxTokens": 400},
    )
    texte = reponse["output"]["message"]["content"][0]["text"].strip()
    return texte, {
        "tokens_entree": reponse["usage"]["inputTokens"],
        "tokens_sortie": reponse["usage"]["outputTokens"],
    }


def repondre(question: str, modele: str = aws.MODELE_PAR_DEFAUT, bedrock=None, athena=None) -> dict:
    """Répond à une question ; renvoie un dictionnaire complet (réponse + traces)."""
    bedrock = bedrock or _client("bedrock-runtime")
    athena = athena or _client("athena")
    debut = time.monotonic()
    trace = {
        "question": question,
        "modele": modele,
        "prompt_sql": PROMPT_VERSION,
        "prompt_reponse": REPONSE_PROMPT_VERSION,
        "tentatives": [],
        "tokens_entree": 0,
        "tokens_sortie": 0,
    }

    def compter(metriques: dict) -> None:
        trace["tokens_entree"] += metriques["tokens_entree"]
        trace["tokens_sortie"] += metriques["tokens_sortie"]

    demande = question
    resultat = None
    for numero in (1, 2):  # au plus un réessai
        texte, metriques = aws.generer_sql(demande, modele, bedrock)
        compter(metriques)
        tentative = {"numero": numero, "reponse_modele": texte}
        trace["tentatives"].append(tentative)

        extrait = extraire(texte)
        if isinstance(extrait, HorsPerimetre):
            trace.update(
                statut="hors_perimetre", reponse=f"Je ne peux pas répondre : {extrait.raison}"
            )
            return _terminer(trace, debut)
        try:
            sql = valider(extrait)
            colonnes, lignes, stats = aws.executer_athena(sql, athena)
        except (SqlRefuse, RuntimeError) as erreur:
            tentative["erreur"] = f"{type(erreur).__name__}: {erreur}"
            # Réessai : on montre au modèle sa requête et la raison du refus.
            demande = (
                f"{question}\n\nTa requête précédente :\n{texte}\n\n"
                f"Elle a été refusée : {erreur}\n"
                "Écris une requête corrigée qui respecte les règles."
            )
            continue
        tentative.update(sql=sql, lignes=len(lignes), octets_lus=stats["octets_lus"])
        resultat = (colonnes, lignes)
        break

    if resultat is None:
        trace.update(statut="echec_sql", reponse=MESSAGE_ECHEC)
        return _terminer(trace, debut)
    colonnes, lignes = resultat
    trace.update(sql=sql, colonnes=colonnes, lignes=lignes)
    if not lignes:
        trace.update(statut="aucune_donnee", reponse=MESSAGE_AUCUNE_DONNEE)
        return _terminer(trace, debut)

    texte, metriques = _rediger(question, colonnes, lignes, modele, bedrock)
    compter(metriques)
    trace.update(statut="ok", reponse=texte)
    return _terminer(trace, debut)


def _terminer(trace: dict, debut: float) -> dict:
    """Complète la trace (durée, coût) et l'écrit dans le journal."""
    trace["duree_ms"] = round((time.monotonic() - debut) * 1000)
    trace["cout_dollars"] = cout_dollars(
        trace["modele"], trace["tokens_entree"], trace["tokens_sortie"]
    )
    journal.info(json.dumps(trace, ensure_ascii=False))
    return trace


def lambda_handler(event, context):  # noqa: ARG001 (context imposé par Lambda)
    """Point d'entrée Lambda. Valide l'entrée, répond, renvoie l'essentiel."""
    question = (event or {}).get("question")
    if not isinstance(question, str) or not question.strip():
        return {"statut": "entree_invalide", "reponse": "Le champ « question » est obligatoire."}
    question = question.strip()
    if len(question) > LONGUEUR_MAX_QUESTION:
        return {
            "statut": "entree_invalide",
            "reponse": f"Question trop longue (maximum {LONGUEUR_MAX_QUESTION} caractères).",
        }
    trace = repondre(question)
    # Réponse renvoyée à l'appelant : l'essentiel, sans les traces internes.
    return {
        "statut": trace["statut"],
        "reponse": trace["reponse"],
        "sql": trace.get("sql"),
        "modele": trace["modele"],
        "duree_ms": trace["duree_ms"],
    }
