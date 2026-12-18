output "dashboard_url" {
  value = local.hybrid ? "Runs elsewhere: this hybrid deployment has only the workers and edge simulator" : "${local.https ? "https" : "http"}://${aws_lb.main[0].dns_name}"
}

output "repository_url" {
  value = aws_ecr_repository.app.repository_url
}

output "region" {
  value = var.region
}

output "cluster" {
  value = aws_ecs_cluster.main.name
}

output "worker_task" {
  description = "Task definition used for one-off seed and benchmark runs."
  value       = aws_ecs_task_definition.app["worker"].family
}

output "log_group" {
  value = aws_cloudwatch_log_group.app.name
}

output "api_key" {
  value     = random_password.generated["api_key"].result
  sensitive = true
}

output "seed_network" {
  description = "Network settings for the one-off seed task in the README."
  value       = "awsvpcConfiguration={subnets=[${join(",", local.task_subnets)}],securityGroups=[${aws_security_group.app.id}],assignPublicIp=${local.small ? "ENABLED" : "DISABLED"}}"
}
