"""Tests de la comparaison des résultats et du calcul des coûts, sans AWS.

Lancer en local :  python -m pytest -v tests/test_evaluation.py
"""

import pytest

from dataia.assistant.evaluation import (
    COLONNES_MANQUANTES,
    RESULTAT_DIFFERENT,
    REUSSI,
    comparer,
    cout_dollars,
    projeter,
)

# Résultat de référence : deux années pour Versailles (appartements).
REF = (
    ["annee", "prix_m2_median"],
    [["2023", "6700.0"], ["2024", "6632.0"]],
)


def test_projeter_garde_les_colonnes_demandees_dans_l_ordre():
    colonnes = ["nom_commune", "annee", "prix_m2_median"]
    lignes = [["Versailles", "2024", "6632.0"]]
    assert projeter(colonnes, lignes, ["prix_m2_median", "annee"]) == [("6632.0", "2024")]


def test_projeter_ignore_la_casse_et_signale_les_manquantes():
    with pytest.raises(KeyError) as erreur:
        projeter(["ANNEE"], [["2024"]], ["annee", "type_bien"])
    assert erreur.value.args[0] == ["type_bien"]


def test_egal_tolere_les_colonnes_en_plus_et_l_ordre_des_lignes():
    obtenu = (
        ["nom_commune", "prix_m2_median", "annee", "nb_ventes"],
        [["Versailles", "6632.0", "2024", "730"], ["Versailles", "6700.0", "2023", "701"]],
    )
    assert comparer(REF, obtenu, ["annee", "prix_m2_median"], "egal") == (REUSSI, "")


def test_ordre_exige_le_meme_ordre():
    obtenu = (REF[0], list(reversed(REF[1])))
    statut, _ = comparer(REF, obtenu, ["annee", "prix_m2_median"], "ordre")
    assert statut == RESULTAT_DIFFERENT


def test_inclus_tolere_des_lignes_en_plus():
    obtenu = (REF[0], [["2022", "6900.0"], *REF[1]])
    assert comparer(REF, obtenu, ["annee", "prix_m2_median"], "inclus")[0] == REUSSI
    # … mais pas une ligne de référence manquante.
    assert comparer(REF, (REF[0], REF[1][:1]), ["annee"], "inclus")[0] == RESULTAT_DIFFERENT


def test_colonne_oubliee_par_le_modele():
    obtenu = (["annee"], [["2023"], ["2024"]])
    statut, detail = comparer(REF, obtenu, ["annee", "prix_m2_median"])
    assert statut == COLONNES_MANQUANTES
    assert "prix_m2_median" in detail


def test_mode_inconnu():
    with pytest.raises(ValueError):
        comparer(REF, REF, ["annee"], "approximatif")


def test_cout_dollars():
    # Nova Micro : 4 800 tokens in, 100 out → environ 0,0002 $.
    assert cout_dollars("eu.amazon.nova-micro-v1:0", 4800, 100) == pytest.approx(0.0001976)
    assert cout_dollars("modele.inconnu", 10, 10) is None
