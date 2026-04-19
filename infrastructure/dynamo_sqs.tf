resource "aws_dynamodb_table" "songs" {
  name         = "songs"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "id"

  attribute {
    name = "id"
    type = "S"
  }
}

resource "aws_dynamodb_table" "play_counts" {
  name         = "play_counts"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "song_id"

  attribute {
    name = "song_id"
    type = "S"
  }
}

resource "aws_dynamodb_table" "processed_events" {
  name         = "processed_events"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "event_id"

  attribute {
    name = "event_id"
    type = "S"
  }

  ttl {
    attribute_name = "ttl"
    enabled        = true
  }
}

resource "aws_sqs_queue" "play_events" {
  name                       = "play-events"
  visibility_timeout_seconds = 30
  message_retention_seconds  = 86400
}