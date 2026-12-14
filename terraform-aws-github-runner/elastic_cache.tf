resource "aws_security_group" "allow_es_from_local" {
  name        = "${var.environment}-allow_es_from_local"
  description = "Allow connection on port 6379 (redis)"
  vpc_id      = var.vpc_ids[0].vpc

  ingress {
    description = "Allow connection on port 6379 (redis)"
    from_port   = 6379
    to_port     = 6379
    protocol    = "tcp"
    cidr_blocks = [var.vpc_cidrs[0].cidr]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = var.tags
}

resource "random_password" "scale_lambda_redis_password" {
  length  = 32
  special = false
}

resource "aws_elasticache_user" "scale_lambda" {
  user_id       = "${var.environment}-scalelambda"
  user_name     = "${var.environment}-scalelambda"
  access_string = "on ~* +@all"
  engine        = "REDIS"
  passwords     = [random_password.scale_lambda_redis_password.result]
  tags          = var.tags
}

resource "random_password" "es_default_user_password" {
  length  = 32
  special = false
}

resource "aws_elasticache_user" "default_disabled" {
  user_id       = "${var.environment}-redis-default-off"
  user_name     = "default"
  access_string = "off -@all"
  engine        = "REDIS"
  passwords     = [random_password.es_default_user_password.result]
  tags          = var.tags
}

resource "aws_elasticache_user_group" "scale_runners" {
  user_group_id = "${var.environment}-scale-runners"
  engine        = "REDIS"
  user_ids = [
    aws_elasticache_user.default_disabled.user_id,
    aws_elasticache_user.scale_lambda.user_id,
  ]
  tags = var.tags
}

resource "aws_elasticache_subnet_group" "es" {
  name       = "${var.environment}-cache-subnet"
  subnet_ids = var.lambda_subnet_ids
  tags       = var.tags
}

resource "aws_elasticache_replication_group" "es" {
  automatic_failover_enabled = false
  description                = "scale runners and lambdas"
  engine                     = "redis"
  engine_version             = "7.1"
  node_type                  = "cache.m4.large"
  num_node_groups            = 1
  port                       = 6379
  replicas_per_node_group    = 1
  replication_group_id       = "${var.environment}-scale-runners-tls"
  security_group_ids         = [aws_security_group.allow_es_from_local.id]
  subnet_group_name          = aws_elasticache_subnet_group.es.name
  transit_encryption_enabled = true
  transit_encryption_mode    = "required"
  user_group_ids             = [aws_elasticache_user_group.scale_runners.user_group_id]
  tags                       = var.tags

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_elasticache_cluster" "es" {
  apply_immediately    = true
  cluster_id           = "${var.environment}-scale-runners"
  replication_group_id = aws_elasticache_replication_group.es.id
  tags                 = var.tags
}

resource "aws_secretsmanager_secret" "redis_scale_lambda" {
  name                    = "${var.environment}-scale-runners-redis"
  recovery_window_in_days = 0
  tags                    = var.tags
}

resource "aws_secretsmanager_secret_version" "redis_scale_lambda" {
  secret_id = aws_secretsmanager_secret.redis_scale_lambda.id
  secret_string = jsonencode({
    username = aws_elasticache_user.scale_lambda.user_name
    password = random_password.scale_lambda_redis_password.result
  })
}
