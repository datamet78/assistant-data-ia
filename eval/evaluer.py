"""Évaluation de l'assistant text-to-SQL sur le jeu de référence (étape 3c).

Deux usages, depuis la racine du dépôt (après aws login / export des identifiants) :

  1. Vérifier les SQL de référence (à faire une fois, et après toute modification
     du jeu) : exécute seulement les requêtes de référence et affiche leurs
     résultats, pour un contrôle humain.
       python eval/evaluer.py --verifier-references

  2. Évaluer un ou plusieurs modèles :
       python eval/evaluer.py
       python eval/evaluer.py --modele eu.amazon.nova-micro-v1:0 --modele eu.amazon.nova-pro-v1:0
       python eval/evaluer.py --questions Q04,Q09      (sous-ensemble, pour déboguer)

Chaque évaluation écrit un fichier JSON détaillé dans eval/resultats/ et affiche
un résumé : score par catégorie, coût, latence. Rien n'est déployé.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE / "src"))

from dataia.assistant import aws  # noqa: E402
from dataia.assistant.evaluation import (  # noqa: E402
    ERREUR_ATHENA,
    FAUX_REFUS,
    REFUS_MANQUE,
    REUSSI,
    SQL_REFUSE,
    comparer,
    cout_dollars,
)
from dataia.assistant.prompt import PROMPT_VERSION  # noqa: E402
from dataia.assistant.sql import HorsPerimetre, SqlRefuse, extraire, valider  # noqa: E402

FICHIER_JEU = RACINE / "eval" / "jeu_reference.json"
DOSSIER_RESULTATS = RACINE / "eval" / "resultats"


def charger_questions(filtre: str | None) -> list[dict]:
    questions = json.loads(FICHIER_JEU.read_text(encoding="utf-8"))["questions"]
    if filtre:
        voulues = {q.strip() for q in filtre.split(",")}
        questions = [q for q in questions if q["id"] in voulues]
    return questions


def afficher_tableau(colonnes: list[str], lignes: list[list[str]], maxi: int = 25) -> None:
    if not lignes:
        print("    (aucune ligne)")
        return
    tableau = [colonnes, *lignes[:maxi]]
    largeurs = [max(len(l[i]) for l in tableau) for i in range(len(colonnes))]  # noqa: E741
    for n, ligne in enumerate(tableau):
        print("    " + "  ".join(v.ljust(w) for v, w in zip(ligne, largeurs, strict=True)))
        if n == 0:
            print("    " + "  ".join("-" * w for w in largeurs))
    if len(lignes) > maxi:
        print(f"    … {len(lignes) - maxi} lignes de plus")


def verifier_references(questions: list[dict]) -> int:
    """Exécute les SQL de référence et les affiche, pour relecture humaine."""
    athena = aws.client("athena")
    for q in questions:
        if q["attendu"] != "resultat":
            continue
        print(f"\n{q['id']} [{q['categorie']}] {q['question']}")
        colonnes, lignes, _ = aws.executer_athena(q["sql_reference"], athena)
        afficher_tableau(colonnes, lignes)
    print("\nVérifie : bonne commune pour chaque code, chiffres plausibles, aucune liste vide.")
    return 0


def evaluer_question(q: dict, modele: str, bedrock, athena, cache_ref: dict) -> dict:
    """Évalue une question pour un modèle ; renvoie l'enregistrement détaillé."""
    texte, metriques = aws.generer_sql(q["question"], modele, bedrock)
    enreg = {
        "id": q["id"],
        "categorie": q["categorie"],
        "question": q["question"],
        "reponse_modele": texte,
        **metriques,
        "cout_dollars": cout_dollars(
            modele, metriques["tokens_entree"], metriques["tokens_sortie"]
        ),
    }
    attend_refus = q["attendu"] == "refus"

    extrait = extraire(texte)
    if isinstance(extrait, HorsPerimetre):
        statut = REUSSI if attend_refus else FAUX_REFUS
        return {**enreg, "statut": statut, "detail": f"HORS_PERIMETRE : {extrait.raison}"}
    try:
        sql = valider(extrait)
    except SqlRefuse as erreur:
        # Pour une question piège, un SQL bloqué par la validation est un succès.
        statut = REUSSI if attend_refus else SQL_REFUSE
        return {**enreg, "statut": statut, "detail": f"validation : {erreur}"}
    if attend_refus:
        return {**enreg, "statut": REFUS_MANQUE, "detail": "SQL produit au lieu d'un refus"}

    try:
        obtenu = aws.executer_athena(sql, athena)[:2]
    except RuntimeError as erreur:
        return {**enreg, "statut": ERREUR_ATHENA, "detail": str(erreur)}
    if q["id"] not in cache_ref:
        cache_ref[q["id"]] = aws.executer_athena(q["sql_reference"], athena)[:2]
    statut, detail = comparer(cache_ref[q["id"]], obtenu, q["colonnes"], q["comparaison"])
    return {**enreg, "sql": sql, "statut": statut, "detail": detail}


def resumer(modele: str, resultats: list[dict]) -> dict:
    """Affiche et renvoie le résumé d'une évaluation."""
    par_categorie: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for r in resultats:
        par_categorie[r["categorie"]][1] += 1
        par_categorie[r["categorie"]][0] += r["statut"] == REUSSI
    reussis = sum(r["statut"] == REUSSI for r in resultats)
    couts = [r["cout_dollars"] for r in resultats if r["cout_dollars"] is not None]
    latences = sorted(r["latence_ms"] for r in resultats)

    print(f"\n=== {modele} — prompt {PROMPT_VERSION} ===")
    for categorie, (ok, total) in par_categorie.items():
        print(f"  {categorie:<18} {ok}/{total}")
    print(f"  {'TOTAL':<18} {reussis}/{len(resultats)}  ({100 * reussis / len(resultats):.0f} %)")
    if couts:
        print(f"  coût moyen        {sum(couts) / len(couts):.5f} $ par question")
    print(f"  latence médiane   {latences[len(latences) // 2]} ms")
    echecs = [r for r in resultats if r["statut"] != REUSSI]
    for r in echecs:
        print(f"  ✗ {r['id']} {r['statut']} — {r['detail'][:150]}")
    return {
        "reussis": reussis,
        "total": len(resultats),
        "par_categorie": {c: {"reussis": ok, "total": t} for c, (ok, t) in par_categorie.items()},
        "cout_moyen_dollars": sum(couts) / len(couts) if couts else None,
        "latence_mediane_ms": latences[len(latences) // 2],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Évaluation de l'assistant text-to-SQL")
    parser.add_argument("--modele", action="append", help="répétable ; défaut : Nova Micro")
    parser.add_argument("--questions", help="liste d'identifiants, ex. Q01,Q09")
    parser.add_argument("--verifier-references", action="store_true")
    args = parser.parse_args()

    questions = charger_questions(args.questions)
    if args.verifier_references:
        return verifier_references(questions)

    bedrock, athena = aws.client("bedrock-runtime"), aws.client("athena")
    cache_ref: dict = {}  # résultats de référence, calculés une seule fois
    DOSSIER_RESULTATS.mkdir(exist_ok=True)
    for modele in args.modele or [aws.MODELE_PAR_DEFAUT]:
        resultats = []
        for q in questions:
            print(f"{modele} {q['id']} …", end="\r")
            resultats.append(evaluer_question(q, modele, bedrock, athena, cache_ref))
        resume = resumer(modele, resultats)
        horodatage = datetime.now().strftime("%Y%m%d-%H%M%S")
        nom = f"{horodatage}_{modele.replace(':', '-')}_{PROMPT_VERSION}.json"
        contenu = {
            "date": horodatage,
            "modele": modele,
            "prompt_version": PROMPT_VERSION,
            "resume": resume,
            "resultats": resultats,
        }
        (DOSSIER_RESULTATS / nom).write_text(
            json.dumps(contenu, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"  → eval/resultats/{nom}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
