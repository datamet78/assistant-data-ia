"""Ingestion des DVF géolocalisées (data.gouv.fr) vers la zone bronze.

Ce que fait ce module, dans l'ordre :
  1. Interroger l'API publique de data.gouv.fr pour obtenir la liste des
     fichiers (« ressources ») du jeu DVF géolocalisées.
  2. Garder les fichiers annuels des années du périmètre (ex. 2021 à 2025).
  3. Comparer leur date de mise à jour avec celle notée lors du dernier
     passage (fichier d'état dans S3) : ne télécharger que le nouveau.
  4. Télécharger chaque fichier EN FLUX vers S3 (zone bronze), sans le
     charger entièrement en mémoire.
  5. Mettre à jour le fichier d'état.

Choix de conception (voir ADR 0002) :
  - Aucune bibliothèque externe : urllib (inclus dans Python) pour HTTP ;
    boto3 est fourni par le runtime Lambda. Rien à empaqueter.
  - Les dépendances (client S3, fonction de téléchargement) sont passées en
    paramètres : les tests utilisent de faux objets, sans AWS ni Internet.

Utilisation :
  - Dans Lambda : la fonction `handler` est appelée par AWS.
  - Sur ton PC, pour voir ce qui serait téléchargé (sans rien écrire) :
        python -m dataia.ingestion.dvf
"""

from __future__ import annotations

import json
import logging
import os
import re
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from dataia.paths import lake_key

# --- Paramètres de la source --------------------------------------------------

# Identifiant lisible du jeu de données dans l'URL de data.gouv.fr.
DATASET_SLUG = "demandes-de-valeurs-foncieres-geolocalisees"

# API publique de data.gouv.fr : renvoie la description du jeu en JSON,
# dont la liste de ses fichiers (« resources »).
API_URL = f"https://www.data.gouv.fr/api/1/datasets/{DATASET_SLUG}/"

# Lien de téléchargement stable d'une ressource (redirige vers le fichier).
DOWNLOAD_URL = "https://www.data.gouv.fr/datasets/r/{resource_id}"

# Où ranger les fichiers dans le data lake (voir dataia.paths.lake_key).
SOURCE = "data-gouv"
DATASET = "dvf"

# Fichier d'état : mémorise, pour chaque ressource, la date de mise à jour
# déjà téléchargée. Rangé HORS de bronze/ pour ne pas être lu par Athena.
STATE_KEY = "_state/ingestion/dvf.json"

# Années téléchargées si rien d'autre n'est précisé.
DEFAULT_YEARS = (2021, 2022, 2023, 2024, 2025)

# Délai maximal d'attente d'une réponse HTTP, en secondes.
HTTP_TIMEOUT = 60

# Les sites publics apprécient qu'on s'identifie.
USER_AGENT = "assistant-data-ia/0.1 (projet pédagogique)"

# Les fichiers annuels ont un titre qui commence par "DVF <année>",
# ex. "DVF 2024" ou "DVF 2021 (2nd semestre)". Le fichier « tout en un »
# ("DVF juillet 2021 - juin 2026 (fichier unique)") ne correspond pas : écarté.
_ANNUAL_TITLE = re.compile(r"^DVF (\d{4})\b")

logger = logging.getLogger(__name__)

# Type d'une fonction qui ouvre une URL et renvoie un flux lisible.
# Par défaut urllib.request.urlopen ; dans les tests, une fausse fonction.
Opener = Callable[..., Any]


# --- Modèle -------------------------------------------------------------------


@dataclass(frozen=True)
class Resource:
    """Un fichier annuel DVF publié sur data.gouv.fr.

    `frozen=True` rend l'objet non modifiable : une ressource décrit la
    source telle qu'elle est, on ne la change pas en cours de route.
    """

    id: str  # identifiant unique de la ressource chez data.gouv.fr
    year: int  # année couverte par le fichier
    title: str  # titre affiché, ex. "DVF 2024"
    last_modified: str  # date de mise à jour annoncée par l'API (texte ISO)

    @property
    def download_url(self) -> str:
        return DOWNLOAD_URL.format(resource_id=self.id)


# --- 1. Lire la liste des fichiers ---------------------------------------------


def fetch_dataset(opener: Opener = urllib.request.urlopen) -> dict[str, Any]:
    """Appelle l'API de data.gouv.fr et renvoie la description du jeu (JSON)."""
    request = urllib.request.Request(API_URL, headers={"User-Agent": USER_AGENT})
    with opener(request, timeout=HTTP_TIMEOUT) as response:
        return json.load(response)


def select_resources(dataset: dict[str, Any], years: Iterable[int]) -> list[Resource]:
    """Garde les fichiers annuels des années demandées.

    Règles :
      - seulement les ressources principales (pas la documentation) ;
      - seulement les titres "DVF <année>" ;
      - si deux fichiers couvrent la même année, on garde le plus récent.
    """
    wanted = set(years)
    by_year: dict[int, Resource] = {}

    for raw in dataset.get("resources", []):
        # "type" vaut "main" pour les fichiers de données principaux.
        if raw.get("type", "main") != "main":
            continue

        title = (raw.get("title") or "").strip()
        match = _ANNUAL_TITLE.match(title)
        if not match:
            continue

        year = int(match.group(1))
        if year not in wanted:
            continue

        resource = Resource(
            id=raw["id"],
            year=year,
            title=title,
            last_modified=raw.get("last_modified") or "",
        )
        current = by_year.get(year)
        # Les dates ISO (AAAA-MM-JJ...) se comparent correctement comme du texte.
        if current is None or resource.last_modified > current.last_modified:
            by_year[year] = resource

    return [by_year[year] for year in sorted(by_year)]


# --- 2. Savoir ce qui est nouveau ----------------------------------------------


def load_state(s3: Any, bucket: str) -> dict[str, Any]:
    """Lit le fichier d'état dans S3. Renvoie {} au tout premier passage."""
    listing = s3.list_objects_v2(Bucket=bucket, Prefix=STATE_KEY)
    if listing.get("KeyCount", 0) == 0:
        return {}
    body = s3.get_object(Bucket=bucket, Key=STATE_KEY)["Body"].read()
    return json.loads(body)


def save_state(s3: Any, bucket: str, state: dict[str, Any]) -> None:
    """Écrit le fichier d'état dans S3 (JSON lisible, trié)."""
    s3.put_object(
        Bucket=bucket,
        Key=STATE_KEY,
        Body=json.dumps(state, indent=2, sort_keys=True).encode("utf-8"),
        ContentType="application/json",
    )


def needs_download(resource: Resource, state: dict[str, Any]) -> bool:
    """Vrai si la ressource n'a jamais été téléchargée ou a changé depuis."""
    known = state.get(resource.id, {})
    return known.get("last_modified") != resource.last_modified


def bronze_key(resource: Resource, ingestion_date: date) -> str:
    """Chemin du fichier en bronze, ex.
    bronze/source=data-gouv/dataset=dvf/ingestion_date=2026-12-06/dvf_2024.csv.gz
    """
    return lake_key("bronze", SOURCE, DATASET, ingestion_date, f"dvf_{resource.year}.csv.gz")


# --- 3. Télécharger --------------------------------------------------------------


def download_to_s3(
    resource: Resource,
    s3: Any,
    bucket: str,
    key: str,
    opener: Opener = urllib.request.urlopen,
) -> None:
    """Télécharge le fichier et l'envoie dans S3 au fil de l'eau.

    `upload_fileobj` lit le flux HTTP par morceaux et les envoie à S3 en
    plusieurs parties : un fichier de 130 Mo ne prend jamais 130 Mo en mémoire.
    Les métadonnées gardent la trace de l'origine du fichier dans S3.
    """
    request = urllib.request.Request(resource.download_url, headers={"User-Agent": USER_AGENT})
    with opener(request, timeout=HTTP_TIMEOUT) as response:
        s3.upload_fileobj(
            response,
            bucket,
            key,
            ExtraArgs={
                "ContentType": "application/gzip",
                "Metadata": {
                    "source-resource-id": resource.id,
                    "source-last-modified": resource.last_modified,
                },
            },
        )


# --- 4. Tout enchaîner -------------------------------------------------------------


def run(
    s3: Any,
    bucket: str,
    years: Iterable[int] = DEFAULT_YEARS,
    today: date | None = None,
    opener: Opener = urllib.request.urlopen,
) -> dict[str, Any]:
    """Exécute une ingestion complète et renvoie un résumé.

    Le résumé est renvoyé à Step Functions, qui l'affiche dans la console :
    {"ingestion_date": "...", "downloaded": [...], "skipped": [...]}.
    """
    today = today or datetime.now(UTC).date()
    resources = select_resources(fetch_dataset(opener), years)
    state = load_state(s3, bucket)

    downloaded: list[str] = []
    skipped: list[int] = []

    for resource in resources:
        if not needs_download(resource, state):
            logger.info("DVF %s inchangé, ignoré", resource.year)
            skipped.append(resource.year)
            continue

        key = bronze_key(resource, today)
        logger.info("Téléchargement de %s vers s3://%s/%s", resource.title, bucket, key)
        download_to_s3(resource, s3, bucket, key, opener)

        # On enregistre l'état APRÈS CHAQUE fichier : si l'exécution s'arrête
        # au milieu, les fichiers déjà reçus ne seront pas retéléchargés.
        state[resource.id] = {
            "year": resource.year,
            "title": resource.title,
            "last_modified": resource.last_modified,
            "key": key,
        }
        save_state(s3, bucket, state)
        downloaded.append(key)

    return {
        "ingestion_date": today.isoformat(),
        "downloaded": downloaded,
        "skipped": skipped,
    }


def parse_years(text: str | None) -> tuple[int, ...]:
    """Transforme "2021,2022, 2023" en (2021, 2022, 2023)."""
    if not text:
        return DEFAULT_YEARS
    return tuple(int(part) for part in text.split(",") if part.strip())


# --- Points d'entrée -----------------------------------------------------------------


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Point d'entrée appelé par AWS Lambda.

    Configuration par variables d'environnement (définies par Terraform) :
      LAKE_BUCKET : nom du bucket du data lake (obligatoire)
      DVF_YEARS   : années à ingérer, ex. "2021,2022,2023,2024,2025"
    """
    import boto3  # importé ici : fourni par Lambda, inutile pour les tests

    logging.getLogger().setLevel(logging.INFO)
    return run(
        s3=boto3.client("s3"),
        bucket=os.environ["LAKE_BUCKET"],
        years=parse_years(os.environ.get("DVF_YEARS")),
    )


def main() -> None:
    """Mode « essai à blanc » sur ton PC : affiche ce qui serait téléchargé."""
    years = parse_years(os.environ.get("DVF_YEARS"))
    for resource in select_resources(fetch_dataset(), years):
        print(f"{resource.year}  {resource.title:<30} maj {resource.last_modified}")
        print(f"      {resource.download_url}")


if __name__ == "__main__":
    main()
