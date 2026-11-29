output "server" {
  description = "The id of the server"
  value       = aws_instance.server.id
}

output "bucket" {
  description = "The private bucket, for the seed rows"
  value       = aws_s3_bucket.private.bucket
}

output "github_role" {
  description = "The role GitHub ships through"
  value       = aws_iam_role.github.arn
}

output "image_store" {
  value = data.aws_ecr_repository.images.repository_url
}
