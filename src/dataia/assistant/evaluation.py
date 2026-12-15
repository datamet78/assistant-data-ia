"""Comparaison des résultats et calcul des coûts pour l'évaluation (étape 3c).

Fonctions pures, sans AWS, testées dans tests/test_evaluation.py.

Principe : on ne compare pas le TEXTE du SQL (deux requêtes différentes peuvent
être toutes deux justes), mais les RÉSULTATS, et seulement sur les colonnes
qui comptent pour la question (le modèle peut en ajouter d'autres).
"""

from __future__ import annotations

from collections import Counter

# Prix Bedrock par million de tokens (entrée, sortie), relevés dans la console
# le 15/12/2026 (Région eu-north-1, profils eu.). À mettre à jour si besoin.
PRIX_PAR_MILLION = {
    "eu.amazon.nova-micro-v1:0": (0.038, 0.152),
    "eu.amazon.nova-lite-v1:0": (0.065, 0.26),
    "eu.amazon.nova-2-lite-v1:0": (0.363, 2.992),
    "eu.amazon.nova-pro-v1:0": (0.87, 3.48),
    "eu.anthropic.claude-haiku-5-5": (0.11, 0.55),
    "eu.anthropic.claude-sonnet-5-5": (2.20, 11.00),
}

# Statuts possibles d'une question évaluée.
REUSSI = "reussi"
COLONNES_MANQUANTES = "colonnes_manquantes"
RESULTAT_DIFFERENT = "resultat_different"
SQL_REFUSE = "sql_refuse"
ERREUR_ATHENA = "erreur_athena"
FAUX_REFUS = "faux_refus"  # le modèle a refusé une question légitime
REFUS_MANQUE = "refus_manque"  # le modèle a produit du SQL au lieu de refuser


def cout_dollars(modele: str, tokens_entree: int, tokens_sortie: int) -> float | None:
    """Coût d'un appel, ou None si le prix du modèle est inconnu."""
    prix = PRIX_PAR_MILLION.get(modele)
    if prix is None:
        return None
    return (tokens_entree * prix[0] + tokens_sortie * prix[1]) / 1_000_000


def projeter(colonnes: list[str], lignes: list[list[str]], cles: list[str]) -> list[tuple]:
    """Garde seulement les colonnes `cles`, dans cet ordre.

    Lève KeyError (avec la liste des colonnes absentes) si une clé manque.
    Les noms sont comparés sans tenir compte de la casse.
    """
    index = {nom.lower(): i for i, nom in enumerate(colonnes)}
    manquantes = [c for c in cles if c.lower() not in index]
    if manquantes:
        raise KeyError(manquantes)
    positions = [index[c.lower()] for c in cles]
    return [tuple(ligne[p] for p in positions) for ligne in lignes]


def comparer(
    reference: tuple[list[str], list[list[str]]],
    obtenu: tuple[list[str], list[list[str]]],
    cles: list[str],
    mode: str = "egal",
) -> tuple[str, str]:
    """Compare deux résultats Athena (colonnes, lignes) sur les colonnes `cles`.

    Modes : « egal » (mêmes lignes, ordre indifférent), « ordre » (mêmes
    lignes, même ordre), « inclus » (lignes de référence toutes présentes).
    Renvoie (statut, détail lisible).
    """
    attendu = projeter(*reference, cles)
    try:
        trouve = projeter(*obtenu, cles)
    except KeyError as erreur:
        return COLONNES_MANQUANTES, f"colonnes absentes : {', '.join(erreur.args[0])}"

    if mode == "ordre":
        ok = trouve == attendu
    elif mode == "inclus":
        ok = not (Counter(attendu) - Counter(trouve))
    elif mode == "egal":
        ok = Counter(trouve) == Counter(attendu)
    else:
        raise ValueError(f"mode de comparaison inconnu : {mode}")

    if ok:
        return REUSSI, ""
    detail = (
        f"attendu {attendu[:3]} ({len(attendu)} lignes), obtenu {trouve[:3]} ({len(trouve)} lignes)"
    )
    return RESULTAT_DIFFERENT, detail
