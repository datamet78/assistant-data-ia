# =============================================================================
# INFRA — lambda_nettoyage.tf
# -----------------------------------------------------------------------------
# La Lambda qui vide un dossier de silver ou de gold avant sa reconstruction
# (code : src/dataia/maintenance/nettoyage.py). Étape 2f.
#
# Elle réutilise le même paquet de code que la Lambda d'ingestion (le zip de
# src/ contient tout le paquet dataia) : un seul zip, deux points d'entrée.
#
# Sécurité, en trois couches :
#   1. le code refuse tout préfixe hors de silver/ et gold/ ;
#   2. son rôle IAM ne peut supprimer QUE sous silver/ et gold/ ;
#   3. le plafond (permissions boundary) limite le tout au data lake.
# =============================================================================

locals {
  nettoyage_function_name = "${var.project}-nettoyage"
}

# --- Le rôle IAM -----------------------------------------------------------------
resource "aws_iam_role" "nettoyage" {
  name                 = "${var.project}-wl-nettoyage"
  assume_role_policy   = data.aws_iam_policy_document.ingestion_trust.json # service Lambda
  permissions_boundary = local.workload_boundary_arn
}

data "aws_iam_policy_document" "nettoyage_permissions" {
  # Lister le contenu de silver/ et gold/ (et rien d'autre).
  statement {
    sid       = "ListSilverGold"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.lake.arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["silver/*", "gold/*"]
    }
  }

  # Supprimer des objets de silver/ et gold/ UNIQUEMENT : bronze est intouchable.
  statement {
    sid       = "DeleteSilverGold"
    actions   = ["s3:DeleteObject"]
    resources = ["${aws_s3_bucket.lake.arn}/silver/*", "${aws_s3_bucket.lake.arn}/gold/*"]
  }

  statement {
    sid       = "WriteOwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.nettoyage.arn}:*"]
  }
}

resource "aws_iam_role_policy" "nettoyage" {
  name   = "nettoyage"
  role   = aws_iam_role.nettoyage.id
  policy = data.aws_iam_policy_document.nettoyage_permissions.json
}

# --- Les journaux ------------------------------------------------------------------
resource "aws_cloudwatch_log_group" "nettoyage" {
  name              = "/aws/lambda/${local.nettoyage_function_name}"
  retention_in_days = 7
}

# --- La fonction ---------------------------------------------------------------------
resource "aws_lambda_function" "nettoyage" {
  function_name = local.nettoyage_function_name
  description   = "Vide un dossier de silver ou gold avant reconstruction"
  role          = aws_iam_role.nettoyage.arn

  # Même zip que l'ingestion, autre point d'entrée.
  filename         = data.archive_file.ingestion.output_path
  source_code_hash = data.archive_file.ingestion.output_base64sha256
  handler          = "dataia.maintenance.nettoyage.handler"
  runtime          = "python3.12"
  architectures    = ["arm64"]

  timeout     = 120 # secondes : quelques centaines d'objets à supprimer
  memory_size = 256

  environment {
    variables = {
      LAKE_BUCKET = aws_s3_bucket.lake.bucket
    }
  }

  depends_on = [
    aws_cloudwatch_log_group.nettoyage,
    aws_iam_role_policy.nettoyage,
  ]
}

output "nettoyage_function_name" {
  description = "Nom de la Lambda de nettoyage."
  value       = aws_lambda_function.nettoyage.function_name
}
