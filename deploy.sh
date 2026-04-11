#!/usr/bin/env bash
#
# One-shot deploy for StreamScale.
#
# Walks the same steps the README documents, in order:
#   1. terraform apply         (skippable with --skip-terraform)
#   2. ECR login
#   3. docker build + push     (catalog and/or stream)
#   4. force a new ECS deployment for the rebuilt services
#   5. wait until both services report stable
#   6. print the ALB URL
#
# Usage:
#   scripts/deploy.sh                           # full deploy
#   scripts/deploy.sh --skip-terraform          # code-only redeploy (infra already up)
#   scripts/deploy.sh --service stream          # only rebuild + redeploy stream-service
#   scripts/deploy.sh --service catalog         # only rebuild + redeploy catalog-service
#   scripts/deploy.sh --skip-terraform --service stream   # the fast iteration loop
#
# Requires: aws cli (configured), terraform, docker.

set -euo pipefail

REGION="${AWS_REGION:-us-east-1}"
SKIP_TERRAFORM=0
SERVICE_FILTER="both"   # both|catalog|stream

while [[ $# -gt 0 ]]; do
  case "$1" in
    --skip-terraform)
      SKIP_TERRAFORM=1
      shift
      ;;
    --service)
      SERVICE_FILTER="${2:-}"
      if [[ "$SERVICE_FILTER" != "catalog" && "$SERVICE_FILTER" != "stream" && "$SERVICE_FILTER" != "both" ]]; then
        echo "ERROR: --service must be one of: catalog, stream, both" >&2
        exit 1
      fi
      shift 2
      ;;
    -h|--help)
      sed -n '2,22p' "$0"
      exit 0
      ;;
    *)
      echo "ERROR: unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

# Find repo root from this script's location so it can be invoked from anywhere
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
INFRA_DIR="$SCRIPT_DIR/infrastructure"

section() {
  echo
  echo "================================================================"
  echo "  $1"
  echo "================================================================"
}

# --- Sanity checks ---

for tool in aws terraform docker; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "ERROR: $tool is not installed or not on PATH" >&2
    exit 1
  fi
done

section "Verifying AWS credentials"
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
echo "  account: $ACCOUNT"
echo "  region:  $REGION"

REGISTRY="$ACCOUNT.dkr.ecr.$REGION.amazonaws.com"

# --- 1. terraform ---

if [[ "$SKIP_TERRAFORM" -eq 0 ]]; then
  section "Applying Terraform"
  cd "$INFRA_DIR"
  if [[ ! -d ".terraform" ]]; then
    terraform init
  fi
  terraform apply -auto-approve
  cd "$REPO_ROOT"
else
  echo
  echo "Skipping terraform apply (--skip-terraform)"
fi

# --- 2. ECR login ---

section "Logging in to ECR"
aws ecr get-login-password --region "$REGION" \
  | docker login --username AWS --password-stdin "$REGISTRY"

# --- 3. Build + push ---

build_and_push() {
  local svc="$1"
  local image="$REGISTRY/streamscale/$svc:latest"
  section "Building $svc"
  docker build --platform linux/amd64 -t "$image" "$REPO_ROOT/$svc"
  section "Pushing $svc"
  docker push "$image"
}

services_to_deploy=()
case "$SERVICE_FILTER" in
  both)
    build_and_push "catalog-service"
    build_and_push "stream-service"
    services_to_deploy=("catalog-service" "stream-service")
    ;;
  catalog)
    build_and_push "catalog-service"
    services_to_deploy=("catalog-service")
    ;;
  stream)
    build_and_push "stream-service"
    services_to_deploy=("stream-service")
    ;;
esac

# --- 4. Force ECS deployment ---

section "Forcing new ECS deployments"
for svc in "${services_to_deploy[@]}"; do
  echo "  $svc"
  aws ecs update-service \
    --cluster streamscale \
    --service "$svc" \
    --force-new-deployment \
    --region "$REGION" \
    --query 'service.[serviceName,status]' \
    --output text
done

# --- 5. Wait for stability ---

section "Waiting for services to stabilize"
echo "  (this can take a few minutes - ECS is rolling tasks)"
aws ecs wait services-stable \
  --cluster streamscale \
  --services "${services_to_deploy[@]}" \
  --region "$REGION"
echo "  all services stable"

# --- 6. Print URL ---

section "Done"
ALB_DNS="$(cd "$INFRA_DIR" && terraform output -raw alb_dns 2>/dev/null || true)"
if [[ -n "$ALB_DNS" ]]; then
  echo "  ALB:    http://$ALB_DNS"
  echo "  health: http://$ALB_DNS/health"
else
  echo "  (could not read alb_dns from terraform output)"
fi
echo
