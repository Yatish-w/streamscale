"""
Locust load profile for the /play endpoint (SQS-buffered path).

This path enqueues the play event to SQS and returns 202 immediately.
Background consumer workers in the stream service then drain the queue
and increment play_count via DynamoDB's atomic ADD - which is what
makes this path actually correct under concurrency.

Same shape as locust_play_direct.py so the two runs are apples-to-apples
on load profile.
"""

import os

from locust import HttpUser, task, constant


SONG_ID = os.environ.get("SONG_ID", "exp1-song")


class PlaySQSUser(HttpUser):
    wait_time = constant(0)

    @task
    def fire_play(self):
        self.client.post(
            "/play",
            json={"song_id": SONG_ID, "user_id": "locust"},
            name="POST /play",
        )
