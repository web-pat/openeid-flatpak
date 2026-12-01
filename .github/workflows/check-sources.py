"""Read-only release check for the manifest's GitHub archive sources."""

import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.request import urlopen

import yaml


def jq(document, query, *args):
    return subprocess.check_output(
        ["jq", "-er", *args, query], input=json.dumps(document), text=True
    ).strip()


def sources(path):
    module = yaml.safe_load(path.read_text())
    for submodule in module.get("modules", []):
        if isinstance(submodule, str):
            yield from sources(path.parent / submodule)
        else:
            yield from submodule.get("sources", [])
    yield from module.get("sources", [])


def check(source):
    checker = source["x-checker-data"]
    api = checker["url"]
    if not re.fullmatch(r"https://api\.github\.com/repos/[\w.-]+/[\w.-]+/releases/latest", api):
        raise ValueError(f"Not a GitHub stable release endpoint: {api}")
    with urlopen(api, timeout=30) as response:
        release = json.load(response)
    version = jq(release, checker["version-query"])
    url = jq(release, checker["url-query"], "--arg", "version", version)
    if url != source["url"]:
        print(f"Review update: pinned {source['url']}; latest {url}", flush=True)
        return False
    # GitHub publishes digests for uploaded assets, not automatic tag archives.
    # For the latter, flatpak-builder verifies the manifest's SHA256 at build time.
    if checker.get("is-main-source"):
        asset, = (a for a in release["assets"] if a["browser_download_url"] == url)
        if asset.get("digest") != "sha256:" + source["sha256"]:
            print(f"Review {url}: published digest does not match the manifest", flush=True)
            return False
    print(f"Current: {url}", flush=True)
    return True


if __name__ == "__main__":
    results = [check(s) for s in sources(Path(sys.argv[1])) if s["type"] == "archive"]
    sys.exit(0 if results and all(results) else 1)
