# One environment: its own network, server, database, keys, bucket and logs.
# dev and prod are both made from this definition. They share the code and nothing else.

terraform {
  required_version = ">= 1.11"
  required_providers {
    aws    = { source = "hashicorp/aws", version = "~> 6.0" }
    random = { source = "hashicorp/random", version = "~> 3.7" }
  }
  # The bucket, the region and the key come from infra/tf.
  backend "s3" {
    use_lockfile = true
    encrypt      = true
  }
}

provider "aws" {
  default_tags { tags = { project = "labrador", env = var.env } }
}

data "aws_caller_identity" "me" {}
data "aws_region" "here" {}
data "aws_availability_zones" "up" { state = "available" }

locals {
  name    = "labrador-${var.env}"
  account = data.aws_caller_identity.me.account_id
  region  = data.aws_region.here.region
  # Where this environment's keys live in Parameter Store.
  keys = "arn:aws:ssm:${local.region}:${local.account}:parameter/labrador/${var.env}"
}

# ---------- Network ----------

resource "aws_vpc" "net" {
  cidr_block           = var.network
  enable_dns_hostnames = true
  tags                 = { Name = local.name }
}

resource "aws_internet_gateway" "out" {
  vpc_id = aws_vpc.net.id
}

# The server's subnet has a way out to the internet. Nothing can come in: see the security group.
resource "aws_subnet" "server" {
  vpc_id                  = aws_vpc.net.id
  cidr_block              = cidrsubnet(var.network, 8, 0)
  availability_zone       = data.aws_availability_zones.up.names[0]
  map_public_ip_on_launch = true
  tags                    = { Name = "${local.name}-server" }
}

resource "aws_route_table" "out" {
  vpc_id = aws_vpc.net.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.out.id
  }
}

resource "aws_route_table_association" "server" {
  subnet_id      = aws_subnet.server.id
  route_table_id = aws_route_table.out.id
}

# The database's subnets have no way out and no way in from outside the network.
resource "aws_subnet" "db" {
  count             = 2
  vpc_id            = aws_vpc.net.id
  cidr_block        = cidrsubnet(var.network, 8, 10 + count.index)
  availability_zone = data.aws_availability_zones.up.names[count.index]
  tags              = { Name = "${local.name}-db-${count.index}" }
}

data "aws_ec2_managed_prefix_list" "cloudfront" {
  name = "com.amazonaws.global.cloudfront.origin-facing"
}

# One way in: the status page's port, and only for CloudFront. A shell is opened through
# Session Manager, which the server calls out to.
resource "aws_security_group" "server" {
  name        = "${local.name}-server"
  description = "The server. Nothing comes in."
  vpc_id      = aws_vpc.net.id
  ingress {
    description     = "The status page, from CloudFront only"
    from_port       = var.status_port
    to_port         = var.status_port
    protocol        = "tcp"
    prefix_list_ids = [data.aws_ec2_managed_prefix_list.cloudfront.id]
  }
  egress {
    description = "Out to the sources and to AWS"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# The database accepts connections only from its own server.
resource "aws_security_group" "db" {
  name        = "${local.name}-db"
  description = "The database. Only its own server comes in."
  vpc_id      = aws_vpc.net.id
  ingress {
    description     = "PostgreSQL from the server"
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [aws_security_group.server.id]
  }
}

# ---------- Database ----------

resource "aws_db_subnet_group" "db" {
  name       = local.name
  subnet_ids = aws_subnet.db[*].id
}

# The password is made here and written straight to the database and to Parameter Store.
# It is never in Terraform's state. Raise db_password_version to make a new one.
ephemeral "random_password" "db" {
  length  = var.db_password_length
  special = false
}

resource "aws_db_instance" "db" {
  identifier                 = local.name
  engine                     = "postgres"
  engine_version             = var.db_version
  auto_minor_version_upgrade = true
  instance_class             = var.db_type
  allocated_storage          = var.db_gb
  storage_type               = "gp3"
  storage_encrypted          = true
  db_name                    = "labrador"
  username                   = "labrador"
  password_wo                = ephemeral.random_password.db.result
  password_wo_version        = var.db_password_version
  db_subnet_group_name       = aws_db_subnet_group.db.name
  vpc_security_group_ids     = [aws_security_group.db.id]
  publicly_accessible        = false
  # Its own daily backups.
  backup_retention_period   = var.backup_days
  deletion_protection       = var.keep_data
  skip_final_snapshot       = !var.keep_data
  final_snapshot_identifier = var.keep_data ? "${local.name}-final" : null
  apply_immediately         = true
}

resource "aws_ssm_parameter" "database_url" {
  name             = "/labrador/${var.env}/DATABASE_URL"
  description      = "Where the program finds its database"
  type             = "SecureString"
  value_wo         = "postgresql://labrador:${ephemeral.random_password.db.result}@${aws_db_instance.db.address}:5432/labrador?sslmode=require"
  value_wo_version = var.db_password_version
  # A database made anew has a new password and a new address, so its address here is written anew too.
  lifecycle {
    replace_triggered_by = [aws_db_instance.db.id]
  }
}

# ---------- Status page ----------

# The page's password is made here and written straight to Parameter Store. It is never
# in Terraform's state. Raise status_password_version to make a new one. To read it:
#   aws ssm get-parameter --with-decryption --name /labrador/<env>/STATUS_PASSWORD
ephemeral "random_password" "status" {
  length  = var.status_password_length
  special = false
}

resource "aws_ssm_parameter" "status_password" {
  name             = "/labrador/${var.env}/STATUS_PASSWORD"
  description      = "The password of the status page"
  type             = "SecureString"
  value_wo         = ephemeral.random_password.status.result
  value_wo_version = var.status_password_version
}

data "aws_cloudfront_cache_policy" "none" {
  name = "Managed-CachingDisabled"
}

data "aws_cloudfront_origin_request_policy" "all" {
  name = "Managed-AllViewerExceptHostHeader"
}

# The page is reached over HTTPS through CloudFront, which keeps nothing and hands
# every request, with its password, to the program.
resource "aws_cloudfront_distribution" "status" {
  enabled     = true
  comment     = "${local.name} status page"
  price_class = "PriceClass_100"

  origin {
    origin_id   = "server"
    domain_name = aws_instance.server.public_dns
    custom_origin_config {
      http_port              = var.status_port
      https_port             = 443
      origin_protocol_policy = "http-only"
      origin_ssl_protocols   = ["TLSv1.2"]
    }
  }

  default_cache_behavior {
    target_origin_id         = "server"
    viewer_protocol_policy   = "redirect-to-https"
    allowed_methods          = ["GET", "HEAD"]
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = data.aws_cloudfront_cache_policy.none.id
    origin_request_policy_id = data.aws_cloudfront_origin_request_policy.all.id
  }

  restrictions {
    geo_restriction { restriction_type = "none" }
  }
  viewer_certificate { cloudfront_default_certificate = true }
}

# ---------- Bucket and logs ----------

# Private. It holds the seed rows, which are never in the repository.
resource "aws_s3_bucket" "private" {
  bucket = "${local.name}-${local.account}"
}

resource "aws_s3_bucket_public_access_block" "private" {
  bucket                  = aws_s3_bucket.private.id
  block_public_acls       = true
  ignore_public_acls      = true
  block_public_policy     = true
  restrict_public_buckets = true
}

# What a command sent to the server printed, written there by Session Manager. It is only
# needed while the command is read, so it goes after a few days.
resource "aws_s3_bucket_lifecycle_configuration" "private" {
  bucket = aws_s3_bucket.private.id
  rule {
    id     = "command-output"
    status = "Enabled"
    filter { prefix = "commands/" }
    expiration { days = var.command_output_days }
  }
  # A copy of the database for the other environment is needed only while it is read.
  dynamic "rule" {
    for_each = var.copy_to == "" ? [] : [1]
    content {
      id     = "copy-of-the-data"
      status = "Enabled"
      filter { prefix = "copy/" }
      expiration { days = var.copy_days }
    }
  }
}

# The one way data crosses between the environments: copy-prod-to-dev leaves a copy of this
# environment's database under copy/, and the other environment's server may read it there.
# It may read nothing else in this bucket, and this environment reads nothing of the other's.
data "aws_iam_policy_document" "copy" {
  count = var.copy_to == "" ? 0 : 1
  statement {
    sid       = "TheOtherServerReadsTheCopy"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.private.arn}/copy/*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${local.account}:role/labrador-${var.copy_to}-server"]
    }
  }
}

resource "aws_s3_bucket_policy" "copy" {
  count  = var.copy_to == "" ? 0 : 1
  bucket = aws_s3_bucket.private.id
  policy = data.aws_iam_policy_document.copy[0].json
  # The public access block refuses a policy it has not seen yet.
  depends_on = [aws_s3_bucket_public_access_block.private]
}

resource "aws_cloudwatch_log_group" "program" {
  name              = "/labrador/${var.env}"
  retention_in_days = var.log_days
}

# ---------- Server ----------

data "aws_ecr_repository" "images" {
  name = "labrador"
}

data "aws_iam_policy_document" "server_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "server" {
  name               = "${local.name}-server"
  assume_role_policy = data.aws_iam_policy_document.server_trust.json
}

# Session Manager, in place of SSH.
resource "aws_iam_role_policy_attachment" "session_manager" {
  role       = aws_iam_role.server.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

data "aws_iam_policy_document" "server" {
  statement {
    sid       = "ReadItsOwnKeys"
    actions   = ["ssm:GetParametersByPath", "ssm:GetParameters", "ssm:GetParameter"]
    resources = [local.keys, "${local.keys}/*"]
  }
  # The Session Manager policy above lets a server read every parameter in the account.
  # This closes that: a server reads its own environment's keys and no other's.
  statement {
    sid           = "ReadNoOtherKeys"
    effect        = "Deny"
    actions       = ["ssm:GetParametersByPath", "ssm:GetParameters", "ssm:GetParameter", "ssm:GetParameterHistory"]
    not_resources = [local.keys, "${local.keys}/*"]
  }
  # The Session Manager policy also lets a server list the names of every parameter.
  statement {
    sid       = "ListNoKeys"
    effect    = "Deny"
    actions   = ["ssm:DescribeParameters"]
    resources = ["*"]
  }
  statement {
    sid       = "SignInToTheImageStore"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    sid       = "PullImages"
    actions   = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability"]
    resources = [data.aws_ecr_repository.images.arn]
  }
  statement {
    sid       = "ReadItsOwnBucket"
    actions   = ["s3:GetObject", "s3:ListBucket"]
    resources = [aws_s3_bucket.private.arn, "${aws_s3_bucket.private.arn}/*"]
  }
  # Session Manager writes what a command printed to the bucket, through the server's role.
  statement {
    sid       = "WriteWhatACommandPrinted"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.private.arn}/commands/*"]
  }
  dynamic "statement" {
    # copy-prod-to-dev: the server leaves a copy of its database in its own bucket.
    for_each = var.copy_to == "" ? [] : [1]
    content {
      sid       = "LeaveACopyOfItsData"
      actions   = ["s3:PutObject"]
      resources = ["${aws_s3_bucket.private.arn}/copy/*"]
    }
  }
  statement {
    sid       = "SeeHowItsBucketIsEncrypted"
    actions   = ["s3:GetEncryptionConfiguration"]
    resources = [aws_s3_bucket.private.arn]
  }
  statement {
    sid       = "SendItsAlerts"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alerts.arn]
  }
  statement {
    sid       = "WriteItsOwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.program.arn}:*"]
  }
}

resource "aws_iam_role_policy" "server" {
  name   = "labrador"
  role   = aws_iam_role.server.id
  policy = data.aws_iam_policy_document.server.json
}

resource "aws_iam_instance_profile" "server" {
  name = "${local.name}-server"
  role = aws_iam_role.server.name
}

data "aws_ssm_parameter" "ami" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64"
}

resource "aws_instance" "server" {
  ami                    = nonsensitive(data.aws_ssm_parameter.ami.value)
  instance_type          = var.server_type
  subnet_id              = aws_subnet.server.id
  vpc_security_group_ids = [aws_security_group.server.id]
  iam_instance_profile   = aws_iam_instance_profile.server.name
  # No key pair, so no SSH. Docker is all the server needs before the first deploy.
  user_data                   = file("${path.module}/server-setup.sh")
  user_data_replace_on_change = true

  metadata_options {
    http_tokens = "required"
    # One hop: the server reads its role, a container on it can't.
    http_put_response_hop_limit = 1
  }
  root_block_device {
    volume_size = var.server_disk_gb
    volume_type = "gp3"
    encrypted   = true
  }
  # No charge for bursts above the baseline.
  credit_specification { cpu_credits = "standard" }

  tags = { Name = local.name, "labrador-env" = var.env }
  # A newer system image must not replace a running server by itself.
  lifecycle { ignore_changes = [ami] }
}

# ---------- Alerts ----------

# The alerts of the day's live brief, by email. The server sends each brief's once, through its
# role: deploy/on-server.sh writes labrador-mail, which names the topic as labrador-<env>-alerts.
# AWS emails the address once to ask it to confirm, and sends nothing to it before that.
resource "aws_sns_topic" "alerts" {
  name = "${local.name}-alerts"
}

resource "aws_sns_topic_subscription" "alerts" {
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# A dead server or timer writes no line. Each hourly fetch on prod logs a line for each channel it polls, so
# quiet_hours without one mail the same topic, and its end mails it again. Dev polls for the cases only, and is
# quiet on most hours, so it has no such alarm.
resource "aws_cloudwatch_log_metric_filter" "polls" {
  count          = var.quiet_hours > 0 ? 1 : 0
  name           = "${local.name}-polls"
  log_group_name = aws_cloudwatch_log_group.program.name
  pattern        = "\"INFO channel\" \" new\""
  metric_transformation {
    name          = "polls"
    namespace     = "labrador/${var.env}"
    value         = "1"
    default_value = "0"
  }
}

resource "aws_cloudwatch_metric_alarm" "quiet" {
  count               = var.quiet_hours > 0 ? 1 : 0
  alarm_name          = "${local.name}-quiet"
  alarm_description   = "No channel was polled on ${var.env} for ${var.quiet_hours} hours: the server or its hourly timer may be down. ./check ${var.env} says more."
  namespace           = "labrador/${var.env}"
  metric_name         = "polls"
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = var.quiet_hours
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

# ---------- GitHub ----------

data "aws_iam_openid_connect_provider" "github" {
  url = "https://token.actions.githubusercontent.com"
}

# GitHub ships through this role. Only the named workflow runs of the repository can use it.
data "aws_iam_policy_document" "github_trust" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [data.aws_iam_openid_connect_provider.github.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["${var.github_subject}:${var.github_may_ship_from}"]
    }
  }
}

resource "aws_iam_role" "github" {
  name               = "${local.name}-github"
  assume_role_policy = data.aws_iam_policy_document.github_trust.json
}

data "aws_iam_policy_document" "github" {
  statement {
    sid       = "FindTheServer"
    actions   = ["ec2:DescribeInstances"]
    resources = ["*"]
  }
  statement {
    sid       = "RunACommandOnThisServerOnly"
    actions   = ["ssm:SendCommand"]
    resources = [aws_instance.server.arn, "arn:aws:ssm:${local.region}::document/AWS-RunShellScript"]
  }
  # What a command printed is in this environment's bucket, and only there may the role read it.
  # ssm:GetCommandInvocation would show it too, but AWS grants that action on every server or none.
  statement {
    sid       = "ReadWhatACommandPrinted"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.private.arn}/commands/*"]
  }
  statement {
    sid       = "FindWhatACommandPrinted"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.private.arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["commands/*"]
    }
  }
  statement {
    sid       = "SignInToTheImageStore"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    sid       = "SeeWhichImagesExist"
    actions   = ["ecr:DescribeImages", "ecr:BatchGetImage"]
    resources = [data.aws_ecr_repository.images.arn]
  }
  dynamic "statement" {
    # Only the environment that builds images may add one. The other one uses what is there.
    for_each = var.github_builds_images ? [1] : []
    content {
      sid = "AddAnImage"
      actions = [
        "ecr:BatchCheckLayerAvailability", "ecr:GetDownloadUrlForLayer",
        "ecr:InitiateLayerUpload", "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage",
      ]
      resources = [data.aws_ecr_repository.images.arn]
    }
  }
  dynamic "statement" {
    # The environment that ships an image built for the other one tags it as shipped, with
    # its own name before the commit. The image store keeps the images so tagged.
    for_each = var.github_builds_images ? [] : [1]
    content {
      sid       = "TagTheShippedImage"
      actions   = ["ecr:PutImage"]
      resources = [data.aws_ecr_repository.images.arn]
    }
  }
}

resource "aws_iam_role_policy" "github" {
  name   = "ship"
  role   = aws_iam_role.github.id
  policy = data.aws_iam_policy_document.github.json
}
