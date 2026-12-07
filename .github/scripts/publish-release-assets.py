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


def matches(path, asset):
    if asset["state"] != "uploaded" or asset["size"] != path.stat().st_size:
        return False

    with path.open("rb") as stream:
        local_digest = sha256(stream)
    remote_digest = asset.get("digest")
    if not remote_digest:
        command = ["gh", "release", "download", "files", "--pattern", path.name, "--output", "-"]
        with subprocess.Popen(command, stdout=subprocess.PIPE) as download:
            remote_digest = sha256(download.stdout)
            if download.wait() != 0:
                raise SystemExit(f"Could not read release asset {path.name} to verify its digest")
    return local_digest == remote_digest


def main():
    paths = sorted(path for path in Path("public").iterdir()
                   if re.fullmatch(r"[0-9a-f]{32}", path.name) and path.is_file())
    if not paths:
        print("No release files to sync")
        return

    endpoint = f"repos/{{owner}}/{{repo}}/releases/{release_id()}/assets?per_page=100"
    pages = json.loads(subprocess.check_output(["gh", "api", "--paginate", "--slurp", endpoint]))
    assets = {asset["name"]: asset for page in pages for asset in page}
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
