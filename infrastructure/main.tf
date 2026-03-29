terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
  required_version = ">= 1.3.0"
}

provider "aws" {
  region = var.region
}

data "aws_caller_identity" "current" {}
data "aws_availability_zones" "available" { state = "available" }

locals {
  account_id    = data.aws_caller_identity.current.account_id
  catalog_image = "${local.account_id}.dkr.ecr.${var.region}.amazonaws.com/streamscale/catalog-service:latest"
  stream_image  = "${local.account_id}.dkr.ecr.${var.region}.amazonaws.com/streamscale/stream-service:latest"
}