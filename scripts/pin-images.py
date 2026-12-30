"""Adopt the verified image catalogue from one successful publication run."""

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
PINS = ROOT / "nix/images.json"


def validate(release, repo, revision):
    variants = json.loads((ROOT / "nix/variants.json").read_text())
    if not re.fullmatch("[a-f0-9]{40}", revision) or release["source"] != revision:
        raise ValueError("release source does not match the workflow revision")
    images = release["images"]
    if set(images) != set(variants):
        raise ValueError("expected exactly the variants from nix/variants.json")
    pattern = re.compile(re.escape("ghcr.io/" + repo.lower()) + r"@sha256:[a-f0-9]{64}")
    for variant, refs in images.items():
        if set(refs) != {"index", "aarch64-linux", "x86_64-linux"}:
            raise ValueError(f"incomplete release for {variant}")
        if not all(pattern.fullmatch(ref) for ref in refs.values()) or len(set(refs.values())) != 3:
            raise ValueError(f"invalid repository or digest for {variant}")


def main(run_id):
    repo = subprocess.check_output(["gh", "repo", "view", "--json", "nameWithOwner",
                                    "--jq", ".nameWithOwner"], cwd=ROOT, text=True).strip()
    run = json.loads(subprocess.check_output(
        ["gh", "api", f"repos/{repo}/actions/runs/{run_id}"], cwd=ROOT))
    if run["path"] != ".github/workflows/images.yml" or run["head_repository"]["full_name"] != repo:
        sys.exit("expected a Publish images run from this repository")
    if run["conclusion"] != "success":
        sys.exit(f"publication {run_id} is {run['conclusion'] or run['status']}.  Pins unchanged.")
    with tempfile.TemporaryDirectory() as folder:
        subprocess.run(["gh", "run", "download", run_id, "--repo", repo, "--name", "image-release",
                        "--dir", folder], check=True)
        release = json.loads(Path(folder, "images.json").read_text())
        validate(release, repo, run["head_sha"])
    relative = str(PINS.relative_to(ROOT))
    if subprocess.check_output(["git", "status", "--porcelain", "--", relative], cwd=ROOT):
        sys.exit(f"{relative} has local changes.  Pins unchanged.")
    PINS.write_text(json.dumps(release, indent=2) + "\n")
    # Flakes see a new file only once Git knows about it.
    subprocess.run(["git", "add", "--intent-to-add", "--", relative], cwd=ROOT, check=True)
    print(f"Updated {relative} from {release['source']}.  Review the diff before committing.")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1].isdecimal():
        sys.exit("usage: python3 scripts/pin-images.py RUN_ID")
    main(sys.argv[1])
