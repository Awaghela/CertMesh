resource "random_password" "generated" {
  for_each = toset(["database", "redis", "api_key", "master_key"])
  length   = 40
  special  = false # these end up inside connection URLs
}

resource "aws_db_subnet_group" "main" {
  count      = local.managed ? 1 : 0
  name       = var.name
  subnet_ids = aws_subnet.private[*].id
}

resource "aws_db_instance" "main" {
  count                     = local.managed ? 1 : 0
  identifier                = var.name
  engine                    = "postgres"
  engine_version            = "16"
  instance_class            = local.small ? "db.t4g.micro" : "db.t4g.small"
  allocated_storage         = 20
  max_allocated_storage     = 100
  storage_type              = "gp3"
  storage_encrypted         = true
  db_name                   = "certmesh"
  username                  = "certmesh"
  password                  = random_password.generated["database"].result
  db_subnet_group_name      = aws_db_subnet_group.main[0].name
  vpc_security_group_ids    = [aws_security_group.data[0].id]
  multi_az                  = var.high_availability
  backup_retention_period   = var.high_availability ? 7 : 1
  deletion_protection       = var.high_availability
  skip_final_snapshot       = !var.high_availability
  final_snapshot_identifier = var.high_availability ? "${var.name}-final" : null
}

resource "aws_elasticache_subnet_group" "main" {
  count      = local.managed ? 1 : 0
  name       = var.name
  subnet_ids = aws_subnet.private[*].id
}

resource "aws_elasticache_replication_group" "main" {
  count                      = local.managed ? 1 : 0
  replication_group_id       = var.name
  description                = "CertMesh cache"
  engine                     = "redis"
  engine_version             = "7.1"
  node_type                  = "cache.t4g.micro"
  num_cache_clusters         = var.high_availability ? 2 : 1
  automatic_failover_enabled = var.high_availability
  multi_az_enabled           = var.high_availability
  subnet_group_name          = aws_elasticache_subnet_group.main[0].name
  security_group_ids         = [aws_security_group.data[0].id]
  at_rest_encryption_enabled = true
  transit_encryption_enabled = true
  auth_token                 = random_password.generated["redis"].result
}

locals {
  secret_names = toset(["CERTMESH_DATABASE_URL", "CERTMESH_REDIS_URL", "CERTMESH_API_KEY", "CERTMESH_MASTER_KEY"])
  secret_values = {
    CERTMESH_DATABASE_URL = local.hybrid ? var.external_database_url : "postgresql://certmesh:${random_password.generated["database"].result}@${aws_db_instance.main[0].endpoint}/certmesh?sslmode=require"
    CERTMESH_REDIS_URL    = local.hybrid ? var.external_redis_url : "rediss://:${random_password.generated["redis"].result}@${aws_elasticache_replication_group.main[0].primary_endpoint_address}:6379/0"
    # Workers never check the API key, but production mode refuses to start without one.
    CERTMESH_API_KEY    = random_password.generated["api_key"].result
    CERTMESH_MASTER_KEY = local.hybrid ? var.master_key : random_password.generated["master_key"].result
  }
}

resource "aws_secretsmanager_secret" "app" {
  for_each                = local.secret_names
  name_prefix             = "${var.name}/${each.key}-"
  recovery_window_in_days = var.high_availability ? 30 : 0
}

resource "aws_secretsmanager_secret_version" "app" {
  for_each      = local.secret_names
  secret_id     = aws_secretsmanager_secret.app[each.key].id
  secret_string = local.secret_values[each.key]
}
