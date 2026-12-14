# =============================================================================
# BOOTSTRAP — orchestration.tf
# -----------------------------------------------------------------------------
# Droits nécessaires à l'automatisation du data lake (étape 2f) :
#   1. le PLAFOND des rôles de workloads est élargi : le workflow (Step
#      Functions) doit pouvoir lancer des requêtes Athena, gérer les tables
#      Glue, appeler les Lambda du projet et publier une alerte ;
#   2. le rôle APPLY peut créer le workflow, sa planification et le sujet
#      d'alerte (SNS) ;
#   3. le rôle PLAN peut faire valider la définition du workflow.
# =============================================================================

locals {
  lambda_functions_arn = "arn:aws:lambda:${var.region}:${local.account_id}:function:${var.project}-*"
  state_machines_arn   = "arn:aws:states:${var.region}:${local.account_id}:stateMachine:${var.project}-*"
  executions_arn       = "arn:aws:states:${var.region}:${local.account_id}:execution:${var.project}-*:*"
  schedules_arn        = "arn:aws:scheduler:${var.region}:${local.account_id}:schedule/default/${var.project}-*"
  sns_topics_arn       = "arn:aws:sns:${var.region}:${local.account_id}:${var.project}-*"
}

# =============================================================================
# 1. LE PLAFOND COMPLET des rôles de workloads
# -----------------------------------------------------------------------------
# "source_policy_documents" reprend le plafond de base (workloads.tf) et on y
# ajoute les droits de l'orchestration. Le plafond reste UNE seule politique.
# =============================================================================
data "aws_iam_policy_document" "workload_boundary_complet" {
  source_policy_documents = [data.aws_iam_policy_document.workload_boundary.json]

  # Lancer des requêtes et lire leurs résultats, dans les workgroups du projet.
  statement {
    sid = "AthenaQueries"
    actions = [
      "athena:StartQueryExecution",
      "athena:GetQueryExecution",
      "athena:GetQueryResults",
      "athena:StopQueryExecution",
    ]
    resources = [local.athena_workgroups_arn]
  }

  # Les requêtes Athena lisent et modifient le catalogue (CTAS, DROP TABLE).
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
    resources = [local.glue_catalog_arn, local.glue_database_arn, local.glue_tables_arn]
  }

  # Athena écrit ses résultats en plusieurs parties dans le lake.
  statement {
    sid = "LakeMultipartUploads"
    actions = [
      "s3:ListBucketMultipartUploads",
      "s3:ListMultipartUploadParts",
    ]
    resources = [local.lake_bucket_arn, "${local.lake_bucket_arn}/*"]
  }

  # Le workflow appelle les Lambda du projet.
  statement {
    sid       = "InvokeProjectLambdas"
    actions   = ["lambda:InvokeFunction"]
    resources = [local.lambda_functions_arn, "${local.lambda_functions_arn}:*"]
  }

  # La planification démarre le workflow.
  statement {
    sid       = "StartProjectWorkflows"
    actions   = ["states:StartExecution"]
    resources = [local.state_machines_arn]
  }

  # Le workflow publie une alerte en cas d'échec.
  statement {
    sid       = "PublishProjectAlerts"
    actions   = ["sns:Publish"]
    resources = [local.sns_topics_arn]
  }
}

# =============================================================================
# 2. LES NOUVEAUX DROITS DU RÔLE APPLY
# =============================================================================
data "aws_iam_policy_document" "deploy_orchestration" {
  # Workflows Step Functions du projet ("dataia-*") et leurs exécutions.
  statement {
    sid       = "ProjectStateMachines"
    actions   = ["states:*"]
    resources = [local.state_machines_arn, local.executions_arn]
  }

  # Valider une définition de workflow n'est pas lié à une ressource précise.
  statement {
    sid       = "ValidateStateMachines"
    actions   = ["states:ValidateStateMachineDefinition"]
    resources = ["*"]
  }

  # Planifications EventBridge Scheduler du projet.
  statement {
    sid       = "ProjectSchedules"
    actions   = ["scheduler:*"]
    resources = [local.schedules_arn]
  }

  # Sujets SNS d'alerte du projet (et leurs abonnements).
  statement {
    sid       = "ProjectAlertTopics"
    actions   = ["sns:*"]
    resources = [local.sns_topics_arn, "${local.sns_topics_arn}:*"]
  }
}

resource "aws_iam_role_policy" "apply_deploy_orchestration" {
  name   = "deploy-orchestration"
  role   = aws_iam_role.github_apply.id
  policy = data.aws_iam_policy_document.deploy_orchestration.json
}

# =============================================================================
# 3. LE RÔLE PLAN : valider la définition du workflow pendant le plan
# =============================================================================
data "aws_iam_policy_document" "plan_validate" {
  statement {
    actions   = ["states:ValidateStateMachineDefinition"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "plan_validate" {
  name   = "validate-state-machines"
  role   = aws_iam_role.github_plan.id
  policy = data.aws_iam_policy_document.plan_validate.json
}
