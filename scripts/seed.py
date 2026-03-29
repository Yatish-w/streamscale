
import argparse
import json
import subprocess
import requests
import sys


def get_alb_dns():
    """Fetch ALB DNS from Terraform output."""
    try:
        result = subprocess.run(
            ["terraform", "output", "-json", "alb_dns"],
            capture_output=True, text=True, cwd="infrastructure",
        )
        if result.returncode == 0:
            return "http://" + json.loads(result.stdout)
    except Exception:
        pass
    return None


BASE_URL = get_alb_dns() or "http://localhost"

SONGS = [
    {"id": "song1",  "title": "Blinding Lights",       "artist": "The Weeknd",      "album": "After Hours",         "genre": "Pop"},
    {"id": "song2",  "title": "Shape of You",           "artist": "Ed Sheeran",      "album": "Divide",              "genre": "Pop"},
    {"id": "song3",  "title": "Levitating",             "artist": "Dua Lipa",        "album": "Future Nostalgia",    "genre": "Pop"},
    {"id": "song4",  "title": "Bohemian Rhapsody",      "artist": "Queen",           "album": "A Night at the Opera","genre": "Rock"},
    {"id": "song5",  "title": "Hotel California",       "artist": "Eagles",          "album": "Hotel California",    "genre": "Rock"},
    {"id": "song6",  "title": "Stairway to Heaven",     "artist": "Led Zeppelin",    "album": "Led Zeppelin IV",     "genre": "Rock"},
    {"id": "song7",  "title": "God's Plan",             "artist": "Drake",           "album": "Scorpion",            "genre": "Hip-Hop"},
    {"id": "song8",  "title": "HUMBLE.",                "artist": "Kendrick Lamar",  "album": "DAMN.",               "genre": "Hip-Hop"},
    {"id": "song9",  "title": "Lose Yourself",          "artist": "Eminem",          "album": "8 Mile",              "genre": "Hip-Hop"},
    {"id": "song10", "title": "Superstition",           "artist": "Stevie Wonder",   "album": "Talking Book",        "genre": "R&B"},
    {"id": "song11", "title": "Redbone",                "artist": "Childish Gambino","album": "Awaken My Love",      "genre": "R&B"},
    {"id": "song12", "title": "Bad Guy",                "artist": "Billie Eilish",   "album": "When We All Fall Asleep", "genre": "Pop"},
    {"id": "song13", "title": "Happier",                "artist": "Olivia Rodrigo",  "album": "SOUR",                "genre": "Pop"},
    {"id": "song14", "title": "Anti-Hero",              "artist": "Taylor Swift",    "album": "Midnights",           "genre": "Pop"},
    {"id": "song15", "title": "As It Was",              "artist": "Harry Styles",    "album": "Harry's House",       "genre": "Pop"},
    {"id": "song16", "title": "Heat Waves",             "artist": "Glass Animals",   "album": "Dreamland",           "genre": "Indie"},
    {"id": "song17", "title": "Stay",                   "artist": "The Kid LAROI",   "album": "F*CK LOVE 3",         "genre": "Pop"},
    {"id": "song18", "title": "Peaches",                "artist": "Justin Bieber",   "album": "Justice",             "genre": "R&B"},
    {"id": "song19", "title": "Montero",                "artist": "Lil Nas X",       "album": "Montero",             "genre": "Pop"},
    {"id": "song20", "title": "Save Your Tears",        "artist": "The Weeknd",      "album": "After Hours",         "genre": "Pop"},
]

def seed(base_url):
    url = f"{base_url}/songs"
    ok, failed = 0, 0

    for song in SONGS:
        try:
            r = requests.post(url, json=song, timeout=10)
            if r.status_code in (200, 201):
                print(f"  seeded {song['id']} - {song['title']}")
                ok += 1
            else:
                print(f"  FAILED {song['id']} - status {r.status_code}: {r.text}")
                failed += 1
        except Exception as e:
            print(f"  ERROR {song['id']} - {e}")
            failed += 1

    print(f"\ndone: {ok} seeded, {failed} failed")
    return failed == 0

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=BASE_URL)
    args = parser.parse_args()
    success = seed(args.base_url.rstrip("/"))
    sys.exit(0 if success else 1)