env       = "prod"
network   = "10.30.0.0/16"
keep_data = true

# copy-prod-to-dev leaves a copy of prod's data in prod's bucket, and dev's server reads it there.
copy_to = "dev"

# GitHub names the repository with the fixed ids of its owner and of itself.
github_subject       = "repo:eyenpi@60272711/labrador@1471691863"
github_may_ship_from = "environment:prod"
github_builds_images = false

# Two hours with no channel polled mail the alerts topic: the server or its timer may be down.
quiet_hours = 2
