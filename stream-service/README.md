# stream-service

Go HTTP service that records song play events. Provides two write paths —
a naive read-modify-write for baseline comparison and an SQS-buffered
pipeline for correct concurrent writes — plus a background consumer that
drains the queue into DynamoDB using atomic increments.

## Responsibilities

- Accept play events over HTTP and either write directly or enqueue to SQS
- Run a background consumer pool that processes queued events serially per song
- Increment play counts in DynamoDB using atomic `ADD` to avoid lost updates
- Deduplicate redelivered SQS messages using a conditional write to a dedup table

## Endpoints

| Method | Path               | Description                                      |
|--------|--------------------|--------------------------------------------------|
| GET    | `/health`          | Liveness check — returns `{"status":"ok"}`       |
| POST   | `/play`            | Enqueue a play event to SQS (buffered path)      |
| POST   | `/play-direct`     | Naive read-modify-write to DynamoDB (direct path)|
| GET    | `/play-count/:id`  | Read the current play count for a song           |

### `POST /play` — SQS-buffered path

```json
{ "song_id": "song1", "user_id": "u42" }
```

The handler generates a unique `event_id`, marshals the event to JSON,
and calls `sqs.SendMessage`. Returns `HTTP 202 Accepted` immediately.
The consumer processes the event asynchronously.

### `POST /play-direct` — naive direct path

Performs a read-modify-write on DynamoDB without any concurrency control:

```
GetItem(song_id)  →  count++  →  PutItem(count)
```

This is **intentionally racy**. Two concurrent goroutines reading the same
count will both write `count+1`, silently dropping one increment. This path
exists to demonstrate the lost-update problem in Experiment 1.

## SQS consumer

The consumer starts as a background goroutine when the service boots.

```
pollSQS goroutine
  └─ long-polls SQS (up to 10 messages, 5 s wait)
  └─ fans messages out to msgCh (buffered channel)

4 worker goroutines
  └─ read from msgCh
  └─ call handleMessage → incrementPlayCount (atomic ADD)
  └─ DeleteMessage on success
  └─ leave message in queue on failure (redelivered after visibility timeout)
```

### Atomic increment

The consumer writes via `UpdateItem` with `ADD play_count :1`:

```
UpdateItem(song_id, "ADD play_count :inc")
```

DynamoDB executes this atomically — concurrent consumers on the same song
cannot race. No lost updates regardless of worker count or concurrency.

### Idempotent processing (dedup)

SQS delivers messages at least once. If a consumer crashes or times out,
the message reappears and gets processed again, overcounting the play.

The dedup path prevents this using a conditional write to a `processed_events`
table before incrementing:

```
1. PutItem(event_id, condition: attribute_not_exists(event_id))
   → ConditionalCheckFailed  →  already processed, skip
   → Success                 →  new event, proceed

2. UpdateItem(song_id, ADD play_count :1)
```

The dedup table uses a 24-hour TTL so entries expire automatically.
Events without an `event_id` (older format) fall back to non-idempotent
processing.

## Configuration

| Env var            | Default          | Description                              |
|--------------------|------------------|------------------------------------------|
| `PORT`             | `8081`           | HTTP listen port                         |
| `DYNAMO_TABLE`     | `play_counts`    | DynamoDB table for play counts           |
| `DEDUP_TABLE`      | `processed_events` | DynamoDB table for dedup tracking      |
| `DYNAMO_ENDPOINT`  | _(empty)_        | Override for local DynamoDB              |
| `SQS_QUEUE_URL`    | _(required)_     | Full SQS queue URL                       |
| `SQS_ENDPOINT`     | _(empty)_        | Override for local SQS (e.g. ElasticMQ) |
| `AWS_REGION`       | `us-east-1`      | AWS region                               |

## DynamoDB schemas

**play_counts** table

| Attribute    | Type   | Role          |
|--------------|--------|---------------|
| `song_id`    | String | Partition key |
| `play_count` | Number | Atomic counter |

**processed_events** table (dedup)

| Attribute  | Type   | Role                          |
|------------|--------|-------------------------------|
| `event_id` | String | Partition key                 |
| `song_id`  | String | For logging/debugging         |
| `ttl`      | Number | Unix timestamp — DynamoDB TTL |

## Running locally

```bash
# Start local dependencies
docker run -d -p 8000:8000 amazon/dynamodb-local
docker run -d -p 9324:9324 softwaremill/elasticmq

# Run the service
DYNAMO_ENDPOINT=http://localhost:8000 \
SQS_ENDPOINT=http://localhost:9324 \
SQS_QUEUE_URL=http://localhost:9324/000000000000/play-events \
go run .
```

## Running tests

```bash
go test ./...
```

Tests use mock implementations of `DynamoDBAPI` and `SQSAPI`.

## Key design decisions

**SQS as a serialisation buffer** — by enqueuing concurrent play events
and processing them through a small worker pool, the service avoids
simultaneous `GetItem → PutItem` races on a single DynamoDB row. The
tradeoff is write-to-visibility latency: a play acknowledged over HTTP
may not appear in `play_count` for several seconds while the queue drains.

**Atomic `ADD` over read-modify-write** — even inside the consumer, a
plain read-modify-write would still race if two workers processed the same
song simultaneously. `UpdateItem` with `ADD` pushes the atomicity into
DynamoDB itself, making the result correct regardless of worker parallelism.

**`/play-direct` kept in production code** — this endpoint is intentionally
broken under concurrency. It exists as the experimental baseline for
Experiment 1: load-test both paths under the same conditions, compare
`play_count` accuracy, and show why the SQS pipeline is necessary.
