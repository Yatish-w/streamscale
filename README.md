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
```

## Prerequisites

- AWS CLI configured (`aws configure`)
- Terraform >= 1.3
- Docker
- Go 1.24+
- Python 3.10+ (for experiments)

## Deploy

The Terraform setup is self-contained - it creates its own VPC, subnets, IAM role, everything. No pre-existing resources needed.

```bash
# 1. Stand up infra
cd infrastructure
terraform init
terraform apply

# 2. Build and push Docker images
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
REGION=us-east-1

aws ecr get-login-password --region $REGION | \
  docker login --username AWS --password-stdin $ACCOUNT.dkr.ecr.$REGION.amazonaws.com

docker build --platform linux/amd64 -t $ACCOUNT.dkr.ecr.$REGION.amazonaws.com/streamscale/catalog-service:latest ./catalog-service
docker build --platform linux/amd64 -t $ACCOUNT.dkr.ecr.$REGION.amazonaws.com/streamscale/stream-service:latest ./stream-service

docker push $ACCOUNT.dkr.ecr.$REGION.amazonaws.com/streamscale/catalog-service:latest
docker push $ACCOUNT.dkr.ecr.$REGION.amazonaws.com/streamscale/stream-service:latest

# 3. Force ECS to pick up the new images
aws ecs update-service --cluster streamscale --service catalog-service --force-new-deployment
aws ecs update-service --cluster streamscale --service stream-service --force-new-deployment

# 4. Wait for services to stabilize, then seed
aws ecs wait services-stable --cluster streamscale --services catalog-service stream-service
python scripts/seed.py
```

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
cd infrastructure
terraform destroy
```

## Team

Yatish, Mayank, Parthav
