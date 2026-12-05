import json
import os
import time
import requests
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

UPLOADED_FILE = "uploaded.json"
GRAPH_URL = "https://graph.facebook.com/v25.0"

def get_drive_service():
    creds = Credentials(
        token=None,
        refresh_token=os.environ["GOOGLE_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ["GOOGLE_CLIENT_ID"],
        client_secret=os.environ["GOOGLE_CLIENT_SECRET"],
    )
    return build("drive", "v3", credentials=creds)

def list_videos_recursive(service, folder_id, visited=None):
    if visited is None:
        visited = set()
    if folder_id in visited:
        return []
    visited.add(folder_id)

    videos = []
    page_token = None
    while True:
        res = service.files().list(
            q=f"'{folder_id}' in parents and trashed = false",
            fields="nextPageToken, files(id, name, mimeType, shortcutDetails)",
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
            pageToken=page_token,
        ).execute()

        for f in res.get("files", []):
            mime = f.get("mimeType", "")
            if mime == "application/vnd.google-apps.shortcut":
                target_id = f.get("shortcutDetails", {}).get("targetId")
                target_mime = f.get("shortcutDetails", {}).get("targetMimeType", "")
                if target_mime == "application/vnd.google-apps.folder" and target_id:
                    videos.extend(list_videos_recursive(service, target_id, visited))
                elif target_mime.startswith("video/") and target_id:
                    videos.append({"id": target_id, "name": f["name"]})
            elif mime == "application/vnd.google-apps.folder":
                videos.extend(list_videos_recursive(service, f["id"], visited))
            elif mime.startswith("video/"):
                videos.append({"id": f["id"], "name": f["name"]})

        page_token = res.get("nextPageToken")
        if not page_token:
            break
    return videos


def generate_ai_caption(video_url, fallback_caption):
    import base64
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return fallback_caption
    try:
        r = requests.get(video_url, timeout=90)
        r.raise_for_status()
        if len(r.content) > 18 * 1024 * 1024:
            return fallback_caption
        b64 = base64.b64encode(r.content).decode("utf-8")
        prompt = (
            "Watch this short video carefully and write a funny, engaging Hinglish Instagram Reel "
            "caption (2-3 short lines with emojis) followed by 8-10 relevant hashtags. "
            "Return ONLY the final caption text."
        )
        res = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}",
            json={"contents": [{"parts": [
                {"inline_data": {"mime_type": "video/mp4", "data": b64}},
                {"text": prompt}
            ]}]},
            timeout=90
        )
        res.raise_for_status()
        text = res.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
        return text or fallback_caption
    except Exception as e:
        print(f"AI caption fallback: {e}")
        return fallback_caption

def upload_reel(ig_user_id, access_token, video_url, caption):
    create_res = requests.post(
        f"{GRAPH_URL}/{ig_user_id}/media",
        data={
            "media_type": "REELS",
            "video_url": video_url,
            "caption": caption,
            "share_to_feed": "true",
            "access_token": access_token,
        },
        timeout=60,
    ).json()

    if "id" not in create_res:
        raise RuntimeError(f"Container creation failed: {create_res}")

    creation_id = create_res["id"]
    print(f"Created container: {creation_id}")

    for _ in range(30):
        time.sleep(10)
        status_res = requests.get(
            f"{GRAPH_URL}/{creation_id}",
            params={"fields": "status_code", "access_token": access_token},
            timeout=30,
        ).json()
        status = status_res.get("status_code")
        print(f"Container status: {status}")
        if status == "FINISHED":
            break
        if status in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Processing failed: {status_res}")
    else:
        raise TimeoutError("Timed out waiting for Instagram video processing.")

    pub_res = requests.post(
        f"{GRAPH_URL}/{ig_user_id}/media_publish",
        data={"creation_id": creation_id, "access_token": access_token},
        timeout=60,
    ).json()

    if "id" not in pub_res:
        raise RuntimeError(f"Publish failed: {pub_res}")

    print(f"Published Reel ID: {pub_res['id']}")

def main():
    with open(UPLOADED_FILE, "r") as f:
        uploaded = json.load(f)

    service = get_drive_service()
    folder_id = os.environ["DRIVE_FOLDER_ID"]
    videos = list_videos_recursive(service, folder_id)

    next_video = next((v for v in videos if v["id"] not in uploaded), None)
    if not next_video:
        print("No new videos found to upload.")
        return

    file_id = next_video["id"]
    title = os.path.splitext(next_video["name"])[0]
    video_url = f"https://drive.google.com/uc?export=download&id={file_id}"
    caption = generate_ai_caption(video_url, f"{title} #reels #shorts")

    print(f"Uploading to Instagram: {next_video['name']} ({file_id})")
    upload_reel(
        os.environ["IG_USER_ID"],
        os.environ["IG_ACCESS_TOKEN"],
        video_url,
        caption,
    )

    uploaded.append(file_id)
    with open(UPLOADED_FILE, "w") as f:
        json.dump(uploaded, f, indent=2)

if __name__ == "__main__":
    main()
