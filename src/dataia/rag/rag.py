"""RAG : répondre à partir des documents, en citant les sources (étape 4).

Chaîne :
  1. deux recherches dans la Knowledge Base : documents du projet (ADR) et
     documents généraux (Cerema, Insee…), grâce à la métadonnée « origine » ;
  2. le modèle choisit un type (réponse, renvoi, refus, absent) et rédige ;
  3. le code relit la réponse : type connu, sources réellement fournies.
"""

from __future__ import annotations

import re
from itertools import zip_longest
from pathlib import Path

from dataia.assistant import aws
from dataia.assistant.evaluation import cout_dollars

RAG_PROMPT_VERSION = "rag-v1"
CONSIGNES = (Path(__file__).parent / "consignes_rag.md").read_text(encoding="utf-8")

# Réglage retenu par eval/evaluer_recherche.py le 16/12/2026.
PASSAGES_PAR_ORIGINE = 6
ORIGINES = ("projet", "general")
TYPES = ("reponse", "renvoi_sql", "refus", "absent")

# Lecture tolérante sur la forme : Nova oublie parfois « TYPE: », « REPONSE: » ou
# la ligne des sources (vu le 16/12/2026). Le type, lui, doit être en tête et connu.
FORMAT = re.compile(
    r"^\W*(?:TYPE\W*:\W*)?(?P<type>" + "|".join(TYPES) + r")\b[\s:*.]*"
    r"(?:R[EÉ]PONSE\W*:\W*)?(?P<texte>.+?)\s*(?:\**SOURCES\W*:(?P<sources>.*))?$",
    re.IGNORECASE | re.DOTALL,
)


def chercher(client, kb: str, question: str) -> list[dict]:
    """Les passages les plus proches, en alternant projet et général."""
    listes = []
    for origine in ORIGINES:
        reponse = client.retrieve(
            knowledgeBaseId=kb,
            retrievalQuery={"text": question},
            retrievalConfiguration={
                "vectorSearchConfiguration": {
                    "numberOfResults": PASSAGES_PAR_ORIGINE,
                    "filter": {"equals": {"key": "origine", "value": origine}},
                }
            },
        )
        listes.append(
            [
                {
                    "origine": origine,
                    "fichier": r["location"]["s3Location"]["uri"].rsplit("/", 1)[-1],
                    "texte": r["content"]["text"],
                }
                for r in reponse["retrievalResults"]
            ]
        )
    return [p for paire in zip_longest(*listes) for p in paire if p is not None]


def composer(question: str, passages: list[dict]) -> str:
    """Message envoyé au modèle : passages numérotés, puis la question."""
    blocs = [
        f"[{numero}] origine : {p['origine']} — document : {p['fichier']}\n{p['texte']}"
        for numero, p in enumerate(passages, start=1)
    ]
    return "Passages :\n\n" + "\n\n".join(blocs) + f"\n\nQuestion : {question}"


def lire(texte: str, passages: list[dict]) -> dict:
    """Relit la réponse du modèle et vérifie son format et ses sources."""
    trouve = FORMAT.match(texte.strip())
    if not trouve:
        return {"type": "format_invalide", "reponse": texte.strip(), "sources": []}
    numeros = {int(n) for n in re.findall(r"\d+", trouve["sources"] or "")}
    sources = sorted({passages[n - 1]["fichier"] for n in numeros if 1 <= n <= len(passages)})
    type_ = trouve["type"].lower()
    if type_ == "reponse" and not sources:
        type_ = "sans_source"  # une réponse sans source n'est pas acceptable
    return {"type": type_, "reponse": trouve["texte"].strip(), "sources": sources}


def repondre(question: str, kb: str, modele: str = aws.MODELE_PAR_DEFAUT, agent=None, bedrock=None):
    """Répond à une question ; renvoie le type, la réponse, les sources et le coût."""
    agent = agent or aws.client("bedrock-agent-runtime")
    bedrock = bedrock or aws.client("bedrock-runtime")
    passages = chercher(agent, kb, question)
    reponse = bedrock.converse(
        modelId=modele,
        system=[{"text": CONSIGNES}],
        messages=[{"role": "user", "content": [{"text": composer(question, passages)}]}],
        inferenceConfig={"temperature": 0, "maxTokens": 500},
    )
    texte = reponse["output"]["message"]["content"][0]["text"]
    usage = reponse["usage"]
    return {
        "question": question,
        **lire(texte, passages),
        "modele": modele,
        "prompt": RAG_PROMPT_VERSION,
        "cout_dollars": cout_dollars(modele, usage["inputTokens"], usage["outputTokens"]),
    }
