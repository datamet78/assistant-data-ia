"""Tests du RAG sans AWS : la Knowledge Base et le modèle sont simulés."""

import pytest

from dataia.rag.rag import lire, repondre

PASSAGES = [
    {"origine": "projet", "fichier": "0002-data-lake-dvf.md", "texte": "VEFA exclues"},
    {"origine": "general", "fichier": "vademecum.pdf", "texte": "VEFA"},
]


def test_lire_retrouve_le_type_le_texte_et_les_sources():
    resultat = lire("TYPE: reponse\nREPONSE: Le neuf est exclu.\nSOURCES: 1", PASSAGES)
    assert resultat == {
        "type": "reponse",
        "reponse": "Le neuf est exclu.",
        "sources": ["0002-data-lake-dvf.md"],
    }


def test_lire_refuse_une_reponse_sans_source_reelle():
    # Le passage 9 n'existe pas : la source est inventée.
    assert lire("TYPE: reponse\nREPONSE: Oui.\nSOURCES: 9", PASSAGES)["type"] == "sans_source"


def test_lire_signale_un_format_inconnu():
    assert lire("Bonjour !", PASSAGES)["type"] == "format_invalide"


@pytest.mark.parametrize(
    ("brut", "type_", "texte"),
    [
        # Réponses réelles de Nova 2 Lite (16/12/2026), raccourcies.
        ("reponse: Elles relèvent du livre foncier.\nSOURCES: 2", "reponse", "Elles relèvent"),
        ("absent\nREPONSE: Les passages ne précisent pas.\nSOURCES: 2,1", "absent", "Les passages"),
        ("REFUS: La question demande un conseil.\nSOURCES:", "refus", "La question"),
        ("refus\nREPONSE: Je ne peux pas répondre.", "refus", "Je ne peux"),
        (
            "**TYPE:** renvoi_sql\n**RÉPONSE:** Voir l'autre.\n**SOURCES:** aucune",
            "renvoi_sql",
            "Voir",
        ),
    ],
)
def test_lire_tolere_les_variantes_de_forme(brut, type_, texte):
    resultat = lire(brut, PASSAGES)
    assert resultat["type"] == type_
    assert resultat["reponse"].startswith(texte)
    assert "SOURCES" not in resultat["reponse"]


class FauxAgent:
    def __init__(self):
        self.origines = []

    def retrieve(self, **demande):
        filtre = demande["retrievalConfiguration"]["vectorSearchConfiguration"]["filter"]
        origine = filtre["equals"]["value"]
        self.origines.append(origine)
        uri = f"s3://lake/documents/{origine}/{origine}.md"
        return {
            "retrievalResults": [
                {"location": {"s3Location": {"uri": uri}}, "content": {"text": "extrait"}}
            ]
        }


class FauxBedrock:
    def converse(self, **demande):
        self.message = demande["messages"][0]["content"][0]["text"]
        texte = "TYPE: refus\nREPONSE: Je ne donne pas de conseil.\nSOURCES: aucune"
        return {
            "output": {"message": {"content": [{"text": texte}]}},
            "usage": {"inputTokens": 1000, "outputTokens": 100},
        }


def test_repondre_cherche_dans_les_deux_origines():
    agent, bedrock = FauxAgent(), FauxBedrock()
    resultat = repondre("Faut-il acheter ?", "KB", agent=agent, bedrock=bedrock)
    assert agent.origines == ["projet", "general"]
    assert "[1] origine : projet" in bedrock.message
    assert "[2] origine : general" in bedrock.message
    assert resultat["type"] == "refus"
    assert resultat["sources"] == []
