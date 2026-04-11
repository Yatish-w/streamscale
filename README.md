# StreamScale

A distributed music streaming backend built with Go, deployed on AWS. Two microservices sit behind an ALB on ECS Fargate - one handles song metadata with Redis caching, the other processes play events through SQS.

## Architecture

```
                        ┌──────────────┐
                        │     ALB      │
                        │  (port 80)   │
                        └──┬───────┬───┘
                /songs/*   │       │   /play*, /play-count*
                   ┌───────┘       └───────┐
                   v                       v
          ┌────────────────┐      ┌────────────────┐
          │ Catalog Service│      │ Stream Service  │
          │   (Go :8080)   │      │   (Go :8081)    │
          └───┬────────┬───┘      └───┬─────────┬───┘
              │        │              │         │
              v        v              v         v
          ┌───────┐ ┌────────┐   ┌────────┐ ┌────────┐
          │ Redis │ │DynamoDB│   │  SQS   │ │DynamoDB│
          │       │ │(songs) │   │(play-  │ │(play_  │
          └───────┘ └────────┘   │events) │ │counts) │
                                 └────────┘ └────────┘
```

**Catalog Service** - CRUD for song metadata. Uses a cache-aside pattern with ElastiCache Redis in front of DynamoDB. Cache hits return an `X-Cache: HIT` header.

**Stream Service** - Ingests play events. Two write paths: a direct DynamoDB write (`/play-direct`) and an SQS-buffered pipeline (`/play`) where background consumer workers poll the queue and update play counts. The SQS path is what we actually want to use - the direct path exists as a baseline for experiments.

## Project structure

```
catalog-service/       Go service for song metadata (DynamoDB + Redis)
stream-service/        Go service for play events (SQS + DynamoDB)
infrastructure/        Terraform files for the full AWS stack
experiments/           Python scripts for load testing and result analysis
  experiment-1/        Locust scripts and runner for the play-count accuracy experiment
results/               Output of every experiment we run
  preliminary/         Preliminary results that validate the system end-to-end
  experiment-1/        Results from Experiment 1 (play count accuracy under concurrency)
scripts/               Seed script to populate DynamoDB with sample songs
deploy.sh              One-shot deploy: terraform apply + docker build/push + ECS rollout
destroy.sh             One-shot teardown: terraform destroy with ECR repos force-cleaned
```

## Prerequisites

- AWS CLI configured (`aws configure`)
- Terraform >= 1.3
- Docker
- Go 1.24+
- Python 3.10+ (for experiments)

## Deploy

The Terraform setup is self-contained - it creates its own VPC, subnets, IAM role, everything. No pre-existing resources needed.

The whole deploy is wrapped in `deploy.sh` at the repo root:

```bash
# Full deploy: terraform apply + build + push + redeploy + wait stable
./deploy.sh

# Then seed the songs table
python scripts/seed.py
```

The script handles ECR login, builds and pushes both Docker images, forces a new ECS deployment, and waits for the services to stabilize. It pulls the AWS account from `aws sts get-caller-identity` so there's nothing to edit before running.

For the iterative loop while you're working on a single service, skip the parts you don't need:

```bash
# Infra is already up, only one service changed
./deploy.sh --skip-terraform --service stream
./deploy.sh --skip-terraform --service catalog
```

If you'd rather see the underlying commands, read `deploy.sh` - it's a thin shell wrapper around the same `terraform`, `docker`, and `aws ecs` calls you'd run by hand.

## Run tests

Tests use mocked dependencies (in-memory Redis via miniredis, mock DynamoDB/SQS) - no AWS or Docker needed.

```bash
cd catalog-service && go test -v ./...
cd stream-service && go test -v ./...
```

## Experiments

We have a set of preliminary experiments that validate the system and collect baseline metrics. These run against a live deployment.

```bash
cd experiments
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

python preliminary_experiments.py                # runs all 4 experiments
python plot_results.py                           # generates charts in ../results/preliminary/
```

The `--base-url` flag is optional - by default it reads the ALB DNS from `terraform output`.

## Tear down

```bash
./destroy.sh             # rip everything out
./destroy.sh --dry-run   # show the terraform plan without applying
```

ECR repos are configured with `force_delete = true` so any images we pushed get cleaned up along with the repos. Local terraform state files are kept so the next `./deploy.sh` can re-create the same stack.

## Team

Yatish, Mayank, Parthav
