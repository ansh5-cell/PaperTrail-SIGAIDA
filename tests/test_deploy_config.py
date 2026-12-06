"""The deploy's configuration files, checked against the code they have to agree with.

vercel.json, pyproject.toml and .vercelignore are only read by Vercel, so a mistake in one shows
up as a broken or oversized deploy. These tests catch the mistakes that can be caught here.
"""

import json
import re
import tomllib
from importlib import metadata

import pytest

from papertrail import api, config

VERCEL = json.loads((config.ROOT / "vercel.json").read_text())
PYPROJECT = tomllib.loads((config.ROOT / "pyproject.toml").read_text())
IGNORE = (config.ROOT / ".vercelignore").read_text().splitlines()
DEPLOYED = dict(requirement.split("==") for requirement in PYPROJECT["project"]["dependencies"])
ENTRY_MODULE, ENTRY_NAME = PYPROJECT["tool"]["vercel"]["entrypoint"].split(":")
ENTRY_FILE = ENTRY_MODULE.replace(".", "/") + ".py"


def test_the_entrypoint_is_the_app():
    assert (ENTRY_MODULE, ENTRY_NAME) == ("papertrail.api", "app")
    assert getattr(api, ENTRY_NAME) is api.app
    assert (config.ROOT / ENTRY_FILE).is_file()
    assert list(VERCEL["functions"]) == [ENTRY_FILE]  # the function settings are keyed by that file


def test_the_function_outlives_a_provider_call_with_room_to_spare():
    """A provider gets 120 seconds, once. The function must still be alive to report the timeout."""
    max_duration = VERCEL["functions"][ENTRY_FILE]["maxDuration"]
    assert config.PROVIDER_MAX_RETRIES == 0
    assert max_duration - config.PROVIDER_TIMEOUT_SECONDS >= 30
    assert max_duration <= 300  # the most a Hobby function may run
    assert "memory" not in VERCEL["functions"][ENTRY_FILE]  # not configurable on Hobby; a dashboard setting elsewhere


def test_vercel_sends_the_same_security_headers_as_the_app():
    """Replies that never reach the app (the firewall's 429, a platform error) get them from vercel.json."""
    (rule,) = VERCEL["headers"]
    assert rule["source"] == "/(.*)"
    assert {header["key"]: header["value"] for header in rule["headers"]} == api.SECURITY_HEADERS
    # The page's CSP holds a hash of the page, so only the app can send it. Vercel must not send a second one.
    assert "content-security-policy" not in json.dumps(VERCEL).lower()


def test_the_page_is_served_by_the_app_not_as_a_static_file():
    """A file in public/ would be served by the CDN without the CSP or any other header from the app."""
    assert not (config.ROOT / "public").exists()
    assert not any(type(route).__name__ == "Mount" for route in api.app.routes)


def test_the_deploy_pins_the_versions_the_tests_ran_with():
    for name, version in DEPLOYED.items():
        assert metadata.version(name) == version, f"{name}: pyproject.toml pins {version}, the tested install has {metadata.version(name)}"
    pinned_locally = dict(
        line.strip().split("==") for line in (config.ROOT / "requirements.txt").read_text().splitlines() if re.match(r"^[A-Za-z0-9_.\-]+==", line)
    )
    for name in DEPLOYED.keys() & pinned_locally.keys():
        assert DEPLOYED[name] == pinned_locally[name]


def test_the_deploy_installs_nothing_heavy():
    heavy = {"torch", "sentence-transformers", "transformers", "chromadb", "pymupdf", "uvicorn", "pytest"}
    assert not heavy & {name.lower() for name in DEPLOYED}
    assert PYPROJECT["project"]["requires-python"] == ">=3.12"
    assert PYPROJECT["tool"]["vercel"]["scripts"]["build"] == "python -m papertrail.serving.fetch_models"


def test_only_the_app_and_the_index_are_uploaded():
    """The ignore file starts by leaving everything out, so a new file is private until it is named."""
    rules = [line.strip() for line in IGNORE if line.strip() and not line.startswith("#")]
    assert rules[0] == "/*"
    assert sorted(rule for rule in rules if rule.startswith("!")) == ["!/papertrail", "!/pyproject.toml", "!/serving", "!/vercel.json"]
    assert "/serving/models" in rules  # 181 MB, fetched during the build instead
    # requirements.txt would make Vercel install torch; .env holds the keys
    for private in (".env", "requirements.txt", "data", "tests", ".venv", ".git"):
        assert (config.ROOT / private).exists() or private in (".env", "data", ".venv")
        assert f"!/{private}" not in rules


@pytest.mark.parametrize("name", ["index.py", "models.py", "fetch_models.py", "__init__.py"])
def test_what_the_deploy_runs_imports_nothing_that_is_not_deployed(name):
    """A top-level import of torch or chromadb in these files would crash the function on its first request."""
    source = (config.ROOT / "papertrail" / "serving" / name).read_text()
    top_level = re.findall(r"^(?:import|from) ([A-Za-z0-9_]+)", source, re.MULTILINE)
    assert not {"torch", "sentence_transformers", "transformers", "chromadb", "huggingface_hub", "fitz"} & set(top_level)


def test_the_exported_index_is_committed_and_the_models_are_not():
    ignored = (config.ROOT / ".gitignore").read_text().split()
    assert "serving/models/" in ignored and "data/" in ignored and ".env" in ignored
    assert not any(rule.startswith("serving/index") or rule == "serving/" for rule in ignored)
    manifest = json.loads((config.SERVING_INDEX_DIR / "manifest.json").read_text())
    assert manifest["embedding_model"] == config.EMBEDDING_MODEL and manifest["section"] == "abstract"
    assert manifest["collections"][config.COLLECTION_NAME]["chunks"] > 0
    for name in manifest["collections"]:
        assert (config.SERVING_INDEX_DIR / f"{name}.npy").is_file() and (config.SERVING_INDEX_DIR / f"{name}.json").is_file()
