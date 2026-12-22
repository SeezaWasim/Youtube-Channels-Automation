"""Upload a landscape episode to the channel authorized by its own refresh token.

Environment:
  YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET
  TTL_YOUTUBE_REFRESH_TOKEN / TBH_YOUTUBE_REFRESH_TOKEN

The channel ID check is deliberate: a valid Google token can point to the wrong
Brand Account. Never upload if the token resolves to a different channel.
"""
import os
import pathlib
import time

import requests

API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
TOKEN = "https://oauth2.googleapis.com/token"
CHUNK = 8 * 1024 * 1024
PREFIX = {"the-theology-lab": "TTL", "the-better-habit": "TBH"}


def access_token(channel):
    prefix = PREFIX[channel]
    values = {
        "client_id": os.environ["YOUTUBE_CLIENT_ID"],
        "client_secret": os.environ["YOUTUBE_CLIENT_SECRET"],
        "refresh_token": os.environ[f"{prefix}_YOUTUBE_REFRESH_TOKEN"],
        "grant_type": "refresh_token",
    }
    r = requests.post(TOKEN, data=values, timeout=30)
    r.raise_for_status()
    return r.json()["access_token"]


def verify_channel(token, channel, expected):
    r = requests.get(API + "/channels", params={"part": "id", "mine": "true"},
                     headers={"Authorization": f"Bearer {token}"}, timeout=30)
    r.raise_for_status()
    ids = {item["id"] for item in r.json().get("items", [])}
    if expected not in ids:
        raise RuntimeError(f"OAuth token for {channel} does not belong to expected channel {expected}")


def upload(channel, video_path, title, description, expected_channel_id,
           category="22", made_for_kids=False):
    token = access_token(channel)
    verify_channel(token, channel, expected_channel_id)
    video_path = pathlib.Path(video_path)
    size = video_path.stat().st_size
    body = {
        "snippet": {"title": title[:100], "description": description[:5000], "categoryId": category},
        "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": made_for_kids,
                   "containsSyntheticMedia": True},
    }
    h = {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
         "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)}
    r = requests.post(UPLOAD, params={"uploadType": "resumable", "part": "snippet,status"},
                      json=body, headers=h, timeout=60)
    r.raise_for_status()
    url = r.headers["Location"]
    with video_path.open("rb") as f:
        start = 0
        while start < size:
            chunk = f.read(CHUNK)
            end = start + len(chunk) - 1
            for attempt in range(5):
                response = requests.put(
                    url, data=chunk,
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "video/mp4",
                             "Content-Length": str(len(chunk)), "Content-Range": f"bytes {start}-{end}/{size}"},
                    timeout=180,
                )
                if response.status_code in (200, 201, 308):
                    break
                if response.status_code < 500 and response.status_code != 429:
                    response.raise_for_status()
                if attempt == 4:
                    response.raise_for_status()
                time.sleep(2 ** attempt)
            if response.status_code in (200, 201):
                return response.json()["id"]
            start = end + 1
    raise RuntimeError("Upload ended without a YouTube video ID")
