# =============================================================================
# INFRA — catalog.tf
# -----------------------------------------------------------------------------
# Rendre le data lake interrogeable en SQL (étape 2d) :
#   1. une base Glue "dataia" : le catalogue qui décrit les tables ;
#   2. la table externe "bronze_dvf" : décrit les CSV de bronze, lus SUR PLACE
#      par Athena (aucune donnée n'est copiée) ;
#   3. un workgroup Athena : l'espace de requêtes, avec une limite de coût ;
#   4. une requête d'exemple, enregistrée dans la console Athena.
# =============================================================================

locals {
  lake_uri = "s3://${aws_s3_bucket.lake.bucket}"

  # Colonnes du CSV DVF, DANS L'ORDRE EXACT DU FICHIER.
  # Vérifié le 14/12/2026 sur l'en-tête réel (dvf_2024.csv.gz) : l'ordre
  # diffère de la documentation de data.gouv.fr (adresse_nom_voie avant
  # adresse_code_voie, code_departement juste après nom_commune, lot1_...).
  # Pour un CSV, une colonne décalée = des données silencieusement fausses.
  dvf_columns = [
    "id_mutation", "date_mutation", "numero_disposition", "nature_mutation",
    "valeur_fonciere", "adresse_numero", "adresse_suffixe", "adresse_nom_voie",
    "adresse_code_voie", "code_postal", "code_commune", "nom_commune",
    "code_departement", "ancien_code_commune", "ancien_nom_commune",
    "id_parcelle", "ancien_id_parcelle", "numero_volume",
    "lot1_numero", "lot1_surface_carrez", "lot2_numero", "lot2_surface_carrez",
    "lot3_numero", "lot3_surface_carrez", "lot4_numero", "lot4_surface_carrez",
    "lot5_numero", "lot5_surface_carrez", "nombre_lots",
    "code_type_local", "type_local", "surface_reelle_bati",
    "nombre_pieces_principales", "code_nature_culture", "nature_culture",
    "code_nature_culture_speciale", "nature_culture_speciale",
    "surface_terrain", "longitude", "latitude",
  ]

  bronze_dvf_location = "${local.lake_uri}/bronze/source=data-gouv/dataset=dvf/"
}

# --- 1. La base Glue ------------------------------------------------------------
resource "aws_glue_catalog_database" "dataia" {
  name        = var.project # → "dataia" (dans les requêtes : dataia.bronze_dvf)
  description = "Catalogue du data lake du projet ${var.project}"
}

# --- 2. La table externe sur bronze ------------------------------------------------
resource "aws_glue_catalog_table" "bronze_dvf" {
  name          = "bronze_dvf"
  database_name = aws_glue_catalog_database.dataia.name
  description   = "DVF geolocalisees brutes (CSV gz nationaux), toutes colonnes en texte"

  # EXTERNAL : la table décrit des fichiers qui vivent ailleurs (dans S3).
  # Supprimer la table ne supprime PAS les fichiers.
  table_type = "EXTERNAL_TABLE"

  parameters = {
    "classification"         = "csv"
    "skip.header.line.count" = "1" # la 1re ligne de chaque fichier est l'en-tête

    # « Projection de partitions » : Athena CALCULE les partitions possibles
    # (une par jour depuis le 1er janvier 2026) au lieu de les lire dans le
    # catalogue. Pas de crawler ni de commande MSCK REPAIR à lancer après
    # chaque ingestion : un nouveau dossier ingestion_date=... est visible
    # immédiatement.
    "projection.enabled"                      = "true"
    "projection.ingestion_date.type"          = "date"
    "projection.ingestion_date.format"        = "yyyy-MM-dd"
    "projection.ingestion_date.range"         = "2026-01-01,NOW"
    "projection.ingestion_date.interval"      = "1"
    "projection.ingestion_date.interval.unit" = "DAYS"

    # Où trouver chaque partition. "$${...}" : le double $ empêche Terraform
    # d'interpréter ${ingestion_date} ; c'est Athena qui le remplacera.
    "storage.location.template" = "${local.bronze_dvf_location}ingestion_date=$${ingestion_date}/"
  }

  # La partition : un dossier par date d'ingestion.
  partition_keys {
    name = "ingestion_date"
    type = "string"
  }

  storage_descriptor {
    location      = local.bronze_dvf_location
    input_format  = "org.apache.hadoop.mapred.TextInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat"

    # Le « lecteur » de fichiers : OpenCSVSerde gère les guillemets et les
    # virgules dans les valeurs. Il lit tout en texte, ce qui convient à
    # bronze (le typage se fera en silver). Les fichiers .gz sont
    # décompressés automatiquement par Athena.
    ser_de_info {
      serialization_library = "org.apache.hadoop.hive.serde2.OpenCSVSerde"
      parameters = {
        "separatorChar" = ","
        "quoteChar"     = "\""
      }
    }

    # Un bloc "columns" par colonne, généré à partir de la liste ci-dessus.
    # "dynamic" répète le bloc pour chaque élément de for_each.
    dynamic "columns" {
      for_each = local.dvf_columns
      content {
        name = columns.value
        type = "string"
      }
    }
  }
}

# --- 3. Le workgroup Athena ----------------------------------------------------------
resource "aws_athena_workgroup" "analytics" {
  name        = "${var.project}-analytics"
  description = "Requetes du projet ${var.project} (limite de cout par requete)"

  # Permet à Terraform de supprimer le workgroup même s'il contient des
  # requêtes enregistrées (sinon "terraform destroy" échouerait).
  force_destroy = true

  configuration {
    # Les réglages ci-dessous s'imposent à toutes les requêtes du workgroup :
    # un utilisateur ne peut pas les contourner depuis la console.
    enforce_workgroup_configuration = true

    # GARDE-FOU DE COÛT : une requête qui voudrait lire plus de 1 Go est
    # annulée. Athena facture ~5 $ par To lu : 1 Go ≈ 0,5 centime.
    # (Lire tout bronze, les 5 fichiers compressés, ≈ 0,5 Go.)
    bytes_scanned_cutoff_per_query = 1073741824 # 1 Go, en octets

    # Métriques dans CloudWatch (volume lu, durée) : utile pour le FinOps.
    publish_cloudwatch_metrics_enabled = true

    engine_version {
      selected_engine_version = "Athena engine version 3"
    }

    # Où Athena écrit les résultats des requêtes (purgés après 7 jours,
    # voir la règle de cycle de vie dans main.tf). Chiffrés comme le reste.
    result_configuration {
      output_location = "${local.lake_uri}/athena-results/"
      encryption_configuration {
        encryption_option = "SSE_S3"
      }
    }
  }
}

# --- 4. Une requête d'exemple, prête dans la console Athena ---------------------------
resource "aws_athena_named_query" "bronze_dvf_apercu" {
  name        = "bronze_dvf - ventes par departement et annee"
  description = "Premier test : compter les lignes DVF du perimetre par annee"
  workgroup   = aws_athena_workgroup.analytics.name
  database    = aws_glue_catalog_database.dataia.name

  query = <<-SQL
    -- Lignes DVF par département et par année, pour le périmètre du projet.
    -- Attention : une vente peut occuper plusieurs lignes (une par bien).
    SELECT
      code_departement,
      substr(date_mutation, 1, 4) AS annee,
      count(*)                    AS nb_lignes,
      count(DISTINCT id_mutation) AS nb_ventes
    FROM dataia.bronze_dvf
    WHERE ingestion_date = '2026-12-14'
      AND code_departement IN ('75', '78', '92')
    GROUP BY 1, 2
    ORDER BY 1, 2;
  SQL
}

output "athena_workgroup" {
  description = "Workgroup Athena à sélectionner dans la console."
  value       = aws_athena_workgroup.analytics.name
}

# --- 3 bis. Le workgroup des traitements (bronze → silver → gold) ----------------------
# Les requêtes CREATE TABLE AS SELECT doivent écrire leurs fichiers dans les
# zones du lake (silver/, gold/), ce que le workgroup "analytics" interdit
# (emplacement des résultats imposé). Ce workgroup-ci laisse chaque requête
# choisir son emplacement. Le garde-fou de 1 Go s'applique quand même : la
# limite de données lues ne dépend pas de "enforce_workgroup_configuration".
resource "aws_athena_workgroup" "etl" {
  name          = "${var.project}-etl"
  description   = "Transformations du data lake (CTAS vers silver et gold)"
  force_destroy = true

  configuration {
    enforce_workgroup_configuration    = false
    bytes_scanned_cutoff_per_query     = 1073741824 # 1 Go, en octets
    publish_cloudwatch_metrics_enabled = true

    engine_version {
      selected_engine_version = "Athena engine version 3"
    }

    # Emplacement par défaut des résultats d'affichage (pas des tables).
    result_configuration {
      output_location = "${local.lake_uri}/athena-results/etl/"
      encryption_configuration {
        encryption_option = "SSE_S3"
      }
    }
  }
}