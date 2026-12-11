#!/usr/bin/env python3
import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen


CDN = "https://sprocket-public-datasets.nyc3.cdn.digitaloceanspaces.com/datasets/"
URL = re.compile(re.escape(CDN) + r"([A-Za-z0-9_.-]+\.parquet)")
FILENAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\.parquet\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
TIMEOUT = 600


def verify_sources(payload, sources, destination):
    manifest = payload.get("dataset_freshness")
    if manifest is None:
        print("No dataset freshness manifest supplied; using existing sources", flush=True)
        return
    if not isinstance(manifest, dict) or manifest.get("version") != 1:
        raise ValueError("Invalid dataset freshness manifest version")
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError("Dataset freshness manifest contains no files")
    for name, digest in files.items():
        if not isinstance(name, str) or not FILENAME.fullmatch(name):
            raise ValueError(f"Invalid dataset filename: {name!r}")
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise ValueError(f"Invalid dataset hash: {name}")

    sources = Path(sources)
    queries = {}
    required = set()
    for path in sources.rglob("*.sql"):
        text = path.read_text()
        names = URL.findall(text)
        if text.count(CDN) != len(names):
            raise ValueError(f"Unrecognized dataset CDN URL in {path}")
        if names:
            queries[path] = text
            required.update(names)
    if not required:
        raise ValueError("No dataset CDN sources found")
    missing = required - files.keys()
    if missing:
        raise ValueError(f"Missing generated datasets in manifest: {', '.join(sorted(missing))}")

    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + TIMEOUT
    pending = set(required)
    while pending:
        for name in sorted(pending.copy()):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Dataset freshness check timed out: {', '.join(sorted(pending))}")
            try:
                with tempfile.TemporaryFile(dir=destination) as temp:
                    digest = hashlib.sha256()
                    with urlopen(CDN + name, timeout=min(20, remaining)) as response:
                        while True:
                            chunk = response.read(1024 * 1024)
                            if not chunk:
                                break
                            if time.monotonic() >= deadline:
                                raise TimeoutError("Dataset download exceeded the freshness deadline")
                            digest.update(chunk)
                            temp.write(chunk)
                    if digest.hexdigest() != files[name]:
                        print(f"{name}: CDN content is not current; retrying", flush=True)
                        continue
                    temp.seek(0)
                    with (destination / name).open("wb") as target:
                        while True:
                            chunk = temp.read(1024 * 1024)
                            if not chunk:
                                break
                            target.write(chunk)
            except HTTPError as error:
                if error.code not in (404, 429, 500, 502, 503, 504):
                    raise
                print(f"{name}: CDN returned HTTP {error.code}; retrying", flush=True)
                continue
            except (URLError, TimeoutError, ConnectionError) as error:
                print(f"{name}: CDN request failed: {error}; retrying", flush=True)
                continue
            pending.remove(name)
            print(f"{name}: verified", flush=True)
        if pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Dataset freshness check timed out: {', '.join(sorted(pending))}")
            time.sleep(min(15, remaining))

    for path, text in queries.items():
        path.write_text(URL.sub(lambda match: str(destination / match.group(1)), text))
    print(f"Verified {len(required)} datasets; Evidence will use the downloaded files", flush=True)


if __name__ == "__main__":
    payload = json.loads(os.environ.get("DATASET_BUILD_PAYLOAD", "{}") or "{}")
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise ValueError("Invalid dataset-build payload")
    verify_sources(payload, Path("sources"), tempfile.mkdtemp(prefix="evidence-datasets-"))
