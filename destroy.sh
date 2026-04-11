#!/usr/bin/env bash
#
# Tear everything down. The mirror image of deploy.sh.
#
# Runs `terraform destroy -auto-approve` against the infrastructure
# directory. ECR repos have force_delete = true so any images we
# pushed get cleaned up automatically along with the repos.
#
# Usage:
#   ./destroy.sh           # destroy everything (no prompt)
#   ./destroy.sh --dry-run # show the terraform plan without applying
#
# Requires: aws cli (configured), terraform.

set -euo pipefail

DRY_RUN=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      sed -n '2,15p' "$0"
      exit 0
      ;;
    *)
      echo "ERROR: unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$SCRIPT_DIR"
INFRA_DIR="$REPO_ROOT/infrastructure"

section() {
  echo
  echo "================================================================"
  echo "  $1"
  echo "================================================================"
}

for tool in aws terraform; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "ERROR: $tool is not installed or not on PATH" >&2
    exit 1
  fi
done

section "Verifying AWS credentials"
aws sts get-caller-identity --query '[Account,Arn]' --output text

cd "$INFRA_DIR"

if [[ "$DRY_RUN" -eq 1 ]]; then
  section "Running terraform plan -destroy (dry run)"
  terraform plan -destroy
  echo
  echo "Dry run only - nothing was destroyed."
  exit 0
fi

section "Running terraform destroy"
terraform destroy -auto-approve

section "Done"
echo "  All AWS resources have been torn down."
echo "  Local state files (terraform.tfstate*) are kept so the next"
echo "  ./deploy.sh can re-create the same stack."
echo
