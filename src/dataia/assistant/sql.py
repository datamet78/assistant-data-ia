"""Extraction et validation du SQL produit par le modèle (étape 3).

Ce module ne parle ni à Bedrock ni à Athena : il ne fait que contrôler du
texte. Il est donc entièrement testable sans AWS (tests/test_sql.py).

C'est UNE des couches de défense, pas la seule :
  1. le prompt demande un SELECT sur la table gold autorisée ;
  2. CE MODULE refuse tout ce qui n'est pas un SELECT unique sur cette table ;
  3. le rôle IAM de l'assistant (étape 3d) n'aura que la lecture sur gold ;
  4. le workgroup dataia-analytics plafonne chaque requête à 1 Go lu.
Si une couche cède (le modèle désobéit, une astuce passe la validation), les
suivantes tiennent. La seule garantie absolue est l'IAM (couche 3).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

TABLE_AUTORISEE = "dataia.gold_prix_m2_commune"
LIMITE_MAX = 50
PREFIXE_HORS_PERIMETRE = "HORS_PERIMETRE"

# Mots-clés interdits : écriture, modification du catalogue, commandes Athena
# particulières. \b = frontière de mot (« DROP » oui, « dropdown » non).
MOTS_INTERDITS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|CREATE|ALTER|MERGE|GRANT|REVOKE|UNLOAD|"
    r"MSCK|REPAIR|CALL|SHOW|DESCRIBE|EXPLAIN|PREPARE|EXECUTE|DEALLOCATE)\b",
    re.IGNORECASE,
)
# Toute table citée après FROM ou JOIN (une sous-requête « FROM ( » n'est pas
# capturée, car « ( » n'est pas dans la classe de caractères).
TABLES_CITEES = re.compile(r"\b(?:FROM|JOIN)\s+([\w.\"`]+)", re.IGNORECASE)
# Toute mention d'une table du lake ou du catalogue, où qu'elle soit dans la
# requête : couvre la jointure par virgule, que TABLES_CITEES ne voit pas.
TABLES_DU_LAKE = re.compile(r"\b(?:bronze|silver|gold)_\w+|\binformation_schema\b", re.IGNORECASE)
LIMIT_FINAL = re.compile(r"\bLIMIT\s+(\d+)\s*$", re.IGNORECASE)
# Bloc de code Markdown que certains modèles ajoutent malgré la consigne,
# parfois suivi d'explications : on ne garde que le contenu du premier bloc.
BLOC_MARKDOWN = re.compile(r"```(?:sql)?\s*(.*?)\s*```", re.IGNORECASE | re.DOTALL)


class SqlRefuse(ValueError):
    """Le SQL produit par le modèle ne respecte pas les règles."""


@dataclass(frozen=True)
class HorsPerimetre:
    """Le modèle a jugé la question hors du périmètre des données."""

    raison: str


def extraire(texte: str) -> str | HorsPerimetre:
    """Nettoie la réponse brute du modèle.

    Renvoie soit le SQL (sans bloc Markdown ni point-virgule final), soit un
    HorsPerimetre si le modèle a utilisé la porte de sortie prévue.
    """
    texte = texte.strip()
    bloc = BLOC_MARKDOWN.search(texte)
    if bloc:
        texte = bloc.group(1).strip()
    if texte.upper().startswith(PREFIXE_HORS_PERIMETRE):
        raison = texte[len(PREFIXE_HORS_PERIMETRE) :].lstrip(" :").strip()
        return HorsPerimetre(raison or "question hors périmètre")
    return texte.rstrip().rstrip(";").rstrip()


def valider(sql: str) -> str:
    """Vérifie que `sql` est un SELECT unique, sur la seule table autorisée,
    terminé par un LIMIT raisonnable. Renvoie le SQL tel quel s'il est accepté,
    lève SqlRefuse sinon (avec la raison, utile au journal et au débogage)."""
    if not sql:
        raise SqlRefuse("réponse vide")
    if not re.match(r"^\s*SELECT\b", sql, re.IGNORECASE):
        raise SqlRefuse("la requête doit commencer par SELECT")
    if ";" in sql:
        raise SqlRefuse("une seule instruction est autorisée (point-virgule trouvé)")
    if "--" in sql or "/*" in sql:
        raise SqlRefuse("les commentaires SQL sont interdits")
    interdit = MOTS_INTERDITS.search(sql)
    if interdit:
        raise SqlRefuse(f"mot-clé interdit : {interdit.group(1).upper()}")
    tables = {t.strip('"`').lower() for t in TABLES_CITEES.findall(sql)}
    if not tables:
        raise SqlRefuse("aucune table trouvée après FROM")
    autres = tables - {TABLE_AUTORISEE}
    if autres:
        raise SqlRefuse(f"table non autorisée : {', '.join(sorted(autres))}")
    nom_autorise = TABLE_AUTORISEE.split(".")[-1]
    mentions = {t.lower() for t in TABLES_DU_LAKE.findall(sql)} - {nom_autorise}
    if mentions:
        raise SqlRefuse(f"table non autorisée : {', '.join(sorted(mentions))}")
    limite = LIMIT_FINAL.search(sql)
    if not limite:
        raise SqlRefuse("la requête doit se terminer par LIMIT")
    if int(limite.group(1)) > LIMITE_MAX:
        raise SqlRefuse(f"LIMIT supérieur à {LIMITE_MAX}")
    return sql
