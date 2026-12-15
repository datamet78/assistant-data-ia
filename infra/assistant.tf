# =============================================================================
# INFRA — assistant.tf
# -----------------------------------------------------------------------------
# La Lambda de l'assistant IA (code : src/dataia/assistant/repondre.py).
# Étape 3d. Question en français → SQL (Bedrock) → Athena → réponse rédigée.
#
# Quatre éléments, comme les autres Lambda :
#   1. un paquet de code DÉDIÉ : seulement le code de l'assistant ;
#   2. un rôle IAM en LECTURE SEULE sur gold, plafonné par la boundary ;
#   3. ses journaux, conservés 30 jours (une ligne JSON par question) ;
#   4. la fonction elle-même.
#
# Sécurité de l'assistant, en quatre couches :
#   1. le prompt demande un SELECT sur la table gold autorisée ;
#   2. le code valide le SQL (sql.py) avant toute exécution ;
#   3. CE RÔLE : 3. CE RÔLE : lecture seule, table gold_prix_m2_commune uniquement,
#      un seul workgroup, un seul modèle — même un SQL malveillant qui
#      passerait la validation ne pourrait rien modifier ni lire ailleurs ;
#   4. le workgroup dataia-analytics plafonne chaque requête à 1 Go lu.
# =============================================================================

locals {
  assistant_function_name = "${var.project}-assistant"
  compte                  = data.aws_caller_identity.current.account_id

  # Modèle retenu par l'évaluation du 15/12/2026 (eval/resultats/).
  # Source unique : passé à la Lambda (variable d'environnement) ET utilisé
  # pour limiter son droit d'appel à CE modèle.
  modele_assistant = "eu.amazon.nova-2-lite-v1:0"
  # Identifiant du modèle de base (sans le préfixe « eu. » du profil).
  modele_de_base = trimprefix(local.modele_assistant, "eu.")

  # Fichiers embarqués : le paquet dataia (vide) et le sous-paquet assistant.
  dossier_src = "${path.module}/../src"
  fichiers_assistant = setunion(
    fileset(local.dossier_src, "dataia/__init__.py"),
    fileset(local.dossier_src, "dataia/assistant/*.py"),
    fileset(local.dossier_src, "dataia/assistant/*.md"),
    fileset(local.dossier_src, "dataia/assistant/*.csv"),
  )
}

# --- 1. Le paquet de code ---------------------------------------------------------
# Un bloc « source » par fichier, généré à partir de la liste ci-dessus : le
# zip ne contient QUE l'assistant. Ajouter un module ailleurs dans src/ ne
# redéploie plus cette Lambda (et inversement).
data "archive_file" "assistant" {
  type        = "zip"
  output_path = "${path.module}/build/assistant.zip"

  dynamic "source" {
    for_each = local.fichiers_assistant
    content {
      content  = file("${local.dossier_src}/${source.value}")
      filename = source.value
    }
  }
}

# --- 2. Le rôle IAM (lecture seule) ------------------------------------------------
resource "aws_iam_role" "assistant" {
  name                 = "${var.project}-wl-assistant"
  assume_role_policy   = data.aws_iam_policy_document.ingestion_trust.json # service Lambda
  permissions_boundary = local.workload_boundary_arn
}

data "aws_iam_policy_document" "assistant_permissions" {
  # Appeler UN modèle : le profil européen, et le modèle de base dans les
  # Régions de l'UE où le profil peut router la requête.
  statement {
    sid     = "InvokeChosenModel"
    actions = ["bedrock:InvokeModel"]
    resources = [
      "arn:aws:bedrock:${var.region}:${local.compte}:inference-profile/${local.modele_assistant}",
      "arn:aws:bedrock:eu-*::foundation-model/${local.modele_de_base}",
    ]
  }

  # Lancer des requêtes dans le SEUL workgroup d'analyse (pas dataia-etl,
  # celui des transformations qui peut écrire des tables).
  statement {
    sid = "AthenaAnalyticsOnly"
    actions = [
      "athena:StartQueryExecution",
      "athena:GetQueryExecution",
      "athena:GetQueryResults",
      "athena:StopQueryExecution",
    ]
    resources = [aws_athena_workgroup.analytics.arn]
  }

  # Lire le catalogue : la base, et uniquement les tables gold_*.
  # Aucune action de création, modification ou suppression.
  statement {
    sid     = "GlueReadGoldOnly"
    actions = ["glue:GetDatabase", "glue:GetTable", "glue:GetTables", "glue:GetPartitions"]
    resources = [
      "arn:aws:glue:${var.region}:${local.compte}:catalog",
      "arn:aws:glue:${var.region}:${local.compte}:database/${aws_glue_catalog_database.dataia.name}",
      "arn:aws:glue:${var.region}:${local.compte}:table/${aws_glue_catalog_database.dataia.name}/gold_prix_m2_commune",
    ]
  }

  # Lire les fichiers de gold (ni bronze, ni silver).
  statement {
    sid       = "ReadGoldFiles"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.lake.arn}/gold/prix_m2_commune/*"] 
    }

  # Lister gold/ (lecture de la table) et athena-results/ (résultats).
  statement {
    sid       = "ListGoldAndResults"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.lake.arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["gold/prix_m2_commune/*", "athena-results/*"]
    }
  }

  statement {
    sid       = "BucketLocation"
    actions   = ["s3:GetBucketLocation"]
    resources = [aws_s3_bucket.lake.arn]
  }

  # Athena écrit les résultats avec les droits de l'appelant, dans le
  # préfixe imposé par le workgroup, puis les relit pour GetQueryResults.
  statement {
    sid = "AthenaResults"
    actions = [
      "s3:PutObject",
      "s3:GetObject",
      "s3:AbortMultipartUpload",
      "s3:ListMultipartUploadParts",
    ]
    resources = ["${aws_s3_bucket.lake.arn}/athena-results/*"]
  }

  statement {
    sid       = "WriteOwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.assistant.arn}:*"]
  }
}

resource "aws_iam_role_policy" "assistant" {
  name   = "assistant"
  role   = aws_iam_role.assistant.id
  policy = data.aws_iam_policy_document.assistant_permissions.json
}

# --- 3. Les journaux ----------------------------------------------------------------
# 30 jours : assez pour analyser les questions posées et les erreurs, sans
# garder indéfiniment des questions d'utilisateurs (minimisation, RGPD).
resource "aws_cloudwatch_log_group" "assistant" {
  name              = "/aws/lambda/${local.assistant_function_name}"
  retention_in_days = 30
}

# --- 4. La fonction ---------------------------------------------------------------------
resource "aws_lambda_function" "assistant" {
  function_name = local.assistant_function_name
  description   = "Assistant IA : question en francais -> SQL -> Athena -> reponse"
  role          = aws_iam_role.assistant.arn

  filename         = data.archive_file.assistant.output_path
  source_code_hash = data.archive_file.assistant.output_base64sha256
  handler          = "dataia.assistant.repondre.lambda_handler"
  runtime          = "python3.12"
  architectures    = ["arm64"]

  # Deux appels au modèle + une requête Athena, parfois un réessai :
  # quelques secondes en général, 60 s de marge.
  timeout     = 60
  memory_size = 512

  environment {
    variables = {
      BEDROCK_MODEL = local.modele_assistant
    }
  }

  depends_on = [
    aws_cloudwatch_log_group.assistant,
    aws_iam_role_policy.assistant,
  ]
}

output "assistant_function_name" {
  description = "Nom de la Lambda de l'assistant (pour la tester avec aws lambda invoke)."
  value       = aws_lambda_function.assistant.function_name
}
