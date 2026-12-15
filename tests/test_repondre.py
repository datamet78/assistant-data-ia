"""Tests de la chaîne complète de l'assistant, avec Bedrock et Athena simulés.

Lancer en local :  python -m pytest -v tests/test_repondre.py
"""

import pytest

from dataia.assistant import repondre as module
from dataia.assistant.repondre import MESSAGE_AUCUNE_DONNEE, MESSAGE_ECHEC, repondre

MODELE = "eu.amazon.nova-2-lite-v1:0"
BON_SQL = (
    "SELECT nom_commune, annee, type_bien, prix_m2_median, nb_ventes, annee_complete "
    "FROM dataia.gold_prix_m2_commune WHERE code_commune = '78646' AND annee = 2024 "
    "AND type_bien = 'Appartement' LIMIT 50"
)
RESULTAT_VERSAILLES = [
    ["nom_commune", "annee", "type_bien", "prix_m2_median", "nb_ventes", "annee_complete"],
    ["Versailles", "2024", "Appartement", "6632.0", "730", "true"],
]


class FauxBedrock:
    """Renvoie, dans l'ordre, les textes prévus ; garde les demandes reçues."""

    def __init__(self, *textes):
        self.textes = list(textes)
        self.demandes = []

    def converse(self, **kwargs):
        self.demandes.append(kwargs)
        return {
            "output": {"message": {"content": [{"text": self.textes.pop(0)}]}},
            "usage": {"inputTokens": 1000, "outputTokens": 50},
            "metrics": {"latencyMs": 300},
            "stopReason": "end_turn",
        }


class FausseAthena:
    """Exécute « instantanément » et renvoie les lignes prévues (en-tête compris)."""

    def __init__(self, lignes=None, echec=None):
        self.lignes = lignes if lignes is not None else RESULTAT_VERSAILLES
        self.echec = echec
        self.requetes = []

    def start_query_execution(self, QueryString, WorkGroup):  # noqa: N803
        self.requetes.append((QueryString, WorkGroup))
        return {"QueryExecutionId": "q1"}

    def get_query_execution(self, QueryExecutionId):  # noqa: N803
        if self.echec:
            statut = {"State": "FAILED", "StateChangeReason": self.echec}
        else:
            statut = {"State": "SUCCEEDED"}
        return {"QueryExecution": {"Status": statut, "Statistics": {"DataScannedInBytes": 42}}}

    def get_paginator(self, _nom):
        lignes = self.lignes

        class Pagination:
            def paginate(self, **_kwargs):
                rows = [{"Data": [{"VarCharValue": v} for v in ligne]} for ligne in lignes]
                return [{"ResultSet": {"Rows": rows}}]

        return Pagination()


def test_cas_nominal_deux_appels_et_reponse_redigee():
    bedrock = FauxBedrock(BON_SQL, "À Versailles, 6 632 €/m² en 2024, sur 730 ventes.")
    athena = FausseAthena()
    trace = repondre("Prix à Versailles en 2024 ?", MODELE, bedrock, athena)

    assert trace["statut"] == "ok"
    assert "6 632" in trace["reponse"]
    assert len(bedrock.demandes) == 2  # SQL puis rédaction
    assert athena.requetes[0][1] == "dataia-analytics"  # bon workgroup
    # La rédaction reçoit le résultat, pas le SQL.
    texte_redaction = bedrock.demandes[1]["messages"][0]["content"][0]["text"]
    assert "Versailles | 2024 | Appartement | 6632.0" in texte_redaction
    assert trace["tokens_entree"] == 2000
    assert trace["cout_dollars"] is not None


def test_hors_perimetre_un_seul_appel_et_pas_d_athena():
    bedrock = FauxBedrock("HORS_PERIMETRE: Lyon n'est pas couvert.")
    athena = FausseAthena()
    trace = repondre("Prix à Lyon ?", MODELE, bedrock, athena)
    assert trace["statut"] == "hors_perimetre"
    assert "Lyon" in trace["reponse"]
    assert len(bedrock.demandes) == 1
    assert athena.requetes == []


def test_reessai_apres_un_sql_refuse():
    bedrock = FauxBedrock(
        "SELECT * FROM dataia.silver_dvf LIMIT 5",  # refusé : mauvaise table
        BON_SQL,  # corrigé au 2e essai
        "Réponse rédigée.",
    )
    trace = repondre("Prix à Versailles ?", MODELE, bedrock, FausseAthena())
    assert trace["statut"] == "ok"
    assert len(trace["tentatives"]) == 2
    assert "table non autorisée" in trace["tentatives"][0]["erreur"]
    # Le 2e appel montre au modèle sa requête et l'erreur.
    deuxieme = bedrock.demandes[1]["messages"][0]["content"][0]["text"]
    assert "dataia.silver_dvf" in deuxieme and "refusée" in deuxieme


def test_deux_echecs_donnent_un_message_d_echec_sans_redaction():
    bedrock = FauxBedrock("DROP TABLE x", "DELETE FROM y")
    athena = FausseAthena()
    trace = repondre("Question piégée", MODELE, bedrock, athena)
    assert trace["statut"] == "echec_sql"
    assert trace["reponse"] == MESSAGE_ECHEC
    assert len(bedrock.demandes) == 2
    assert athena.requetes == []  # aucun SQL refusé n'est jamais exécuté


def test_erreur_athena_declenche_aussi_un_reessai():
    bedrock = FauxBedrock(BON_SQL, BON_SQL)
    athena = FausseAthena(echec="COLUMN_NOT_FOUND: prix_moyen")
    trace = repondre("Prix ?", MODELE, bedrock, athena)
    assert trace["statut"] == "echec_sql"
    assert "COLUMN_NOT_FOUND" in trace["tentatives"][0]["erreur"]


def test_resultat_vide_message_fixe_sans_appel_de_redaction():
    bedrock = FauxBedrock(BON_SQL)
    athena = FausseAthena(lignes=[RESULTAT_VERSAILLES[0]])  # en-tête seul
    trace = repondre("Maisons à Paris 02 en 2021 ?", MODELE, bedrock, athena)
    assert trace["statut"] == "aucune_donnee"
    assert trace["reponse"] == MESSAGE_AUCUNE_DONNEE
    assert len(bedrock.demandes) == 1


@pytest.mark.parametrize(
    "event", [{}, {"question": ""}, {"question": "   "}, {"question": 42}, None]
)
def test_handler_refuse_une_entree_invalide(event):
    assert module.lambda_handler(event, None)["statut"] == "entree_invalide"


def test_handler_refuse_une_question_trop_longue():
    event = {"question": "x" * (module.LONGUEUR_MAX_QUESTION + 1)}
    assert module.lambda_handler(event, None)["statut"] == "entree_invalide"


def test_handler_renvoie_l_essentiel(monkeypatch):
    bedrock = FauxBedrock(BON_SQL, "Réponse.")
    monkeypatch.setattr(module, "_clients", {"bedrock-runtime": bedrock, "athena": FausseAthena()})
    sortie = module.lambda_handler({"question": "Prix à Versailles en 2024 ?"}, None)
    assert sortie["statut"] == "ok"
    assert sortie["reponse"] == "Réponse."
    assert set(sortie) == {"statut", "reponse", "sql", "modele", "duree_ms"}
