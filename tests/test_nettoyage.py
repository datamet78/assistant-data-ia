"""Tests du nettoyage de préfixes S3, sans AWS.

FakeS3 imite list_objects_v2 (avec pagination) et delete_objects.
Lancer en local :  pytest -v tests/test_nettoyage.py
"""

import pytest

from dataia.maintenance import nettoyage

BUCKET = "bucket-de-test"


class FakeS3:
    """Imite list_objects_v2 (pages de `taille_page` objets) et delete_objects."""

    def __init__(self, cles, taille_page=1000):
        self.objets = set(cles)
        self.taille_page = taille_page
        self.appels_delete = 0

    def list_objects_v2(self, Bucket, Prefix, ContinuationToken=None):  # noqa: N803
        cles = sorted(k for k in self.objets if k.startswith(Prefix))
        debut = int(ContinuationToken or 0)
        page = cles[debut : debut + self.taille_page]
        suite = debut + self.taille_page
        reponse = {"Contents": [{"Key": k} for k in page], "IsTruncated": suite < len(cles)}
        if reponse["IsTruncated"]:
            reponse["NextContinuationToken"] = str(suite)
        return reponse

    def delete_objects(self, Bucket, Delete):  # noqa: N803
        self.appels_delete += 1
        assert len(Delete["Objects"]) <= 1000, "S3 refuse plus de 1 000 clés"
        for obj in Delete["Objects"]:
            self.objets.discard(obj["Key"])
        return {}


# --- Garde-fous sur le préfixe ----------------------------------------------------


@pytest.mark.parametrize("prefixe", ["silver/dvf/", "gold/ventes_logement/", "gold/a/b/"])
def test_prefixes_autorises(prefixe):
    nettoyage.verifier_prefixe(prefixe)  # ne lève pas d'erreur


@pytest.mark.parametrize(
    "prefixe",
    [
        "bronze/source=data-gouv/",  # bronze est intouchable
        "silver/",  # une zone entière
        "gold",  # pas un dossier
        "",  # vide
        "silver/dvf",  # pas de "/" final : viserait aussi "silver/dvf_v2/..."
        "silver/../bronze/",  # tentative de sortie
        "athena-results/",  # hors zones
    ],
)
def test_prefixes_refuses(prefixe):
    with pytest.raises(ValueError, match="préfixe refusé"):
        nettoyage.verifier_prefixe(prefixe)


def test_bronze_n_est_jamais_touche():
    s3 = FakeS3(["bronze/source=data-gouv/dataset=dvf/x.csv.gz"])
    with pytest.raises(ValueError):
        nettoyage.vider_prefixe(s3, BUCKET, "bronze/source=data-gouv/")
    assert s3.objets == {"bronze/source=data-gouv/dataset=dvf/x.csv.gz"}


# --- Suppression -------------------------------------------------------------------


def test_supprime_seulement_le_prefixe_vise():
    s3 = FakeS3(
        [
            "silver/dvf/annee=2024/departement=78/a",
            "silver/dvf/annee=2025/departement=92/b",
            "silver/dvf_autre/c",  # même début de nom, autre dossier
            "gold/ventes_logement/d",
            "bronze/source=data-gouv/e",
        ]
    )
    nombre = nettoyage.vider_prefixe(s3, BUCKET, "silver/dvf/")
    assert nombre == 2
    assert s3.objets == {
        "silver/dvf_autre/c",
        "gold/ventes_logement/d",
        "bronze/source=data-gouv/e",
    }


def test_prefixe_deja_vide_n_est_pas_une_erreur():
    s3 = FakeS3([])
    assert nettoyage.vider_prefixe(s3, BUCKET, "silver/dvf/") == 0
    assert s3.appels_delete == 0


def test_pagination_et_lots_de_1000():
    cles = [f"gold/ventes_logement/part-{i:05d}" for i in range(2500)]
    s3 = FakeS3(cles, taille_page=1000)  # 3 pages à lister
    assert nettoyage.vider_prefixe(s3, BUCKET, "gold/ventes_logement/") == 2500
    assert s3.objets == set()
    assert s3.appels_delete == 3  # 1000 + 1000 + 500


def test_echec_de_suppression_remonte_une_erreur():
    class S3EnEchec(FakeS3):
        def delete_objects(self, Bucket, Delete):  # noqa: N803
            return {"Errors": [{"Key": "silver/dvf/a", "Code": "AccessDenied"}]}

    s3 = S3EnEchec(["silver/dvf/a"])
    with pytest.raises(RuntimeError, match="en échec"):
        nettoyage.vider_prefixe(s3, BUCKET, "silver/dvf/")
