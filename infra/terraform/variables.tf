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
  description = "small: 1 API, 1 to 2 workers, small containers, micro database, no NAT gateway (about $95 a month). standard: 2 APIs, 2 to 8 workers, private subnets behind NAT."
  validation {
    condition     = contains(["small", "standard"], var.size)
    error_message = "size must be \"small\" or \"standard\"."
  }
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
