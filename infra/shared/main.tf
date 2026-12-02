# What dev and prod both use: the store of built images, and GitHub's way to sign in.

terraform {
  required_version = ">= 1.11"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 6.0" }
  }
  # The bucket, the region and the key come from infra/tf.
  backend "s3" {
    use_lockfile = true
    encrypt      = true
  }
}

provider "aws" {
  default_tags { tags = { project = "labrador" } }
}

variable "images_kept" {
  description = "How many built images the store keeps, the newest first. It never removes one of those shipped to prod that the rule before keeps. Going back needs the earlier ones."
  type        = number
  default     = 30
}

variable "shipped_images_kept" {
  description = "How many of the images shipped to prod the store keeps, the newest first. Going back needs the one before."
  type        = number
  default     = 10
}

# One image for each commit. A tag is written once and never moved.
resource "aws_ecr_repository" "labrador" {
  name                 = "labrador"
  image_tag_mutability = "IMMUTABLE"
  image_scanning_configuration { scan_on_push = true }
}

resource "aws_ecr_lifecycle_policy" "labrador" {
  repository = aws_ecr_repository.labrador.name
  # ship tags the image it sends to prod with prod- and the commit. Such an image matches the
  # first rule, so the second can't remove it: an image is removed by one rule at most, and a
  # rule never removes what a rule before it matches.
  policy = jsonencode({
    rules = [
      {
        rulePriority = 1
        description  = "Keep the newest images shipped to prod"
        selection = {
          tagStatus     = "tagged"
          tagPrefixList = ["prod-"]
          countType     = "imageCountMoreThan"
          countNumber   = var.shipped_images_kept
        }
        action = { type = "expire" }
      },
      {
        rulePriority = 2
        description  = "Keep the newest images"
        selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = var.images_kept }
        action       = { type = "expire" }
      },
    ]
  })
}

# GitHub Actions signs in with a short-lived token, so no AWS key is stored in GitHub.
resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

output "image_store" {
  value = aws_ecr_repository.labrador.repository_url
}

# ---------- Money ----------

variable "budget_usd" {
  description = "The month's spend on AWS, in dollars, above which AWS sends one email"
  type        = number
  default     = 60
}

variable "budget_email" {
  description = "Where the budget's email goes. infra/tf reads it from BUDGET_EMAIL in the keys file"
  type        = string
  sensitive   = true
}

# The email about money: the month's spend passed the amount, or AWS forecasts that it will.
# The other email is each environment's alerts, in infra/env.
resource "aws_budgets_budget" "month" {
  name         = "labrador-month"
  budget_type  = "COST"
  limit_amount = tostring(var.budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  dynamic "notification" {
    for_each = ["ACTUAL", "FORECASTED"]
    content {
      notification_type          = notification.value
      comparison_operator        = "GREATER_THAN"
      threshold                  = 100
      threshold_type             = "PERCENTAGE"
      subscriber_email_addresses = [var.budget_email]
    }
  }
}
