"""Vider un préfixe S3 de silver ou de gold avant sa reconstruction.

Pourquoi ce module ?
  Avant de reconstruire une table silver ou gold (CREATE TABLE AS SELECT),
  il faut supprimer la table (DROP TABLE, fait par Athena) ET ses fichiers
  dans S3 : DROP TABLE ne supprime que la description de la table, et Athena
  refuse d'écrire dans un dossier qui n'est pas vide. Ni Athena ni Step
  Functions ne savent vider simplement un préfixe S3 : cette Lambda le fait.

Garde-fous (défense en profondeur, en plus des droits IAM) :
  - seuls les préfixes sous "silver/" ou "gold/" sont acceptés : bronze, qui
    contient la donnée brute impossible à recréer sans retélécharger, est
    intouchable ;
  - le préfixe doit désigner un dossier de table ("silver/dvf/"), jamais une
    zone entière ("silver/").

Le bucket étant versionné, une suppression crée un « marqueur de
suppression » : les fichiers restent récupérables 30 jours (règle de cycle
de vie), ce qui permet de revenir en arrière en cas de problème.

Appel (depuis Step Functions) : {"prefixe": "silver/dvf/"}
Réponse : {"prefixe": "silver/dvf/", "objets_supprimes": 45}
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

# Un préfixe autorisé : une zone (silver ou gold), puis au moins un dossier,
# en minuscules, chiffres, tirets ou tirets bas, terminé par "/".
# OK : "silver/dvf/", "gold/ventes_logement/"
# KO : "bronze/...", "silver/", "gold", "silver/../bronze/"
_PREFIXE_AUTORISE = re.compile(r"^(silver|gold)/([a-z0-9_-]+/)+$")

# DeleteObjects accepte au plus 1 000 clés par appel.
TAILLE_LOT = 1000

logger = logging.getLogger(__name__)


def verifier_prefixe(prefixe: str) -> None:
    """Lève une ValueError si le préfixe n'est pas un dossier de silver ou gold."""
    if not _PREFIXE_AUTORISE.fullmatch(prefixe or ""):
        raise ValueError(
            f"préfixe refusé : {prefixe!r} (attendu : un dossier sous silver/ ou gold/, "
            "ex. 'silver/dvf/')"
        )


def lister_cles(s3: Any, bucket: str, prefixe: str) -> list[str]:
    """Renvoie toutes les clés (noms d'objets) commençant par le préfixe.

    list_objects_v2 renvoie au plus 1 000 objets par appel : on suit le
    « jeton de continuation » tant qu'il y a une page suivante.
    """
    cles: list[str] = []
    jeton: str | None = None
    while True:
        params: dict[str, Any] = {"Bucket": bucket, "Prefix": prefixe}
        if jeton:
            params["ContinuationToken"] = jeton
        page = s3.list_objects_v2(**params)
        cles.extend(obj["Key"] for obj in page.get("Contents", []))
        if not page.get("IsTruncated"):
            return cles
        jeton = page["NextContinuationToken"]


def vider_prefixe(s3: Any, bucket: str, prefixe: str) -> int:
    """Supprime tous les objets sous le préfixe, par lots de 1 000.

    Renvoie le nombre d'objets supprimés. Un préfixe déjà vide n'est pas une
    erreur (0) : la fonction est idempotente, on peut la relancer sans risque.
    """
    verifier_prefixe(prefixe)
    cles = lister_cles(s3, bucket, prefixe)

    for debut in range(0, len(cles), TAILLE_LOT):
        lot = cles[debut : debut + TAILLE_LOT]
        reponse = s3.delete_objects(
            Bucket=bucket,
            Delete={"Objects": [{"Key": cle} for cle in lot], "Quiet": True},
        )
        # En mode "Quiet", S3 ne renvoie que les échecs.
        erreurs = reponse.get("Errors", [])
        if erreurs:
            raise RuntimeError(f"{len(erreurs)} suppression(s) en échec : {erreurs[:3]}")

    logger.info("%s objet(s) supprimé(s) sous s3://%s/%s", len(cles), bucket, prefixe)
    return len(cles)


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Point d'entrée Lambda. Variable d'environnement : LAKE_BUCKET."""
    import boto3  # fourni par Lambda, inutile pour les tests

    logging.getLogger().setLevel(logging.INFO)
    prefixe = event.get("prefixe", "")
    nombre = vider_prefixe(boto3.client("s3"), os.environ["LAKE_BUCKET"], prefixe)
    return {"prefixe": prefixe, "objets_supprimes": nombre}
