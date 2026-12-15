"""Tests de la construction du prompt de l'assistant, sans AWS.

Lancer en local :  pytest -v tests/test_prompt.py
"""

import re

from dataia.assistant import prompt

# Ligne de la liste des communes dans le prompt : « 78646 | Versailles »
LIGNE_COMMUNE = re.compile(r"^\d{5} \| \S.*$", re.MULTILINE)


def test_lire_communes_dedoublonne_trie_et_ignore_le_bom(tmp_path):
    # Format d'un export Athena : en-tête, valeurs entre guillemets ; on ajoute
    # un BOM et un doublon pour vérifier qu'ils sont gérés.
    csv = tmp_path / "communes.csv"
    csv.write_text(
        "﻿"
        '"departement","code_commune","nom_commune"\n'
        '"78","78646","Versailles"\n'
        '"75","75107","Paris 07"\n'
        '"78","78646","Versailles"\n'
        '"78","78217","Etang-la-Ville (L )"\n',
        encoding="utf-8",
    )
    assert prompt.lire_communes(csv) == [
        ("75107", "Paris 07"),
        ("78217", "Etang-la-Ville (L )"),
        ("78646", "Versailles"),
    ]


def test_prompt_contient_toutes_les_communes_et_plus_de_marqueur():
    texte = prompt.prompt_systeme()
    assert prompt.MARQUEUR_COMMUNES not in texte
    # Une ligne par commune de communes.csv (299 au 15/12/2026).
    assert len(LIGNE_COMMUNE.findall(texte)) == len(prompt.lire_communes())
    assert "78646 | Versailles" in texte
    assert "75107 | Paris 07" in texte


def test_prompt_contient_les_regles_essentielles():
    texte = prompt.prompt_systeme()
    for attendu in (
        "dataia.gold_prix_m2_commune",
        "code_commune",
        "HORS_PERIMETRE",
        "LIMIT",
        "annee_complete",
    ):
        assert attendu in texte


def test_version_du_prompt_definie():
    assert re.fullmatch(r"sql-v\d+", prompt.PROMPT_VERSION)
