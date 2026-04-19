variable "region" {
  default = "us-east-1"
}

variable "cache_enabled" {
  description = "Set to 'false' to bypass Redis and hit DynamoDB directly - used for Experiment 2 baseline"
  type        = string
  default     = "true"
}