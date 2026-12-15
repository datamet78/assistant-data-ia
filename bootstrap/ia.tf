# =============================================================================
# BOOTSTRAP — ia.tf
# -----------------------------------------------------------------------------
# Droits nécessaires à l'assistant IA (étape 3d).
#
# Le PLAFOND des rôles de workloads est élargi d'une seule chose : appeler
# les modèles Amazon Nova de Bedrock, via les profils d'inférence européens.
# Le reste dont l'assistant a besoin (Athena, Glue en lecture, lecture du lake,
# journaux) est déjà dans le plafond depuis l'étape 2.
#
# Rien à ajouter au rôle APPLY : il sait déjà créer des Lambda "dataia-*",
# leurs journaux et des rôles "dataia-wl-*" portant le plafond.
#
# Rappel : le plafond n'ACCORDE rien. Il fixe le maximum ; le rôle de
# l'assistant (infra/) devra demander explicitement ces droits, et rien de plus.
# =============================================================================

locals {
  # Profils d'inférence européens des modèles Nova (ex. eu.amazon.nova-2-lite-v1:0).
  # Un profil répartit les appels entre plusieurs Régions de l'UE.
  nova_inference_profiles_arn = "arn:aws:bedrock:${var.region}:${local.account_id}:inference-profile/eu.amazon.nova-*"

  # Avec un profil inter-Régions, IAM vérifie AUSSI le droit d'appeler le
  # modèle de base dans la Région où la requête est réellement traitée.
  # « eu-* » : uniquement les Régions européennes (données dans l'UE) ;
  # « amazon.nova-* » : uniquement la famille Nova (pas d'autre fournisseur).
  nova_foundation_models_arn = "arn:aws:bedrock:eu-*::foundation-model/amazon.nova-*"
}

# Plafond complet = plafond de l'étape 2 (workload_boundary_complet) + Bedrock.
data "aws_iam_policy_document" "workload_boundary_ia" {
  source_policy_documents = [data.aws_iam_policy_document.workload_boundary_complet.json]

  statement {
    sid = "InvokeNovaModelsInEu"
    actions = [
      "bedrock:InvokeModel", # l'API Converse est autorisée par InvokeModel
    ]
    resources = [local.nova_inference_profiles_arn, local.nova_foundation_models_arn]
  }
}
