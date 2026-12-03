# Every number of an environment is a variable. dev.tfvars and prod.tfvars set what differs.

variable "env" {
  description = "dev or prod"
  type        = string
  validation {
    condition     = contains(["dev", "prod"], var.env)
    error_message = "env is dev or prod."
  }
}

variable "network" {
  description = "The address range of the environment's own network"
  type        = string
}

variable "server_type" {
  type    = string
  default = "t4g.small"
}

variable "server_disk_gb" {
  type    = number
  default = 16
}

variable "db_type" {
  type    = string
  default = "db.t4g.micro"
}

variable "db_version" {
  description = "The major version of PostgreSQL. check, deploy/dump-on-server.sh and deploy/restore-on-server.sh use the same one."
  type        = string
  default     = "17"
}

variable "db_gb" {
  type    = number
  default = 20
}

variable "backup_days" {
  description = "How many daily backups the database keeps"
  type        = number
  default     = 7
}

variable "db_password_version" {
  description = "Raise by one to make a new database password"
  type        = number
  default     = 1
}

variable "db_password_length" {
  description = "How many characters the database password has"
  type        = number
  default     = 40
}

variable "keep_data" {
  description = "Guard the database against deletion, and take a last snapshot if it is deleted"
  type        = bool
}

variable "status_port" {
  description = "The port of the status page on the server. The same number as status_port in src/labrador/core/settings.py"
  type        = number
  default     = 8080
}

variable "status_password_version" {
  description = "Raise by one to make a new password for the status page"
  type        = number
  default     = 1
}

variable "status_password_length" {
  description = "How many characters the status page's password has"
  type        = number
  default     = 24
}

variable "log_days" {
  type    = number
  default = 30
}

variable "github_subject" {
  description = "How GitHub names the repository in its sign-in token. Read it with: gh api repos/OWNER/NAME/actions/oidc/customization/sub"
  type        = string
}

variable "github_may_ship_from" {
  description = "Which workflow runs may ship here, as GitHub names them in its token"
  type        = string
}

variable "github_builds_images" {
  description = "Whether the workflow that ships here also builds the image"
  type        = bool
}

variable "command_output_days" {
  description = "How many days the output of a command sent to the server stays in the bucket"
  type        = number
  default     = 7
}

variable "copy_to" {
  description = "The environment copy-prod-to-dev fills from this one. Its server may read the copy of this database. Empty for none"
  type        = string
  default     = ""
}

variable "copy_days" {
  description = "How many days a copy of the database for the other environment stays in the bucket"
  type        = number
  default     = 1
}

variable "alert_email" {
  description = "Where the brief's alerts go. infra/tf reads it from BUDGET_EMAIL in the keys file"
  type        = string
  sensitive   = true
}

variable "quiet_hours" {
  description = "Hours with no channel polled before the alarm mails the alerts topic. 0 is no alarm"
  type        = number
  default     = 0
}
