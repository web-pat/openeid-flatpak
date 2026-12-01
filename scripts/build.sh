#!/usr/bin/env bash
# Build without installing an app, adding remotes or changing host permissions.
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
if (($#)); then
    echo "Usage: scripts/build.sh (requires Flatpak, KDE Platform/SDK 6.11 and flatpak-builder)" >&2
    [[ $1 == --help && $# == 1 ]] && exit 0
    exit 2
fi
id=eu.webeid.WebEid
if command -v flatpak-builder >/dev/null; then
    builder=(flatpak-builder)
elif flatpak info org.flatpak.Builder >/dev/null 2>&1; then
    builder=(flatpak run org.flatpak.Builder)
else
    echo "Install flatpak-builder or org.flatpak.Builder before building." >&2
    exit 1
fi
"${builder[@]}" --user --force-clean --default-branch=stable --repo=repo \
    build-dir "manifests/$id.yml"
mkdir -p dist
flatpak build-bundle --runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo \
    repo "dist/$id.flatpak" "$id" stable
(cd dist && sha256sum "$id.flatpak" > "$id.flatpak.sha256" && sha256sum -c "$id.flatpak.sha256")
