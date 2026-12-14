# =============================================================================
# BOOTSTRAP — analytics.tf
# -----------------------------------------------------------------------------
# Droits supplémentaires du rôle "apply" pour déployer la couche d'analyse :
#   - le catalogue Glue (la base "dataia" et ses tables) ;
#   - les workgroups Athena du projet (nommés "dataia-*").
# Ajouté à l'étape 2d.
#
# Pas de risque d'élévation de privilèges ici : ces ressources ne donnent
# aucun droit à personne, elles DÉCRIVENT des données (Glue) ou CONFIGURENT
# un espace de requêtes (Athena).
# =============================================================================

locals {
  # Glue exige que la permission porte aussi sur le « catalogue » du compte,
  # en plus de la base et des tables.
  glue_catalog_arn  = "arn:aws:glue:${var.region}:${local.account_id}:catalog"
  glue_database_arn = "arn:aws:glue:${var.region}:${local.account_id}:database/${var.project}"
  glue_tables_arn   = "arn:aws:glue:${var.region}:${local.account_id}:table/${var.project}/*"

  athena_workgroups_arn = "arn:aws:athena:${var.region}:${local.account_id}:workgroup/${var.project}-*"
}

data "aws_iam_policy_document" "deploy_analytics" {
  # --- Catalogue Glue : la base "dataia" et ses tables, rien d'autre ----------
  statement {
    sid       = "GlueProjectCatalog"
    actions   = ["glue:*"]
    resources = [local.glue_catalog_arn, local.glue_database_arn, local.glue_tables_arn]
  }

  # --- Workgroups Athena du projet ("dataia-*") -------------------------------
  statement {
    sid       = "AthenaProjectWorkgroups"
    actions   = ["athena:*"]
    resources = [local.athena_workgroups_arn]
  }
}

resource "aws_iam_role_policy" "apply_deploy_analytics" {
  name   = "deploy-analytics"
  role   = aws_iam_role.github_apply.id
  policy = data.aws_iam_policy_document.deploy_analytics.json
}
