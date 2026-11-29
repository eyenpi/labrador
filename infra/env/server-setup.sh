#!/bin/bash
# Runs once, when the server is made. Everything else arrives with a deploy.
set -euo pipefail
dnf install -y docker
systemctl enable --now docker
