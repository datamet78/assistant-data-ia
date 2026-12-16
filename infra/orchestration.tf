# =============================================================================
# INFRA — orchestration.tf
# -----------------------------------------------------------------------------
# Automatisation complète du pipeline DVF (étape 2f) :
#   1. un sujet SNS d'alerte, avec un abonnement e-mail ;
#   2. le rôle du workflow ;
#   3. le workflow Step Functions (définition : workflow/pipeline_dvf.asl.json),
#      qui exécute les requêtes SQL du dossier sql/ ;
#   4. une planification mensuelle (EventBridge Scheduler).
# =============================================================================

# Adresse qui reçoit les alertes. Fournie par le secret GitHub ALERT_EMAIL
# (TF_VAR_alert_email dans ci.yml). "sensitive" la masque dans les journaux du
# pipeline : le dépôt est public, ses journaux aussi.
variable "alert_email" {
  description = "Adresse e-mail des alertes du pipeline."
  type        = string
  sensitive   = true

  validation {
    condition     = can(regex("^[^@ ]+@[^@ ]+[.][^@ ]+$", var.alert_email))
    error_message = "alert_email est vide ou invalide : vérifier le secret GitHub ALERT_EMAIL."
  }
}

locals {
  lake_bucket_arn = aws_s3_bucket.lake.arn

  # Rend une requête SQL du dossier sql/ prête pour le workflow :
  #   - templatefile remplace ${lake_bucket} par le vrai nom du bucket ;
  #   - jsonencode l'entoure de guillemets et échappe les caractères spéciaux,
  #     pour l'insérer telle quelle dans la définition JSON du workflow.
  sql_vars = { lake_bucket = aws_s3_bucket.lake.bucket }
}

# --- 1. Les alertes ----------------------------------------------------------------
resource "aws_sns_topic" "alertes" {
  name = "${var.project}-alertes"
}

# L'abonnement reste « en attente » tant que le lien du mail de confirmation
# envoyé par AWS n'a pas été cliqué.
resource "aws_sns_topic_subscription" "alertes_email" {
  topic_arn = aws_sns_topic.alertes.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# --- 2. Le rôle du workflow -------------------------------------------------------------
data "aws_iam_policy_document" "workflow_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["states.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "workflow" {
  name                 = "${var.project}-wl-workflow"
  assume_role_policy   = data.aws_iam_policy_document.workflow_trust.json
  permissions_boundary = local.workload_boundary_arn
}

data "aws_iam_policy_document" "workflow_permissions" {
  # Appeler les deux Lambda du projet.
  statement {
    sid     = "InvokeLambdas"
    actions = ["lambda:InvokeFunction"]
    resources = [
      aws_lambda_function.ingestion.arn,
      aws_lambda_function.nettoyage.arn,
    ]
  }

  # Lancer des requêtes dans le workgroup des transformations, et lire leurs résultats.
  statement {
    sid = "AthenaEtl"
    actions = [
      "athena:StartQueryExecution",
      "athena:GetQueryExecution",
      "athena:GetQueryResults",
      "athena:StopQueryExecution",
    ]
    resources = [aws_athena_workgroup.etl.arn]
  }

  # Les requêtes lisent et modifient le catalogue (CREATE TABLE, DROP TABLE).
  statement {
    sid = "GlueCatalog"
    actions = [
      "glue:GetDatabase",
      "glue:GetTable",
      "glue:GetTables",
      "glue:GetPartition",
      "glue:GetPartitions",
      "glue:CreateTable",
      "glue:UpdateTable",
      "glue:DeleteTable",
      "glue:CreatePartition",
      "glue:BatchCreatePartition",
      "glue:DeletePartition",
      "glue:BatchDeletePartition",
    ]
    resources = [
      "arn:aws:glue:${var.region}:${data.aws_caller_identity.current.account_id}:catalog",
      aws_glue_catalog_database.dataia.arn,
      "arn:aws:glue:${var.region}:${data.aws_caller_identity.current.account_id}:table/${aws_glue_catalog_database.dataia.name}/*",
    ]
  }

  # Lire tout le lake (bronze, silver, gold, résultats).
  statement {
    sid       = "ReadLake"
    actions   = ["s3:GetObject", "s3:ListBucket", "s3:GetBucketLocation"]
    resources = [local.lake_bucket_arn, "${local.lake_bucket_arn}/*"]
  }

  # Écrire seulement dans silver/, gold/ et les résultats des requêtes.
  statement {
    sid = "WriteSilverGoldResults"
    actions = [
      "s3:PutObject",
      "s3:AbortMultipartUpload",
      "s3:ListMultipartUploadParts",
    ]
    resources = [
      "${local.lake_bucket_arn}/silver/*",
      "${local.lake_bucket_arn}/gold/*",
      "${local.lake_bucket_arn}/athena-results/*",
    ]
  }

  statement {
    sid       = "ListMultipartUploads"
    actions   = ["s3:ListBucketMultipartUploads"]
    resources = [local.lake_bucket_arn]
  }

  # Publier une alerte.
  statement {
    sid       = "PublishAlerts"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alertes.arn]
  }
}

resource "aws_iam_role_policy" "workflow" {
  name   = "workflow"
  role   = aws_iam_role.workflow.id
  policy = data.aws_iam_policy_document.workflow_permissions.json
}

# --- 3. Le workflow ----------------------------------------------------------------------
resource "aws_sfn_state_machine" "pipeline_dvf" {
  name     = "${var.project}-pipeline-dvf"
  role_arn = aws_iam_role.workflow.arn
  type     = "STANDARD"

  # La définition vit dans un fichier JSON lisible ; templatefile y insère les
  # noms des ressources et le texte des requêtes SQL.
  definition = templatefile("${path.module}/workflow/pipeline_dvf.asl.json", {
    fn_ingestion        = aws_lambda_function.ingestion.arn
    fn_nettoyage        = aws_lambda_function.nettoyage.arn
    workgroup           = aws_athena_workgroup.etl.name
    database            = aws_glue_catalog_database.dataia.name
    topic_arn           = aws_sns_topic.alertes.arn
    sql_silver          = jsonencode(templatefile("${path.module}/../sql/silver/silver_dvf.sql", local.sql_vars))
    sql_controle_silver = jsonencode(templatefile("${path.module}/../sql/controles/controle_silver.sql", local.sql_vars))
    sql_gold_ventes     = jsonencode(templatefile("${path.module}/../sql/gold/gold_ventes_logement.sql", local.sql_vars))
    sql_test_gold       = jsonencode(templatefile("${path.module}/../sql/controles/test_gold_cas_connus.sql", local.sql_vars))
    sql_gold_prix       = jsonencode(templatefile("${path.module}/../sql/gold/gold_prix_m2_commune.sql", local.sql_vars))
  })

  depends_on = [aws_iam_role_policy.workflow]
}

# --- 4. La planification mensuelle ------------------------------------------------------------
data "aws_iam_policy_document" "scheduler_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "scheduler" {
  name                 = "${var.project}-wl-scheduler"
  assume_role_policy   = data.aws_iam_policy_document.scheduler_trust.json
  permissions_boundary = local.workload_boundary_arn
}

data "aws_iam_policy_document" "scheduler_permissions" {
  statement {
    actions   = ["states:StartExecution"]
    resources = [aws_sfn_state_machine.pipeline_dvf.arn]
  }
}

resource "aws_iam_role_policy" "scheduler" {
  name   = "start-pipeline"
  role   = aws_iam_role.scheduler.id
  policy = data.aws_iam_policy_document.scheduler_permissions.json
}

resource "aws_scheduler_schedule" "pipeline_mensuel" {
  name        = "${var.project}-pipeline-mensuel"
  description = "Lance le pipeline DVF le 5 de chaque mois a 6 h (heure de Paris)"

  # Format cron d'AWS : minute heure jour-du-mois mois jour-de-semaine année.
  schedule_expression          = "cron(0 6 5 * ? *)"
  schedule_expression_timezone = "Europe/Paris"

  flexible_time_window {
    mode = "OFF" # à l'heure exacte
  }

  target {
    arn      = aws_sfn_state_machine.pipeline_dvf.arn
    role_arn = aws_iam_role.scheduler.arn
    input    = jsonencode({}) # pas de {"forcer": true} : ne reconstruit que s'il y a du nouveau
  }
}

output "workflow_name" {
  description = "Nom du workflow Step Functions."
  value       = aws_sfn_state_machine.pipeline_dvf.name
}

output "athena_workgroup_etl" {
  description = "Workgroup Athena des transformations."
  value       = aws_athena_workgroup.etl.name
}
