"""Tests de l'ingestion DVF, sans AWS ni Internet.

On remplace :
  - S3 par FakeS3 : un dictionnaire {clé: contenu} qui imite les 4 méthodes
    utilisées par le module ;
  - data.gouv.fr par fake_opener : une fonction qui renvoie des réponses
    préparées à l'avance selon l'URL demandée.

Lancer en local :  pytest -v tests/test_ingestion_dvf.py
"""

import io
import json
from datetime import date

import pytest

from dataia.ingestion import dvf

BUCKET = "bucket-de-test"

# Réponse simulée de l'API data.gouv.fr (version réduite de la vraie).
FAKE_DATASET = {
    "resources": [
        {
            "id": "r2021",
            "title": "DVF 2021 (2nd semestre)",
            "type": "main",
            "last_modified": "2026-04-20T10:00:00",
        },
        {
            "id": "r2024",
            "title": "DVF 2024",
            "type": "main",
            "last_modified": "2026-04-20T10:00:00",
        },
        {
            "id": "r2026",
            "title": "DVF 2026 (1er semestre)",
            "type": "main",
            "last_modified": "2026-07-17T10:00:00",
        },
        {
            "id": "unique",
            "title": "DVF juillet 2021 - juin 2026 (fichier unique)",
            "type": "main",
            "last_modified": "2026-07-17T10:00:00",
        },
        {
            "id": "notice",
            "title": "Notice",
            "type": "documentation",
            "last_modified": "2026-07-17T10:00:00",
        },
    ]
}


# --- Faux objets -----------------------------------------------------------------


class FakeS3:
    """Imite le client S3 de boto3, en mémoire."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.metadata: dict[str, dict] = {}

    def list_objects_v2(self, Bucket, Prefix):  # noqa: N803 (noms imposés par boto3)
        count = sum(1 for key in self.objects if key.startswith(Prefix))
        return {"KeyCount": count}

    def get_object(self, Bucket, Key):  # noqa: N803
        return {"Body": io.BytesIO(self.objects[Key])}

    def put_object(self, Bucket, Key, Body, ContentType=None):  # noqa: N803
        self.objects[Key] = Body

    def upload_fileobj(self, Fileobj, Bucket, Key, ExtraArgs=None):  # noqa: N803
        self.objects[Key] = Fileobj.read()
        self.metadata[Key] = (ExtraArgs or {}).get("Metadata", {})


def make_opener(dataset=FAKE_DATASET):
    """Fabrique un faux urlopen qui répond selon l'URL demandée."""
    calls = []

    def fake_opener(request, timeout):
        url = request.full_url
        calls.append(url)
        if url == dvf.API_URL:
            return io.BytesIO(json.dumps(dataset).encode())
        # Pour un fichier : un contenu factice qui contient l'identifiant.
        resource_id = url.rsplit("/", 1)[-1]
        return io.BytesIO(f"contenu de {resource_id}".encode())

    fake_opener.calls = calls
    return fake_opener


# --- select_resources ------------------------------------------------------------------


def test_garde_seulement_les_annees_demandees():
    resources = dvf.select_resources(FAKE_DATASET, years=[2021, 2024])
    assert [r.year for r in resources] == [2021, 2024]


def test_ecarte_fichier_unique_et_documentation():
    resources = dvf.select_resources(FAKE_DATASET, years=range(2020, 2030))
    ids = {r.id for r in resources}
    assert "unique" not in ids
    assert "notice" not in ids


def test_garde_le_plus_recent_si_deux_fichiers_pour_une_annee():
    dataset = {
        "resources": [
            {"id": "ancien", "title": "DVF 2024", "last_modified": "2025-04-01"},
            {"id": "recent", "title": "DVF 2024", "last_modified": "2026-04-01"},
        ]
    }
    [resource] = dvf.select_resources(dataset, years=[2024])
    assert resource.id == "recent"


def test_url_de_telechargement_stable():
    [resource] = dvf.select_resources(FAKE_DATASET, years=[2024])
    assert resource.download_url == "https://www.data.gouv.fr/datasets/r/r2024"


# --- needs_download et bronze_key ---------------------------------------------------------


def test_needs_download():
    [resource] = dvf.select_resources(FAKE_DATASET, years=[2024])
    assert dvf.needs_download(resource, state={}) is True  # jamais vu
    same = {"r2024": {"last_modified": resource.last_modified}}
    assert dvf.needs_download(resource, state=same) is False  # inchangé
    older = {"r2024": {"last_modified": "2025-01-01T00:00:00"}}
    assert dvf.needs_download(resource, state=older) is True  # mis à jour


def test_bronze_key():
    [resource] = dvf.select_resources(FAKE_DATASET, years=[2024])
    key = dvf.bronze_key(resource, date(2026, 12, 6))
    assert key == ("bronze/source=data-gouv/dataset=dvf/ingestion_date=2026-12-06/dvf_2024.csv.gz")


# --- run : le scénario complet -------------------------------------------------------------


def test_premier_passage_telecharge_tout_et_enregistre_l_etat():
    s3, opener = FakeS3(), make_opener()

    summary = dvf.run(s3, BUCKET, years=[2021, 2024], today=date(2026, 12, 6), opener=opener)

    assert summary["skipped"] == []
    assert len(summary["downloaded"]) == 2
    key_2024 = "bronze/source=data-gouv/dataset=dvf/ingestion_date=2026-12-06/dvf_2024.csv.gz"
    assert s3.objects[key_2024] == b"contenu de r2024"
    assert s3.metadata[key_2024]["source-resource-id"] == "r2024"

    state = json.loads(s3.objects[dvf.STATE_KEY])
    assert set(state) == {"r2021", "r2024"}


def test_second_passage_sans_nouveaute_ne_telecharge_rien():
    s3 = FakeS3()
    dvf.run(s3, BUCKET, years=[2021, 2024], today=date(2026, 12, 6), opener=make_opener())

    opener = make_opener()
    summary = dvf.run(s3, BUCKET, years=[2021, 2024], today=date(2027, 1, 6), opener=opener)

    assert summary["downloaded"] == []
    assert summary["skipped"] == [2021, 2024]
    assert opener.calls == [dvf.API_URL]  # seule l'API a été appelée


def test_un_fichier_mis_a_jour_est_retelecharge_seul():
    s3 = FakeS3()
    dvf.run(s3, BUCKET, years=[2021, 2024], today=date(2026, 12, 6), opener=make_opener())

    updated = json.loads(json.dumps(FAKE_DATASET))  # copie profonde
    updated["resources"][1]["last_modified"] = "2026-10-15T10:00:00"  # DVF 2024 republié
    summary = dvf.run(
        s3, BUCKET, years=[2021, 2024], today=date(2027, 1, 6), opener=make_opener(updated)
    )

    assert summary["downloaded"] == [
        "bronze/source=data-gouv/dataset=dvf/ingestion_date=2027-01-06/dvf_2024.csv.gz"
    ]
    assert summary["skipped"] == [2021]


# --- parse_years ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, expected",
    [
        (None, dvf.DEFAULT_YEARS),
        ("", dvf.DEFAULT_YEARS),
        ("2024", (2024,)),
        ("2021, 2022,2023", (2021, 2022, 2023)),
    ],
)
def test_parse_years(text, expected):
    assert dvf.parse_years(text) == expected
