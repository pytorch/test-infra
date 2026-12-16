locals {
  arn_ssm_runner_config_parameters = "arn:aws:ssm:*:${data.aws_caller_identity.current.account_id}:parameter/${var.environment}-i-*"
  lambda_timeout_reuse_finalize    = 60
}

resource "aws_sqs_queue" "reuse_finalize_dead_letter" {
  name = "${var.environment}-reuse-finalize-dead-letter"
  redrive_allow_policy = jsonencode({
    redrivePermission = "allowAll",
  })
  tags = local.tags
}

resource "aws_sqs_queue" "reuse_finalize" {
  name                       = "${var.environment}-reuse-finalize"
  visibility_timeout_seconds = 180
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.reuse_finalize_dead_letter.arn
    maxReceiveCount     = 5
  })
  tags = local.tags
}

resource "aws_kms_grant" "reuse_finalize" {
  count             = var.encryption.encrypt ? 1 : 0
  name              = "${var.environment}-reuse-finalize"
  key_id            = var.encryption.kms_key_id
  grantee_principal = aws_iam_role.reuse_finalize.arn
  operations        = ["Decrypt"]

  constraints {
    encryption_context_equals = {
      Environment = var.environment
    }
  }
}

resource "aws_lambda_function" "reuse_finalize" {
  s3_bucket         = var.lambda_s3_bucket != null ? var.lambda_s3_bucket : null
  s3_key            = var.runners_lambda_s3_key != null ? var.runners_lambda_s3_key : null
  s3_object_version = var.runners_lambda_s3_object_version != null ? var.runners_lambda_s3_object_version : null
  filename          = var.lambda_s3_bucket == null ? local.lambda_zip : null
  source_code_hash  = var.lambda_s3_bucket == null ? filebase64sha256(local.lambda_zip) : null
  function_name     = "${var.environment}-reuse-finalize"
  role              = aws_iam_role.reuse_finalize.arn
  handler           = "index.reuseFinalize"
  runtime           = "nodejs22.x"
  timeout           = local.lambda_timeout_reuse_finalize
  tags              = local.tags
  memory_size       = 512

  environment {
    variables = {
      AUTH_GH_ORG                           = var.auth_gh_org
      AUTH_GH_REPO                          = var.auth_gh_repo
      DATETIME_DEPLOY                       = local.datetime_deploy
      ENABLE_ORGANIZATION_RUNNERS           = var.enable_organization_runners
      ENVIRONMENT                           = var.environment
      GHES_URL                              = var.ghes_url
      GITHUB_APP_CLIENT_ID                  = var.github_app.client_id
      GITHUB_APP_CLIENT_SECRET              = var.github_app_client_secret
      GITHUB_APP_ID                         = var.github_app.id
      GITHUB_APP_KEY_BASE64                 = var.github_app_key_base64
      KMS_KEY_ID                            = var.encryption.kms_key_id
      LAMBDA_TIMEOUT                        = local.lambda_timeout_reuse_finalize
      MINIMUM_RUNNING_TIME_IN_MINUTES       = var.minimum_running_time_in_minutes
      REDIS_ENDPOINT                        = var.redis_endpoint
      REDIS_SECRET_ID                       = var.redis_secret_arn
      RETRY_SCALE_UP_CHRON_RECORD_QUEUE_URL = var.sqs_build_queue_retry.url
      REUSE_FINALIZE_QUEUE_URL              = aws_sqs_queue.reuse_finalize.url
      RUNNER_BOOTSTRAP_PROFILE_ARN          = var.runner_bootstrap_profile_arn
      RUNNER_EXTRA_LABELS                   = var.runner_extra_labels
      RUNNER_JOB_PROFILE_ARN                = var.runner_job_profile_arn
      SCALE_CONFIG_ORG                      = var.scale_config_org
      SCALE_CONFIG_REPO                     = var.scale_config_repo
      SCALE_CONFIG_REPO_PATH                = var.scale_config_repo_path
      SECRETSMANAGER_SECRETS_ID             = var.secretsmanager_secrets_id

      AWS_REGIONS_TO_VPC_IDS = join(
        ",",
        sort(distinct([
          for region_vpc in var.vpc_ids :
          format("%s|%s", region_vpc.region, region_vpc.vpc)
        ]))
      )
    }
  }

  vpc_config {
    security_group_ids = concat(
      var.lambda_security_group_ids,
      [var.runners_security_group_ids[0]]
    )
    subnet_ids = var.lambda_subnet_ids
  }

  depends_on = [
    aws_iam_role_policy.reuse_finalize,
    aws_iam_role_policy.reuse_finalize_redis_secret,
  ]
}

resource "aws_cloudwatch_log_group" "reuse_finalize" {
  name              = "/aws/lambda/${aws_lambda_function.reuse_finalize.function_name}"
  retention_in_days = var.logging_retention_in_days
  tags              = var.tags
}

resource "aws_lambda_event_source_mapping" "reuse_finalize" {
  event_source_arn        = aws_sqs_queue.reuse_finalize.arn
  function_name           = aws_lambda_function.reuse_finalize.arn
  batch_size              = 10
  function_response_types = ["ReportBatchItemFailures"]
}

resource "aws_iam_role" "reuse_finalize" {
  name                 = "${var.environment}-action-reuse-finalize-lambda-role"
  assume_role_policy   = data.aws_iam_policy_document.lambda_assume_role_policy.json
  path                 = local.role_path
  permissions_boundary = var.role_permissions_boundary
  tags                 = local.tags
}

resource "aws_iam_role_policy" "reuse_finalize" {
  name = "${var.environment}-lambda-reuse-finalize-policy"
  role = aws_iam_role.reuse_finalize.name
  policy = templatefile("${path.module}/policies/lambda-reuse-finalize.json", {
    arn_runner_bootstrap_profile     = var.runner_bootstrap_profile_arn
    arn_runner_bootstrap_role        = var.role_runner_bootstrap_arn
    arn_runner_job_profile           = var.runner_job_profile_arn
    arn_ssm_runner_config_parameters = local.arn_ssm_runner_config_parameters
    sqs_retry_arn                    = var.sqs_build_queue_retry.arn
    sqs_reuse_finalize_arn           = aws_sqs_queue.reuse_finalize.arn
  })
}

resource "aws_iam_role_policy" "reuse_finalize_logging" {
  name = "${var.environment}-lambda-logging"
  role = aws_iam_role.reuse_finalize.name
  policy = templatefile("${path.module}/policies/lambda-cloudwatch.json", {
    log_group_arn = aws_cloudwatch_log_group.reuse_finalize.arn
  })
}

resource "aws_iam_role_policy_attachment" "reuse_finalize_vpc_execution_role" {
  count      = length(var.lambda_subnet_ids) > 0 ? 1 : 0
  role       = aws_iam_role.reuse_finalize.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
}

resource "aws_iam_role_policy" "reuse_finalize_secretsmanager_access" {
  count = var.secretsmanager_secrets_id != null ? 1 : 0
  role  = aws_iam_role.reuse_finalize.name
  policy = templatefile("${path.module}/policies/lambda-secretsmanager.json", {
    secretsmanager_arn = data.aws_secretsmanager_secret_version.app_creds.arn
  })
}

resource "aws_iam_role_policy" "reuse_finalize_redis_secret" {
  name = "${var.environment}-lambda-redis-secret"
  role = aws_iam_role.reuse_finalize.name
  policy = templatefile("${path.module}/policies/lambda-redis-secret.json", {
    secret_arn = var.redis_secret_arn
  })
}
