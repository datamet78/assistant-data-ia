# =============================================================================
# BOOTSTRAP — workloads.tf
# -----------------------------------------------------------------------------
# Droits supplémentaires du rôle "apply" pour déployer les « charges de
# travail » du projet (workloads) : fonctions Lambda, leurs rôles IAM et
# leurs journaux (logs). Ajouté à l'étape 2c.
#
# Fichier séparé de main.tf : Terraform lit tous les .tf du dossier comme un
# seul ensemble, on peut donc ranger le code par thème.
#
# LE RISQUE À MAÎTRISER : l'élévation de privilèges.
#   Pour déployer une Lambda, le pipeline doit créer un rôle IAM pour elle.
#   Un pipeline libre de créer des rôles pourrait créer un rôle ADMINISTRATEUR,
#   le confier à une Lambda, puis faire exécuter n'importe quoi par celle-ci.
#
# LA PARADE : une « permissions boundary » (limite de permissions).
#   C'est une politique « plafond ». Les droits effectifs d'un rôle sont
#   l'INTERSECTION de ses politiques et de son plafond : quoi qu'on écrive
#   dans ses politiques, il ne peut jamais dépasser le plafond.
#   Le rôle apply n'a le droit de créer ou modifier un rôle QUE si ce rôle
#   porte ce plafond.
# =============================================================================

locals {
  # Préfixe obligatoire des rôles de workloads ("wl" = workload).
  # Volontairement différent de "dataia-github-*" : le pipeline ne peut ainsi
  # jamais toucher à ses propres rôles (plan et apply).
  workload_role_prefix = "${var.project}-wl-"
  workload_role_arns   = "arn:aws:iam::${local.account_id}:role/${local.workload_role_prefix}*"

  # Les journaux des Lambda vivent dans des « log groups » nommés ainsi.
  lambda_log_groups = "arn:aws:logs:${var.region}:${local.account_id}:log-group:/aws/lambda/${var.project}-*"

  lake_bucket_arn = "arn:aws:s3:::${local.prefix}-lake"
}

# =============================================================================
# 1. LE PLAFOND (permissions boundary) des rôles de workloads
# -----------------------------------------------------------------------------
# Tout ce qu'une Lambda du projet pourra JAMAIS faire, au maximum.
# Il s'élargira avec le projet (Athena, Glue, Bedrock...), toujours ici.
# =============================================================================
data "aws_iam_policy_document" "workload_boundary" {
  # Lire et écrire dans le data lake (et seulement lui).
  statement {
    sid = "LakeData"
    actions = [
      "s3:ListBucket",
      "s3:GetBucketLocation",
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject",
      "s3:AbortMultipartUpload",
    ]
    resources = [local.lake_bucket_arn, "${local.lake_bucket_arn}/*"]
  }

  # Écrire ses propres journaux.
  statement {
    sid = "OwnLogs"
    actions = [
      "logs:CreateLogStream",
      "logs:PutLogEvents",
    ]
    resources = [local.lambda_log_groups, "${local.lambda_log_groups}:*"]
  }
}

resource "aws_iam_policy" "workload_boundary" {
  name        = "${var.project}-workload-boundary"
  description = "Plafond des droits des roles de workloads du projet ${var.project}"
  policy      = data.aws_iam_policy_document.workload_boundary_complet.json
}

# =============================================================================
# 2. LES NOUVEAUX DROITS DU RÔLE APPLY
# =============================================================================
data "aws_iam_policy_document" "deploy_workloads" {
  # --- Fonctions Lambda du projet (nom commençant par "dataia-") -------------
  statement {
    sid       = "LambdaFunctions"
    actions   = ["lambda:*"]
    resources = ["arn:aws:lambda:${var.region}:${local.account_id}:function:${var.project}-*"]
  }

  # --- Journaux des Lambda du projet ------------------------------------------
  statement {
    sid = "LambdaLogGroups"
    actions = [
      "logs:CreateLogGroup",
      "logs:DeleteLogGroup",
      "logs:PutRetentionPolicy",
      "logs:DeleteRetentionPolicy",
      "logs:TagResource",
      "logs:UntagResource",
      "logs:ListTagsForResource",
      "logs:TagLogGroup",
      "logs:ListTagsLogGroup",
    ]
    resources = [local.lambda_log_groups, "${local.lambda_log_groups}:*"]
  }

  # Lister les log groups ne peut pas être restreint à une ressource dans IAM.
  statement {
    sid       = "DescribeLogGroups"
    actions   = ["logs:DescribeLogGroups"]
    resources = ["*"]
  }

  # --- Rôles des workloads : créer / modifier SEULEMENT avec le plafond -------
  # La condition iam:PermissionsBoundary exige que le rôle concerné porte
  # exactement notre plafond. Sans lui, AWS refuse.
  statement {
    sid = "WorkloadRolesWithBoundaryOnly"
    actions = [
      "iam:CreateRole",
      "iam:PutRolePolicy",
      "iam:DeleteRolePolicy",
      "iam:AttachRolePolicy",
      "iam:DetachRolePolicy",
      "iam:PutRolePermissionsBoundary",
    ]
    resources = [local.workload_role_arns]
    condition {
      test     = "StringEquals"
      variable = "iam:PermissionsBoundary"
      values   = [aws_iam_policy.workload_boundary.arn]
    }
  }

  # Actions sans risque d'élévation : lire, étiqueter, supprimer ces rôles.
  # (iam:DeleteRolePermissionsBoundary n'est volontairement PAS accordé :
  # personne ne peut retirer le plafond.)
  statement {
    sid = "WorkloadRolesManage"
    actions = [
      "iam:GetRole",
      "iam:GetRolePolicy",
      "iam:ListRolePolicies",
      "iam:ListAttachedRolePolicies",
      "iam:ListInstanceProfilesForRole",
      "iam:ListRoleTags",
      "iam:TagRole",
      "iam:UntagRole",
      "iam:UpdateRole",
      "iam:UpdateRoleDescription",
      "iam:UpdateAssumeRolePolicy",
      "iam:DeleteRole",
    ]
    resources = [local.workload_role_arns]
  }

  # « Confier » un rôle de workload à un service AWS (ex. à une Lambda).
  # iam:PassRole limité aux services utilisés par le projet.
  statement {
    sid       = "PassWorkloadRoles"
    actions   = ["iam:PassRole"]
    resources = [local.workload_role_arns]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values = [
        "lambda.amazonaws.com",
        "states.amazonaws.com",    # Step Functions (étape 2, orchestration)
        "scheduler.amazonaws.com", # EventBridge Scheduler (déclenchement)
      ]
    }
  }
}

resource "aws_iam_role_policy" "apply_deploy_workloads" {
  name   = "deploy-workloads"
  role   = aws_iam_role.github_apply.id
  policy = data.aws_iam_policy_document.deploy_workloads.json
}

# =============================================================================
# 3. SORTIES utiles à infra/
# =============================================================================
output "workload_boundary_arn" {
  description = "ARN du plafond à poser sur chaque rôle de workload (infra/)."
  value       = aws_iam_policy.workload_boundary.arn
}

output "workload_role_prefix" {
  description = "Préfixe obligatoire des rôles de workloads."
  value       = local.workload_role_prefix
}
