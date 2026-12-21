data "aws_caller_identity" "current" {}

locals {
  arn_ssm_runner_config_parameters     = "arn:aws:ssm:*:${data.aws_caller_identity.current.account_id}:parameter/${var.environment}-i-*"
  arn_ssm_cloudwatch_config_parameters = "arn:aws:ssm:*:${data.aws_caller_identity.current.account_id}:parameter/${local.cloudwatch_agent_config_parameter_prefix}_*"
}

resource "aws_iam_role" "runner" {
  name                 = "${var.environment}-github-action-runners-runner-role"
  assume_role_policy   = templatefile("${path.module}/policies/instance-role-trust-policy.json", {})
  path                 = local.role_path
  permissions_boundary = var.role_permissions_boundary
  tags                 = local.tags
}

resource "aws_iam_instance_profile" "runner" {
  name = "${var.environment}-github-action-runners-profile"
  role = aws_iam_role.runner.name
  path = local.instance_profile_path
}

resource "aws_iam_role" "runner_bootstrap" {
  name                 = "${var.environment}-github-action-runners-bootstrap-role"
  assume_role_policy   = templatefile("${path.module}/policies/instance-role-trust-policy.json", {})
  path                 = local.role_path
  permissions_boundary = var.role_permissions_boundary
  tags                 = local.tags
}

resource "aws_iam_instance_profile" "runner_bootstrap" {
  name = "${var.environment}-github-action-runners-bootstrap-profile"
  role = aws_iam_role.runner_bootstrap.name
  path = local.instance_profile_path
}

resource "aws_iam_role_policy" "bootstrap_ssm_parameters" {
  name = "runner-bootstrap-ssm-parameters"
  role = aws_iam_role.runner_bootstrap.name
  policy = templatefile("${path.module}/policies/instance-ssm-parameters-policy.json",
    {
      arn_ssm_runner_config_parameters     = local.arn_ssm_runner_config_parameters
      arn_ssm_cloudwatch_config_parameters = local.arn_ssm_cloudwatch_config_parameters
    }
  )
}

resource "aws_iam_role_policy" "bootstrap_dist_bucket" {
  name = "distribution-bucket"
  role = aws_iam_role.runner_bootstrap.name
  policy = templatefile("${path.module}/policies/instance-s3-policy.json",
    {
      s3_arn = var.s3_bucket_runner_binaries.arn
    }
  )
}

resource "aws_iam_role_policy" "bootstrap_create_tags" {
  name   = "runner-create-tags"
  role   = aws_iam_role.runner_bootstrap.name
  policy = file("${path.module}/policies/instance-ec2-create-tags-policy.json")
}

resource "aws_iam_role_policy" "bootstrap_self_handoff" {
  name = "runner-bootstrap-self-handoff"
  role = aws_iam_role.runner_bootstrap.name
  policy = templatefile("${path.module}/policies/instance-bootstrap-self-handoff-policy.json",
    {
      arn_runner_bootstrap_profile = aws_iam_instance_profile.runner_bootstrap.arn
      arn_runner_job_profile       = aws_iam_instance_profile.runner.arn
      arn_runner_job_role          = aws_iam_role.runner.arn
    }
  )
}

resource "aws_iam_role_policy_attachment" "runner_session_manager_aws_managed" {
  count      = var.enable_ssm_on_runners ? 1 : 0
  role       = aws_iam_role.runner.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "ssm_parameters" {
  name = "runner-ssm-parameters"
  role = aws_iam_role.runner.name
  policy = templatefile("${path.module}/policies/instance-job-ssm-parameters-policy.json",
    {
      arn_ssm_runner_config_parameters     = local.arn_ssm_runner_config_parameters
      arn_ssm_cloudwatch_config_parameters = local.arn_ssm_cloudwatch_config_parameters
    }
  )
}

resource "aws_iam_role_policy" "dist_bucket" {
  name = "distribution-bucket"
  role = aws_iam_role.runner.name
  policy = templatefile("${path.module}/policies/instance-s3-policy.json",
    {
      s3_arn = var.s3_bucket_runner_binaries.arn
    }
  )
}

resource "aws_iam_role_policy_attachment" "managed_policies" {
  count      = length(var.runner_iam_role_managed_policy_arns)
  role       = aws_iam_role.runner.name
  policy_arn = element(var.runner_iam_role_managed_policy_arns, count.index)
}

// see also logging.tf for logging and metrics policies

resource "aws_iam_role_policy" "create_tags" {
  name   = "runner-create-tags"
  role   = aws_iam_role.runner.name
  policy = file("${path.module}/policies/instance-ec2-create-tags-policy.json")
}

# This policy is conditionally created only when wiz_secret_arn is provided.
# This ensures we don't create empty policies when no secret access is needed,
# making the security configuration more explicit and reducing IAM clutter.
resource "aws_iam_role_policy" "secrets_access" {
  count  = var.wiz_secret_arn != null ? 1 : 0
  name   = "runner-secrets-access"
  role   = aws_iam_role.runner.name

  lifecycle {
    precondition {
      condition     = var.wiz_secret_arn == null || var.wiz_secret_kms_key_arn != null
      error_message = "wiz_secret_kms_key_arn must be provided when wiz_secret_arn is specified. The secret requires explicit KMS key permissions for decryption."
    }
  }

  policy = templatefile("${path.module}/policies/instance-secrets-policy.json",
    {
      # Automatically append wildcards to secret ARN if it doesn't already have it
      # AWS Secrets Manager ARNs have a 6-character alphanumeric suffix starting with '-'
      # (e.g., "MySecret" becomes "MySecret-a1b2c3")
      # We use "-??????" to match the format exactly, which is more secure than "*"
      # This handles cases where users provide bare secret names or already-complete ARNs
      secrets_arn = endswith(var.wiz_secret_arn, "*") || can(regex("-[a-zA-Z0-9]{6}$", var.wiz_secret_arn)) ? var.wiz_secret_arn : "${var.wiz_secret_arn}-??????"
      # KMS key ARN for decrypting the secret - must be provided when secret is specified
      kms_key_arn = var.wiz_secret_kms_key_arn
      aws_region = var.aws_region
    }
  )
}
