import hashlib
import json
from pathlib import Path
import re
import subprocess


def release_id():
    result = subprocess.run(
        ["gh", "api", "repos/{owner}/{repo}/releases/tags/files", "--jq", ".id"],
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        return result.stdout.strip()
    if not result.stderr.strip().endswith("(HTTP 404)"):
        raise SystemExit(result.stderr.strip())
    return subprocess.check_output(
        ["gh", "api", "repos/{owner}/{repo}/releases", "-f", "tag_name=files",
         "-f", "name=files", "--jq", ".id"],
        text=True,
    ).strip()


def sha256(stream):
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def asset_digest(path, asset):
    remote_digest = asset.get("digest")
    if not remote_digest:
        command = ["gh", "release", "download", "files", "--pattern", path.name, "--output", "-"]
        with subprocess.Popen(command, stdout=subprocess.PIPE) as download:
            remote_digest = sha256(download.stdout)
            if download.wait() != 0:
                raise SystemExit(f"Could not read release asset {path.name} to verify its digest")
        asset["digest"] = remote_digest
    return remote_digest


def matches(path, asset):
    if asset["state"] != "uploaded" or asset["size"] != path.stat().st_size:
        return False

    with path.open("rb") as stream:
        local_digest = sha256(stream)
    return local_digest == asset_digest(path, asset)


def overlay_files(data):
    """Return path -> file metadata only for recognized www overlay envelopes."""
    try:
        manifest = json.loads(json.loads(data)["manifest"])
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(manifest, dict) or manifest.get("format") != "miniksp-www-overlay":
        return None
    if manifest.get("version") != 1 or not isinstance(manifest.get("files"), dict):
        raise SystemExit("Unrecognized www overlay version or file list")
    return manifest["files"]


def release_paths(paths, assets):
    """Skip retired web files only. Never delete from the release or alter public/."""
    manifests = []
    required = set()
    for path in paths:
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest()[:32] == path.name:
            continue
        # Mutable manifests have stable names, unlike content-addressed payloads.
        manifests.append(path)
        files = overlay_files(data)
        if files is not None:
            required.update(item["sha256"][:32] for item in files.values())

    if not manifests:
        return paths
    if subprocess.check_output(["git", "rev-parse", "--is-shallow-repository"]).strip() != b"false":
        raise SystemExit("Release sync requires full manifest history (fetch-depth: 0)")

    # An interrupted publish can leave the release one or more versions behind.
    # Retain its dependencies as well until the new manifests are uploaded.
    published = {asset_digest(p, assets[p.name]) for p in manifests if p.name in assets}
    web = set()
    history = subprocess.check_output(
        ["git", "rev-list", "--objects", "HEAD", "--", *map(str, manifests)], text=True
    )
    names = {str(p) for p in manifests}
    for row in history.splitlines():
        oid, _, name = row.partition(" ")
        if name not in names:
            continue
        data = subprocess.check_output(["git", "cat-file", "blob", oid])
        files = overlay_files(data)
        if files is None:
            continue
        live = ("sha256:" + hashlib.sha256(data).hexdigest()) in published
        for path, item in files.items():
            key = item["sha256"][:32]
            if live or not path.endswith((".js", ".css", ".html")):
                required.add(key)
            else:
                web.add(key)

    # A rollback automatically brings back any files it references. Keep unknown
    # files and packs by default, even when no current overlay mentions them.
    retired = web - required
    payloads = [p for p in paths if str(p) not in names and p.name not in retired]
    print(f"Skipping {len(paths) - len(payloads) - len(manifests)} archived web files")
    return payloads + manifests


def main():
    paths = sorted(path for path in Path("public").iterdir()
                   if re.fullmatch(r"[0-9a-f]{32}", path.name) and path.is_file())
    if not paths:
        print("No release files to sync")
        return

    endpoint = f"repos/{{owner}}/{{repo}}/releases/{release_id()}/assets?per_page=100"
    pages = json.loads(subprocess.check_output(["gh", "api", "--paginate", "--slurp", endpoint]))
    assets = {asset["name"]: asset for page in pages for asset in page}
    paths = release_paths(paths, assets)
    total = len(set(assets) | {path.name for path in paths})
    if total > 1000:
        raise SystemExit(f"Release needs {total} slots (limit 1000); review archived assets before syncing")
    unchanged = 0
    uploaded = 0
    replaced = 0
    for path in paths:
        asset = assets.get(path.name)
        if asset is not None and matches(path, asset):
            unchanged += 1
            continue

        command = ["gh", "release", "upload", "files", str(path)]
        if asset is None:
            print(f"Uploading {path.name}", flush=True)
        else:
            print(f"Replacing {path.name}", flush=True)
            command.append("--clobber")
        subprocess.run(command, check=True)
        if asset is None:
            uploaded += 1
        else:
            replaced += 1

    print(f"Release assets synced: {unchanged} unchanged, {uploaded} uploaded, {replaced} replaced")


if __name__ == "__main__":
    main()
