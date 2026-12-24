"""Download and unpack the Vosk speech model used by the mic button.

Runs inside the Docker build, so it retries a slow or refused download instead
of failing the build on the first attempt.

Usage: python scripts/fetch_model.py [target_dir]
"""

from __future__ import annotations

import pathlib
import shutil
import sys
import time
import urllib.request
import zipfile

URL = "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"
MODEL_DIR_NAME = "vosk-model-small-en-us-0.15"
ATTEMPTS = 3
TIMEOUT_SECONDS = 120
CHUNK = 1 << 20


def download(url: str, dest: pathlib.Path) -> None:
    """Copy the zip to dest. Reads in chunks so the socket timeout applies per chunk."""
    with urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS) as response, dest.open("wb") as out:
        total = int(response.headers.get("Content-Length") or 0)
        seen = 0
        while True:
            chunk = response.read(CHUNK)
            if not chunk:
                break
            out.write(chunk)
            seen += len(chunk)
            if total:
                print(f"  {seen * 100 // total}% ({seen // (1 << 20)} MB of {total // (1 << 20)} MB)", flush=True)
    if seen == 0:
        raise RuntimeError("empty download")
    if total and seen != total:
        raise RuntimeError(f"short download: {seen} of {total} bytes")


def main() -> int:
    target = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "models")
    model_path = target / MODEL_DIR_NAME
    if model_path.is_dir() and any(model_path.iterdir()):
        print(f"Speech model already present at {model_path}", flush=True)
        return 0

    target.mkdir(parents=True, exist_ok=True)
    zip_path = target / "vosk-model.zip"
    for attempt in range(1, ATTEMPTS + 1):
        try:
            print(f"Downloading speech model (attempt {attempt}/{ATTEMPTS})", flush=True)
            download(URL, zip_path)
            with zipfile.ZipFile(zip_path) as archive:
                bad = archive.testzip()
                if bad:
                    raise RuntimeError(f"corrupt file in zip: {bad}")
                archive.extractall(target)
            zip_path.unlink()
            print(f"Speech model ready at {model_path}", flush=True)
            return 0
        except Exception as exc:  # noqa: BLE001 - any failure means "try again"
            print(f"Attempt {attempt} failed: {exc}", file=sys.stderr, flush=True)
            zip_path.unlink(missing_ok=True)
            if attempt < ATTEMPTS:
                time.sleep(5 * attempt)

    print(f"Could not download the speech model after {ATTEMPTS} attempts", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
