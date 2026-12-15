# =============================================================================
# INFRA — lambda_ingestion.tf
# -----------------------------------------------------------------------------
# La Lambda qui télécharge les DVF depuis data.gouv.fr vers la zone bronze
# (code : src/dataia/ingestion/dvf.py). Étape 2c.
#
# Quatre éléments :
#   1. le paquet de code (un zip du dossier src/)
#   2. le rôle IAM de la Lambda, plafonné par la permissions boundary
#   3. son groupe de journaux (logs), conservés 7 jours
#   4. la fonction Lambda elle-même
#
# Pas encore de déclenchement automatique : on la lance à la main pour la
# tester. Le déclenchement mensuel arrivera avec l'orchestration (Step
# Functions + EventBridge Scheduler).
# =============================================================================

locals {
  ingestion_function_name = "${var.project}-ingestion-dvf"

  # Le plafond créé par le bootstrap (bootstrap/workloads.tf). Son nom est
  # fixe, on peut donc reconstruire son ARN sans le recopier à la main.
  workload_boundary_arn = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:policy/${var.project}-workload-boundary"
}

# --- 1. Le paquet de code -------------------------------------------------------
# Seulement les modules utiles à l'ingestion et au nettoyage (pas l'assistant) :
# un changement dans src/dataia/assistant/ ne redéploie plus ces Lambda.
data "archive_file" "ingestion" {
  type        = "zip"
  output_path = "${path.module}/build/ingestion.zip"

  dynamic "source" {
    for_each = setunion(
      fileset("${path.module}/../src", "dataia/*.py"),
      fileset("${path.module}/../src", "dataia/ingestion/*.py"),
      fileset("${path.module}/../src", "dataia/maintenance/*.py"),
    )
    content {
      content  = file("${path.module}/../src/${source.value}")
      filename = source.value
    }
  }
}

# --- 2. Le rôle IAM de la Lambda ---------------------------------------------------

# Politique de confiance : QUI peut endosser ce rôle ? Le service Lambda.
data "aws_iam_policy_document" "ingestion_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "ingestion" {
  # Le préfixe "dataia-wl-" est OBLIGATOIRE : c'est le seul que le rôle apply
  # a le droit de créer (bootstrap/workloads.tf).
  name               = "${var.project}-wl-ingestion-dvf"
  assume_role_policy = data.aws_iam_policy_document.ingestion_trust.json

  # Le plafond : sans lui, AWS refuserait la création du rôle.
  permissions_boundary = local.workload_boundary_arn
}

# Permissions : le strict nécessaire pour l'ingestion, sous le plafond.
data "aws_iam_policy_document" "ingestion_permissions" {
  # Écrire les fichiers DVF en bronze, et uniquement à cet endroit.
  statement {
    sid       = "WriteBronzeDvf"
    actions   = ["s3:PutObject", "s3:AbortMultipartUpload"]
    resources = ["${aws_s3_bucket.lake.arn}/bronze/source=data-gouv/dataset=dvf/*"]
  }

  # Lire et écrire le fichier d'état de l'ingestion.
  statement {
    sid       = "ReadWriteIngestionState"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${aws_s3_bucket.lake.arn}/_state/ingestion/*"]
  }

  # Vérifier si le fichier d'état existe (liste limitée à ce préfixe).
  statement {
    sid       = "ListIngestionState"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.lake.arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["_state/ingestion/*"]
    }
  }

  # Écrire ses journaux.
  statement {
    sid       = "WriteOwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.ingestion.arn}:*"]
  }
}

resource "aws_iam_role_policy" "ingestion" {
  name   = "ingestion-dvf"
  role   = aws_iam_role.ingestion.id
  policy = data.aws_iam_policy_document.ingestion_permissions.json
}

# --- 3. Les journaux ------------------------------------------------------------------
# Créé explicitement (plutôt que laissé à Lambda) pour fixer une durée de
# conservation : sans elle, les logs sont gardés indéfiniment et facturés.
resource "aws_cloudwatch_log_group" "ingestion" {
  name              = "/aws/lambda/${local.ingestion_function_name}"
  retention_in_days = 7
}

# --- 4. La fonction Lambda -------------------------------------------------------------
resource "aws_lambda_function" "ingestion" {
  function_name = local.ingestion_function_name
  description   = "Telecharge les DVF geolocalisees de data.gouv.fr vers bronze"
  role          = aws_iam_role.ingestion.arn

  # Le code : le zip fabriqué plus haut. Son empreinte (hash) permet à
  # Terraform de redéployer la Lambda UNIQUEMENT si le code a changé.
  filename         = data.archive_file.ingestion.output_path
  source_code_hash = data.archive_file.ingestion.output_base64sha256

  # Fichier dataia/ingestion/dvf.py, fonction handler.
  handler = "dataia.ingestion.dvf.handler"
  runtime = "python3.12"

  # Processeurs ARM (Graviton) : environ 20 % moins chers, même résultat.
  architectures = ["arm64"]

  # Téléchargements de ~100 Mo : on laisse de la marge.
  timeout     = 900 # secondes (le maximum de Lambda : 15 minutes)
  memory_size = 512 # Mo (plus de mémoire = aussi plus de réseau et de CPU)

  environment {
    variables = {
      LAKE_BUCKET = aws_s3_bucket.lake.bucket
      DVF_YEARS   = "2021,2022,2023,2024,2025"
    }
  }

  # Le groupe de logs et les permissions doivent exister avant la fonction.
  depends_on = [
    aws_cloudwatch_log_group.ingestion,
    aws_iam_role_policy.ingestion,
  ]
}

output "ingestion_function_name" {
  description = "Nom de la Lambda d'ingestion (pour la lancer à la main)."
  value       = aws_lambda_function.ingestion.function_name
}
