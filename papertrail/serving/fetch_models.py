"""Download the two ONNX models the serving path needs, and check that they are the right files.

    python -m papertrail.serving.fetch_models

The Vercel build runs this once (pyproject.toml, [tool.vercel.scripts]); the files then ship
inside the function, and nothing is downloaded while serving. Run it on a laptop to try the
serving path locally. The files (181 MB) are git-ignored.

Each file comes from the model's own Hugging Face repository at one pinned commit, and its
SHA-256 must match the value below, so a changed or tampered file stops the build. A file that
is already there and matches is not downloaded again.

Only the standard library is used: the build must not depend on anything this fetches for.
"""

import hashlib
import os
import sys
import urllib.request
from pathlib import Path

from papertrail import config

# repository, commit, and for each file: path in the repository, name here, SHA-256, size in bytes
MODELS = {
    "embed": (
        config.EMBEDDING_MODEL,
        "1110a243fdf4706b3f48f1d95db1a4f5529b4d41",
        [
            ("onnx/model.onnx", "model.onnx", "6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452", 90_405_214),
            ("tokenizer.json", "tokenizer.json", "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037", 466_247),
        ],
    ),
    "rerank": (
        config.RERANK_MODEL,
        "233902d25c440f23af6f7d6e94d2946bac0bee0a",
        [
            ("onnx/model.onnx", "model.onnx", "5d3e70fd0c9ff14b9b5169a51e957b7a9c74897afd0a35ce4bd318150c1d4d4a", 91_011_230),
            ("tokenizer.json", "tokenizer.json", "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66", 711_396),
        ],
    ),
}
HOST = "https://huggingface.co"
CHUNK = 1 << 20


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def download(url: str, target: Path, expected_sha: str, expected_size: int, opener=urllib.request.urlopen) -> None:
    """Fetch `url` to `target`, or raise if what arrived isn't the expected file.

    Written to a temporary name and renamed only after the checksum matches, so a failed or
    wrong download never sits where the server would load it.
    """
    partial = target.with_name(target.name + ".part")
    digest = hashlib.sha256()
    size = 0
    request = urllib.request.Request(url, headers={"User-Agent": "papertrail-build"})
    try:
        with opener(request, timeout=60) as response, partial.open("wb") as out:
            while chunk := response.read(CHUNK):
                size += len(chunk)
                if size > expected_size:
                    raise ValueError(f"{url} is larger than the expected {expected_size} bytes")
                digest.update(chunk)
                out.write(chunk)
        if size != expected_size or digest.hexdigest() != expected_sha:
            raise ValueError(f"{url} is not the expected file (SHA-256 {digest.hexdigest()}, {size} bytes)")
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)


def fetch(models_dir: Path | None = None, opener=urllib.request.urlopen) -> None:
    models_dir = models_dir or config.SERVING_MODELS_DIR
    for folder, (repository, commit, files) in MODELS.items():
        (models_dir / folder).mkdir(parents=True, exist_ok=True)
        for remote, local, expected_sha, expected_size in files:
            target = models_dir / folder / local
            if target.is_file() and target.stat().st_size == expected_size and sha256(target) == expected_sha:
                print(f"ok        {folder}/{local}")
                continue
            url = f"{HOST}/{repository}/resolve/{commit}/{remote}"
            print(f"fetching  {folder}/{local}  ({expected_size / 1e6:.1f} MB)")
            download(url, target, expected_sha, expected_size, opener)
    print(f"Models ready in {models_dir}")


if __name__ == "__main__":
    try:
        fetch()
    except Exception as error:  # the build log should say what went wrong, not show a traceback
        print(f"Could not fetch the models: {error}", file=sys.stderr)
        raise SystemExit(1) from error
