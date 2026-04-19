# catalog-service

Go HTTP service that manages song metadata. Reads are served through a
Redis cache-aside layer; DynamoDB is the source of truth.

## Responsibilities

- Store and retrieve song records (title, artist, album, genre)
- Serve reads from Redis when available; fall back to DynamoDB on a miss
- Invalidate the Redis key on any write so reads stay consistent
- Expose an `X-Cache` header so callers can observe cache behaviour

## Endpoints

| Method | Path           | Description                              |
|--------|----------------|------------------------------------------|
| GET    | `/health`      | Liveness check — returns `{"status":"ok"}` |
| POST   | `/songs`       | Create a new song record in DynamoDB     |
| GET    | `/songs/:id`   | Fetch a song — Redis first, DynamoDB on miss |
| PUT    | `/songs/:id`   | Update a song and invalidate its cache key |

### Cache behaviour on `GET /songs/:id`

```
CACHE_ENABLED=true
  1. GET key song:<id> from Redis
     HIT  → return song, X-Cache: HIT
     MISS → fetch from DynamoDB, SET key in Redis (TTL 60s), return song, X-Cache: MISS

CACHE_ENABLED=false
  → skip Redis entirely, fetch from DynamoDB, X-Cache: DISABLED
```

### Cache invalidation on `PUT /songs/:id`

```
PUT /songs/:id  →  PutItem to DynamoDB  →  DEL song:<id> from Redis
```

The next `GET` will be a cache miss, fetching the updated record from
DynamoDB and re-warming the cache.

## Configuration

| Env var          | Default       | Description                        |
|------------------|---------------|------------------------------------|
| `PORT`           | `8080`        | HTTP listen port                   |
| `DYNAMO_TABLE`   | `songs`       | DynamoDB table name                |
| `DYNAMO_ENDPOINT`| _(empty)_     | Override for local DynamoDB        |
| `AWS_REGION`     | `us-east-1`   | AWS region                         |
| `REDIS_ADDR`     | `localhost:6379` | Redis address                   |
| `REDIS_PASSWORD` | _(empty)_     | Redis auth password                |
| `CACHE_ENABLED`  | `true`        | Set to `false` to bypass Redis     |

## DynamoDB schema

Table: `songs`

| Attribute | Type   | Role          |
|-----------|--------|---------------|
| `id`      | String | Partition key |
| `title`   | String |               |
| `artist`  | String |               |
| `album`   | String |               |
| `genre`   | String |               |

## Running locally

```bash
# Start local dependencies
docker run -d -p 6379:6379 redis
docker run -d -p 8000:8000 amazon/dynamodb-local

# Run the service
DYNAMO_ENDPOINT=http://localhost:8000 \
REDIS_ADDR=localhost:6379 \
CACHE_ENABLED=true \
go run .
```

## Running tests

```bash
go test ./...
```

Tests use mock implementations of `DynamoDBAPI` and avoid real AWS or
Redis connections.

## Key design decisions

**Cache-aside over write-through** — the service only populates Redis on
a read miss, not on every write. This avoids warming the cache with data
that may never be read again, keeping Redis memory usage proportional to
actual read traffic.

**Synchronous invalidation on PUT** — the Redis key is deleted in the
same request that writes DynamoDB. This gives read-after-write
consistency: the first `GET` after a `PUT` will always return the updated
value (as a cache miss from DynamoDB), and the second `GET` will re-warm
from that fresh value.

**`CACHE_ENABLED` flag** — toggled via Terraform (`cache_enabled`
variable) between experiment runs. Allows back-to-back load tests on
identical infrastructure with the only variable being the cache layer.
