# --- StreamScale IAM Role ---
# Single role used for both ECS task execution and task role.

data "aws_iam_role" "existing" {
  name  = "StreamScale"
  count = 0 # set to 1 to import an existing role instead of creating
}

resource "aws_iam_role" "streamscale" {
  name = "StreamScale"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Principal = {
          Service = "ecs-tasks.amazonaws.com"
        }
        Action = "sts:AssumeRole"
      }
    ]
  })
}

# --- Managed policies for ECS task execution (pull images, push logs) ---

resource "aws_iam_role_policy_attachment" "ecs_execution" {
  role       = aws_iam_role.streamscale.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

# --- Inline policy for application-level access (DynamoDB, SQS, ElastiCache) ---

resource "aws_iam_role_policy" "app_access" {
  name = "streamscale-app-access"
  role = aws_iam_role.streamscale.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "DynamoDB"
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
          "dynamodb:DeleteItem",
          "dynamodb:Query",
          "dynamodb:Scan",
        ]
        Resource = [
          aws_dynamodb_table.songs.arn,
          aws_dynamodb_table.play_counts.arn,
          aws_dynamodb_table.processed_events.arn,
        ]
      },
      {
        Sid    = "SQS"
        Effect = "Allow"
        Action = [
          "sqs:SendMessage",
          "sqs:ReceiveMessage",
          "sqs:DeleteMessage",
          "sqs:GetQueueAttributes",
        ]
        Resource = aws_sqs_queue.play_events.arn
      },
      {
        Sid    = "CloudWatchLogs"
        Effect = "Allow"
        Action = [
          "logs:CreateLogGroup",
          "logs:CreateLogStream",
          "logs:PutLogEvents",
        ]
        Resource = "arn:aws:logs:${var.region}:${local.account_id}:*"
      }
    ]
  })
}
