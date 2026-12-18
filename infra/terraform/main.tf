terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.80"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
  # State holds the generated secrets. Before sharing this, move it to an encrypted S3 backend.
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { Project = var.name }
  }
}

locals {
  https = var.certificate_arn != ""
  image = "${aws_ecr_repository.app.repository_url}:${var.image_tag}"

  worker_min = coalesce(var.worker_min, local.small ? 1 : 2)
  worker_max = coalesce(var.worker_max, local.small ? 2 : 8)

  all_services = {
    api    = { command = ["api", "--host", "0.0.0.0"], cpu = local.small ? 256 : 512, memory = local.small ? 512 : 1024, count = local.small ? 1 : 2, port = 8000 }
    worker = { command = ["worker"], cpu = local.small ? 256 : 512, memory = local.small ? 512 : 1024, count = local.worker_min, port = 0 }
    # Simulated nodes live in memory, so there must be exactly one of these.
    edge = { command = ["edge", "--host", "0.0.0.0"], cpu = 256, memory = 512, count = 1, port = 9000 }
  }
  # In hybrid mode the API and dashboard run elsewhere, such as Railway.
  services = { for k, v in local.all_services : k => v if !(local.hybrid && k == "api") }
}

resource "aws_ecr_repository" "app" {
  name                 = var.name
  image_tag_mutability = "IMMUTABLE"
  force_delete         = !var.high_availability
  image_scanning_configuration {
    scan_on_push = true
  }
}

# Load balancer

resource "aws_lb" "main" {
  count                      = local.managed ? 1 : 0
  name                       = var.name
  load_balancer_type         = "application"
  security_groups            = [aws_security_group.alb[0].id]
  subnets                    = aws_subnet.public[*].id
  drop_invalid_header_fields = true
}

resource "aws_lb_target_group" "api" {
  count                = local.managed ? 1 : 0
  name                 = "${var.name}-api"
  port                 = 8000
  protocol             = "HTTP"
  target_type          = "ip"
  vpc_id               = aws_vpc.main.id
  deregistration_delay = 20
  health_check {
    path                = "/healthz"
    interval            = 10
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }
}

resource "aws_lb_listener" "main" {
  count             = local.managed ? 1 : 0
  load_balancer_arn = aws_lb.main[0].arn
  port              = local.https ? 443 : 80
  protocol          = local.https ? "HTTPS" : "HTTP"
  ssl_policy        = local.https ? "ELBSecurityPolicy-TLS13-1-2-2021-06" : null
  certificate_arn   = local.https ? var.certificate_arn : null
  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.api[0].arn
  }
}

# Permissions: ECS may read this app's secrets and nothing else. The app itself gets no AWS role.

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "execution" {
  name_prefix        = "${var.name}-execution-"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

resource "aws_iam_role_policy_attachment" "execution" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

data "aws_iam_policy_document" "secrets" {
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [for s in aws_secretsmanager_secret.app : s.arn]
  }
}

resource "aws_iam_role_policy" "secrets" {
  name   = "read-own-secrets"
  role   = aws_iam_role.execution.id
  policy = data.aws_iam_policy_document.secrets.json
}

# ECS

resource "aws_ecs_cluster" "main" {
  name = var.name
  lifecycle {
    precondition {
      condition     = !local.hybrid || (var.external_database_url != "" && var.external_redis_url != "" && length(var.master_key) >= 24)
      error_message = "size = \"hybrid\" needs external_database_url, external_redis_url and master_key (24 or more characters, the same one your API uses)."
    }
  }
}

resource "aws_service_discovery_http_namespace" "main" {
  name = var.name
}

resource "aws_cloudwatch_log_group" "app" {
  name              = "/ecs/${var.name}"
  retention_in_days = 14
}

resource "aws_ecs_task_definition" "app" {
  for_each                 = local.services
  family                   = "${var.name}-${each.key}"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = each.value.cpu
  memory                   = each.value.memory
  execution_role_arn       = aws_iam_role.execution.arn

  container_definitions = jsonencode([{
    name                   = each.key
    image                  = local.image
    command                = each.value.command
    essential              = true
    readonlyRootFilesystem = true
    stopTimeout            = 30
    portMappings = [for port in [each.value.port] : {
      name          = each.key
      containerPort = port
      protocol      = "tcp"
    } if port > 0]
    # The simulator holds no data and gets no secrets, so it keeps the development default.
    environment = [
      { name = "CERTMESH_EDGE_URL", value = "http://edge:9000" },
      { name = "CERTMESH_ENV", value = each.key == "edge" ? "development" : "production" },
    ]
    secrets = [for key in local.secret_names : {
      name      = key
      valueFrom = aws_secretsmanager_secret.app[key].arn
    } if each.key != "edge"]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.app.name
        awslogs-region        = var.region
        awslogs-stream-prefix = each.key
      }
    }
  }])
  depends_on = [aws_secretsmanager_secret_version.app]
}

resource "aws_ecs_service" "app" {
  for_each        = local.services
  name            = each.key
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.app[each.key].arn
  desired_count   = each.value.count
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = local.task_subnets
    security_groups  = [aws_security_group.app.id]
    assign_public_ip = local.small # needed to pull the image without a NAT gateway
  }

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  # Lets workers reach the simulator as http://edge:9000.
  service_connect_configuration {
    enabled   = true
    namespace = aws_service_discovery_http_namespace.main.arn
    dynamic "service" {
      for_each = each.key == "edge" ? [1] : []
      content {
        port_name = "edge"
        client_alias {
          port     = 9000
          dns_name = "edge"
        }
      }
    }
  }

  dynamic "load_balancer" {
    for_each = each.key == "api" ? [1] : []
    content {
      target_group_arn = aws_lb_target_group.api[0].arn
      container_name   = "api"
      container_port   = 8000
    }
  }

  lifecycle {
    ignore_changes = [desired_count] # owned by autoscaling
  }
  depends_on = [aws_lb_listener.main, aws_iam_role_policy.secrets]
}

resource "aws_appautoscaling_target" "worker" {
  service_namespace  = "ecs"
  resource_id        = "service/${aws_ecs_cluster.main.name}/${aws_ecs_service.app["worker"].name}"
  scalable_dimension = "ecs:service:DesiredCount"
  min_capacity       = local.worker_min
  max_capacity       = local.worker_max
}

resource "aws_appautoscaling_policy" "worker" {
  name               = "${var.name}-worker-cpu"
  policy_type        = "TargetTrackingScaling"
  service_namespace  = aws_appautoscaling_target.worker.service_namespace
  resource_id        = aws_appautoscaling_target.worker.resource_id
  scalable_dimension = aws_appautoscaling_target.worker.scalable_dimension
  target_tracking_scaling_policy_configuration {
    target_value = 60
    predefined_metric_specification {
      predefined_metric_type = "ECSServiceAverageCPUUtilization"
    }
  }
}
