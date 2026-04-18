"""
Experiment 3 — Throughput Scaling
300 users | 70% reads (GET /songs) | 30% writes (POST /play via SQS path)
Spawn rate: 5 users/sec (ramps to 300 in 60s)
"""

import random
from locust import HttpUser, task, between, events
import logging

# Song IDs seeded by scripts/seed.py — adjust range to match your seed count
SONG_IDS = [f"song_{i:04d}" for i in range(1, 101)]   # song_0001 … song_0100


class StreamScaleUser(HttpUser):
    wait_time = between(0.5, 1.5)   # think time between requests

    # ── READ (70%) ────────────────────────────────────────────────────
    @task(7)
    def get_song(self):
        """GET /songs/{id} — Catalog Service (Redis cache-aside)"""
        song_id = random.choice(SONG_IDS)
        with self.client.get(
            f"/songs/{song_id}",
            name="/songs/[id]",
            catch_response=True
        ) as resp:
            if resp.status_code == 200:
                resp.success()
            elif resp.status_code == 404:
                # 404 is valid — song might not exist
                resp.success()
            else:
                resp.failure(f"Unexpected status: {resp.status_code}")

    # ── WRITE (30%) ───────────────────────────────────────────────────
    @task(3)
    def play_song(self):
        """POST /play — Stream Service (SQS-buffered path)"""
        song_id = random.choice(SONG_IDS)
        payload = {
            "song_id": song_id,
            "user_id": f"user_{random.randint(1, 1000)}"
        }
        with self.client.post(
            "/play",
            json=payload,
            name="/play",
            catch_response=True
        ) as resp:
            if resp.status_code in (200, 201, 202):
                resp.success()
            else:
                resp.failure(f"Unexpected status: {resp.status_code}")


@events.test_start.add_listener
def on_test_start(environment, **kwargs):
    logging.info("Experiment 3 starting — 300 users, 70/30 read/write mix")

@events.test_stop.add_listener
def on_test_stop(environment, **kwargs):
    logging.info("Experiment 3 complete")