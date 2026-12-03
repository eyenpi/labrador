env       = "dev"
network   = "10.20.0.0/16"
# Dev holds the only copy of the data since prod was deleted on 3 December 2026.
keep_data = true

# GitHub names the repository with the fixed ids of its owner and of itself.
github_subject       = "repo:eyenpi@60272711/labrador@1471691863"
github_may_ship_from = "ref:refs/heads/main"
github_builds_images = true

# Two hours with no channel polled mail the alerts topic: the server or its timer may be down.
quiet_hours = 2
