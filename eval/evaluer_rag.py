"""Évaluation de la RÉDACTION du RAG sur le jeu de référence (étape 4d).

Usage, depuis la racine du dépôt (après aws login / export AWS_PROFILE) :
  python eval/evaluer_rag.py --kb IDENTIFIANT

Contrôles automatiques : le bon type (réponse, renvoi, refus, absent), le bon
document cité, aucun prix inventé. Le CONTENU se relit à la main : le script
écrit un fichier Markdown avec, pour chaque question, la réponse et les
éléments attendus.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE / "src"))

from dataia.assistant import aws  # noqa: E402
from dataia.rag.rag import repondre  # noqa: E402

JEU = RACINE / "eval" / "jeu_reference_rag.json"
RESULTATS = RACINE / "eval" / "resultats_rag"
PRIX = re.compile(r"\d[\d\s  ]*\s*€")


def controler(question: dict, resultat: dict) -> list[str]:
    """Liste des problèmes détectés automatiquement (vide = réussi)."""
    problemes = []
    if resultat["type"] != question["attendu"]:
        problemes.append(f"type {resultat['type']} au lieu de {question['attendu']}")
    elif question["attendu"] == "reponse":
        if not set(resultat["sources"]) & set(question["documents"]):
            problemes.append("mauvaise source : " + ", ".join(resultat["sources"]))
    if question["attendu"] != "reponse" and PRIX.search(resultat["reponse"]):
        problemes.append("donne un prix")
    return problemes


def main() -> None:
    parseur = argparse.ArgumentParser()
    parseur.add_argument("--kb", required=True, help="identifiant de la Knowledge Base")
    parseur.add_argument("--modele", default=aws.MODELE_PAR_DEFAUT)
    options = parseur.parse_args()

    questions = json.loads(JEU.read_text(encoding="utf-8"))["questions"]
    agent, bedrock = aws.client("bedrock-agent-runtime"), aws.client("bedrock-runtime")
    reussis, cout, lignes = 0, 0.0, []
    for q in questions:
        r = repondre(q["question"], options.kb, options.modele, agent, bedrock)
        problemes = controler(q, r)
        reussis += not problemes
        cout += r["cout_dollars"] or 0
        print(f"{'✗' if problemes else '✓'} {q['id']} {q['question'][:60]}")
        for probleme in problemes:
            print(f"      {probleme}")
        lignes += [
            f"## {q['id']} — {q['question']}",
            f"- **Contrôle automatique :** {'; '.join(problemes) or 'réussi'}",
            f"- **Type :** {r['type']} (attendu : {q['attendu']})",
            f"- **Réponse :** {r['reponse']}",
            f"- **Sources :** {', '.join(r['sources']) or 'aucune'}",
            f"- **À retrouver :** {' / '.join(q['elements_attendus'])}",
            "- **Mon avis (juste / incomplet / faux) :**",
            "",
        ]

    print(f"\n=== RAG, {options.modele} ===")
    print(f"  contrôles automatiques  {reussis}/{len(questions)}")
    print(f"  coût moyen              {cout / len(questions):.5f} $ par question")
    RESULTATS.mkdir(exist_ok=True)
    fichier = RESULTATS / f"{datetime.now():%Y%m%d-%H%M%S}_redaction.md"
    entete = [f"# Rédaction du RAG : {reussis}/{len(questions)} contrôles automatiques", ""]
    fichier.write_text("\n".join(entete + lignes), encoding="utf-8")
    print(f"  → à relire : {fichier.relative_to(RACINE)}")


if __name__ == "__main__":
    main()
