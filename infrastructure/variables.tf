variable "region" {
  default = "us-east-1"
}

variable "account_id" {
  default = "212356688163"
}

variable "catalog_image" {
  default = "212356688163.dkr.ecr.us-east-1.amazonaws.com/streamscale/catalog-service:latest"
}

variable "stream_image" {
  default = "212356688163.dkr.ecr.us-east-1.amazonaws.com/streamscale/stream-service:latest"
}

variable "lab_role_arn" {
  default = "arn:aws:iam::212356688163:role/LabRole"
}