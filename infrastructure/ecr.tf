resource "aws_ecr_repository" "catalog" {
  name                 = "streamscale/catalog-service"
  image_tag_mutability = "MUTABLE"
  force_delete         = true
}

resource "aws_ecr_repository" "stream" {
  name                 = "streamscale/stream-service"
  image_tag_mutability = "MUTABLE"
  force_delete         = true
}
