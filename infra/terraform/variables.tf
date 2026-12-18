variable "region" {
  type    = string
  default = "us-east-1"
}

variable "name" {
  type    = string
  default = "certmesh"
}

variable "image_tag" {
  type        = string
  description = "Tag of the image pushed to the ECR repository this module creates."
}

variable "allowed_cidrs" {
  type        = list(string)
  description = "Networks allowed to reach the dashboard, for example [\"203.0.113.7/32\"]."
}

variable "certificate_arn" {
  type        = string
  default     = ""
  description = "ACM certificate for HTTPS. When empty the load balancer serves plain HTTP and the access key crosses the network unencrypted, so use that for short tests only."
}

variable "size" {
  type        = string
  default     = "small"
  description = "small: everything on AWS at minimum size, no NAT gateway (about $95 a month). standard: production layout behind NAT (about $190 to $260). hybrid: only the workers and edge simulator on AWS, using an external PostgreSQL and Redis such as Railway's (about $25 to $30)."
  validation {
    condition     = contains(["small", "standard", "hybrid"], var.size)
    error_message = "size must be \"small\", \"standard\" or \"hybrid\"."
  }
}

variable "external_database_url" {
  type        = string
  default     = ""
  sensitive   = true
  description = "hybrid only: public PostgreSQL URL, for example Railway's DATABASE_PUBLIC_URL."
}

variable "external_redis_url" {
  type        = string
  default     = ""
  sensitive   = true
  description = "hybrid only: public Redis URL, for example Railway's REDIS_PUBLIC_URL."
}

variable "master_key" {
  type        = string
  default     = ""
  sensitive   = true
  description = "hybrid only: the exact CERTMESH_MASTER_KEY your API uses elsewhere, at least 24 characters."
}

variable "high_availability" {
  type        = bool
  default     = false
  description = "Standby database and cache, one NAT gateway per zone (standard size only), and deletion protection."
}

variable "worker_min" {
  type        = number
  default     = null
  description = "Fewest workers. Defaults to 1 for small, 2 for standard."
}

variable "worker_max" {
  type        = number
  default     = null
  description = "Most workers. Defaults to 2 for small, 8 for standard."
}
