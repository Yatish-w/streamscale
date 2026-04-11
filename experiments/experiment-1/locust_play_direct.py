"""
Locust load profile for the /play-direct endpoint.

This is the naive read-modify-write path. Under concurrency, the in-Go
increment races with itself and silently drops updates - which is exactly
what Experiment 1 is built to demonstrate.

The runner (runner.py) sets the song_id via the SONG_ID environment
variable so the same Locust file can target different test songs across
runs without code changes.
"""

import os

from locust import HttpUser, task, constant


SONG_ID = os.environ.get("SONG_ID", "exp1-song")


class PlayDirectUser(HttpUser):
    # No think time - we want maximum pressure on the racy code path.
    wait_time = constant(0)

    @task
    def fire_play(self):
        self.client.post(
            "/play-direct",
            json={"song_id": SONG_ID, "user_id": "locust"},
            name="POST /play-direct",
        )
