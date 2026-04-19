resource "aws_ecs_cluster" "main" {
  name = "streamscale"
}

# --- Catalog Service ---

resource "aws_ecs_task_definition" "catalog" {
  family                   = "catalog-service"
  network_mode             = "awsvpc"
  requires_compatibilities = ["FARGATE"]
  cpu                      = "256"
  memory                   = "512"
  execution_role_arn       = aws_iam_role.streamscale.arn
  task_role_arn            = aws_iam_role.streamscale.arn

  container_definitions = jsonencode([
    {
      name      = "catalog"
      image     = local.catalog_image
      essential = true
      portMappings = [{ containerPort = 8080, protocol = "tcp" }]
      environment = [
        { name = "PORT",          value = "8080" },
        { name = "REDIS_ADDR",    value = "${aws_elasticache_cluster.redis.cache_nodes[0].address}:6379" },
        { name = "DYNAMO_TABLE",  value = "songs" },
        { name = "AWS_REGION",    value = var.region },
        { name = "CACHE_ENABLED", value = var.cache_enabled }
      ]
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          "awslogs-group"         = "/ecs/catalog-service"
          "awslogs-region"        = var.region
          "awslogs-stream-prefix" = "ecs"
          "awslogs-create-group"  = "true"
        }
      }
    }
  ])
}

resource "aws_ecs_service" "catalog" {
  name            = "catalog-service"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.catalog.arn
  desired_count   = 1
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = aws_subnet.public[*].id
    security_groups  = [aws_security_group.ecs.id]
    assign_public_ip = true
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.catalog.arn
    container_name   = "catalog"
    container_port   = 8080
  }

  depends_on = [aws_lb_listener.http]
}

# --- Stream Service ---

resource "aws_ecs_task_definition" "stream" {
  family                   = "stream-service"
  network_mode             = "awsvpc"
  requires_compatibilities = ["FARGATE"]
  cpu                      = "256"
  memory                   = "512"
  execution_role_arn       = aws_iam_role.streamscale.arn
  task_role_arn            = aws_iam_role.streamscale.arn

  container_definitions = jsonencode([
    {
      name      = "stream"
      image     = local.stream_image
      essential = true
      portMappings = [{ containerPort = 8081, protocol = "tcp" }]
      environment = [
        { name = "PORT",          value = "8081" },
        { name = "DYNAMO_TABLE",  value = "play_counts" },
        { name = "DEDUP_TABLE",   value = "processed_events" },
        { name = "AWS_REGION",    value = var.region },
        { name = "SQS_QUEUE_URL", value = aws_sqs_queue.play_events.url }
      ]
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          "awslogs-group"         = "/ecs/stream-service"
          "awslogs-region"        = var.region
          "awslogs-stream-prefix" = "ecs"
          "awslogs-create-group"  = "true"
        }
      }
    }
  ])
}

resource "aws_ecs_service" "stream" {
  name            = "stream-service"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.stream.arn
  desired_count   = 1
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = aws_subnet.public[*].id
    security_groups  = [aws_security_group.ecs.id]
    assign_public_ip = true
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.stream.arn
    container_name   = "stream"
    container_port   = 8081
  }

  depends_on = [aws_lb_listener.http]
}