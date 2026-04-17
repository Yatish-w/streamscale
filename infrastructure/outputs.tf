output "alb_dns" {
  value = aws_lb.main.dns_name
}

output "catalog_url" {
  value = "http://${aws_lb.main.dns_name}/songs"
}

output "stream_url" {
  value = "http://${aws_lb.main.dns_name}/play"
}

output "sqs_queue_url" {
  value = aws_sqs_queue.play_events.url
}

output "redis_endpoint" {
  value = "${aws_elasticache_cluster.redis.cache_nodes[0].address}:6379"
}

output "elasticache_cluster_id" {
  value = aws_elasticache_cluster.redis.cluster_id
}