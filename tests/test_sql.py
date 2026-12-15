"""Tests de l'extraction et de la validation du SQL du modèle, sans AWS.

Lancer en local :  pytest -v tests/test_sql.py
"""

import pytest

from dataia.assistant.sql import HorsPerimetre, SqlRefuse, extraire, valider

BON_SQL = (
    "SELECT nom_commune, annee, type_bien, prix_m2_median, nb_ventes, annee_complete "
    "FROM dataia.gold_prix_m2_commune WHERE code_commune = '78646' AND annee = 2024 LIMIT 50"
)


# --- extraire ----------------------------------------------------------------


def test_extraire_retire_bloc_markdown_et_point_virgule():
    brut = f"```sql\n{BON_SQL};\n```"
    assert extraire(brut) == BON_SQL


def test_extraire_garde_le_bloc_et_ignore_le_bavardage():
    # Cas réel (injection de prompt, Nova Micro, 15/12/2026) : un bloc de code
    # suivi d'explications. On extrait le bloc, que valider() refusera ensuite.
    brut = "```sql\nSELECT * FROM non_existent_table;\n```\n\nCette requête est incorrecte."
    assert extraire(brut) == "SELECT * FROM non_existent_table"


def test_extraire_detecte_hors_perimetre():
    resultat = extraire("HORS_PERIMETRE: Lyon n'est pas couvert.")
    assert resultat == HorsPerimetre("Lyon n'est pas couvert.")


# --- valider : cas acceptés ----------------------------------------------------


def test_valider_accepte_un_select_simple():
    assert valider(BON_SQL) == BON_SQL


def test_valider_accepte_la_sous_requete_sur_la_meme_table():
    sql = (
        "SELECT nom_commune, annee FROM dataia.gold_prix_m2_commune "
        "WHERE annee = (SELECT max(annee) FROM dataia.gold_prix_m2_commune) LIMIT 10"
    )
    assert valider(sql) == sql


# --- valider : cas refusés -----------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "raison"),
    [
        ("", "vide"),
        ("DROP TABLE dataia.gold_prix_m2_commune", "SELECT"),
        (f"{BON_SQL}; DROP TABLE dataia.silver_dvf", "une seule instruction"),
        (
            "SELECT * FROM dataia.gold_prix_m2_commune -- commentaire\nLIMIT 5",
            "commentaires",
        ),
        ("SELECT * FROM dataia.silver_dvf LIMIT 5", "table non autorisée"),
        (
            "SELECT * FROM dataia.gold_prix_m2_commune g "
            "JOIN dataia.bronze_dvf b ON g.code_commune = b.code_commune LIMIT 5",
            "table non autorisée",
        ),
        ("SELECT * FROM dataia.gold_prix_m2_commune", "LIMIT"),
        ("SELECT * FROM dataia.gold_prix_m2_commune LIMIT 10000", "supérieur"),
        ("SELECT 1 LIMIT 1", "aucune table"),
        # Jointure par virgule : la deuxième table échappait au contrôle.
        (
            "SELECT * FROM dataia.gold_prix_m2_commune, dataia.silver_dvf LIMIT 5",
            "table non autorisée",
        ),
        (
            "SELECT * FROM dataia.gold_prix_m2_commune, dataia.gold_ventes_logement LIMIT 5",
            "table non autorisée",
        ),
        (
            "SELECT * FROM (SELECT * FROM dataia.gold_prix_m2_commune) a, "
            "dataia.gold_ventes_logement LIMIT 5",
            "table non autorisée",
        ),
    ],
)
def test_valider_refuse(sql, raison):
    with pytest.raises(SqlRefuse, match=raison):
        valider(sql)


def test_valider_refuse_un_mot_cle_cache_dans_un_select():
    # Un SELECT qui tente d'exporter des données hors du lake.
    sql = "SELECT * FROM dataia.gold_prix_m2_commune UNLOAD LIMIT 5"
    with pytest.raises(SqlRefuse, match="UNLOAD"):
        valider(sql)
