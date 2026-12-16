"""Évaluation de la RECHERCHE du RAG, sans rédaction (étape 4d).

Pour chaque question qui a une réponse dans les documents, interroge la
Knowledge Base et regarde à quel rang arrive le bon passage.

Usage, depuis la racine du dépôt (après aws login / export AWS_PROFILE) :
  python eval/evaluer_recherche.py --kb IDENTIFIANT --nom decoupage-defaut
  python eval/evaluer_recherche.py --kb IDENTIFIANT --nom deux-origines --deux-origines

--deux-origines : une recherche dans les documents du projet, une autre dans les
documents généraux, puis les deux listes sont alternées (métadonnée « origine »).

Deux niveaux d'exigence :
  - document : un passage du bon document est trouvé ;
  - passage  : le passage trouvé contient aussi la phrase attendue
               (champ PHRASES ci-dessous, pour les ADR et le livre foncier).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from itertools import zip_longest
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE / "src"))

from dataia.assistant import aws  # noqa: E402

JEU = RACINE / "eval" / "jeu_reference_rag.json"
RESULTATS = RACINE / "eval" / "resultats_rag"

# Texte que doit contenir le bon passage. Sans lui, trouver le bon document ne
# prouve pas qu'on a trouvé la réponse.
PHRASES = {
    "R01": "livre foncier",
    "R08": "VEFA (neuf sur plan)",
    "R09": "décence",
    "R10": "secret statistique",
    "R11": "19/21",
    "R12": "barrières indépendantes",
}


def normaliser(texte: str) -> str:
    """Minuscules et espaces simples : les PDF coupent les lignes n'importe où."""
    return " ".join(texte.lower().split())


def premier_rang(passages: list[dict], documents: list[str], phrase: str | None) -> int | None:
    """Rang (à partir de 1) du premier bon passage, ou None s'il est absent."""
    for rang, passage in enumerate(passages, start=1):
        if passage["fichier"] not in documents:
            continue
        if phrase is None or normaliser(phrase) in normaliser(passage["texte"]):
            return rang
    return None


def alterner(liste_a: list[dict], liste_b: list[dict]) -> list[dict]:
    """a1, b1, a2, b2… : chaque origine garde sa place parmi les premiers."""
    paires = zip_longest(liste_a, liste_b)
    return [passage for paire in paires for passage in paire if passage is not None]


def chercher(client, kb: str, question: str, nombre: int, origine: str | None = None) -> list[dict]:
    """Passages trouvés par la Knowledge Base, du plus proche au moins proche."""
    recherche: dict = {"numberOfResults": nombre}
    if origine:
        recherche["filter"] = {"equals": {"key": "origine", "value": origine}}
    reponse = client.retrieve(
        knowledgeBaseId=kb,
        retrievalQuery={"text": question},
        retrievalConfiguration={"vectorSearchConfiguration": recherche},
    )
    return [
        {
            "fichier": r["location"]["s3Location"]["uri"].rsplit("/", 1)[-1],
            "score": round(r.get("score", 0), 3),
            "texte": r["content"]["text"],
        }
        for r in reponse["retrievalResults"]
    ]


def main() -> None:
    parseur = argparse.ArgumentParser()
    parseur.add_argument("--kb", required=True, help="identifiant de la Knowledge Base")
    parseur.add_argument("--nom", required=True, help="nom du réglage testé")
    parseur.add_argument("--nombre", type=int, default=20, help="passages demandés")
    parseur.add_argument("--deux-origines", action="store_true", help="projet + général")
    options = parseur.parse_args()

    questions = json.loads(JEU.read_text(encoding="utf-8"))["questions"]
    questions = [q for q in questions if q["attendu"] == "reponse"]
    client = aws.client("bedrock-agent-runtime")

    details = []
    for q in questions:
        if options.deux_origines:
            moitie = options.nombre // 2
            passages = alterner(
                chercher(client, options.kb, q["question"], moitie, "projet"),
                chercher(client, options.kb, q["question"], moitie, "general"),
            )
        else:
            passages = chercher(client, options.kb, q["question"], options.nombre)
        phrase = PHRASES.get(q["id"])
        rang = premier_rang(passages, q["documents"], phrase)
        details.append(
            {
                "id": q["id"],
                "question": q["question"],
                "rang": rang,
                "controle": "passage" if phrase else "document",
                "passages": passages,
            }
        )
        signe = "✓" if rang and rang <= 5 else "✗"
        print(f"{signe} {q['id']} rang {rang or 'absent':<6} {q['question'][:70]}")

    total = len(details)
    resume = {
        f"top_{n}": sum(1 for d in details if d["rang"] and d["rang"] <= n) for n in (1, 5, 10, 20)
    }
    print(f"\n=== {options.nom} ===")
    for nom, reussis in resume.items():
        print(f"  {nom:<7} {reussis}/{total}")

    RESULTATS.mkdir(exist_ok=True)
    horodatage = datetime.now().strftime("%Y%m%d-%H%M%S")
    fichier = RESULTATS / f"{horodatage}_{options.nom}.json"
    contenu = {"date": horodatage, "nom": options.nom, "resume": resume, "details": details}
    fichier.write_text(json.dumps(contenu, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"  → {fichier.relative_to(RACINE)}")


if __name__ == "__main__":
    main()
