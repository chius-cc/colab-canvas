"""Tests for scripts/deploy.sh .env value parsing."""

from __future__ import annotations

import subprocess
from pathlib import Path

from tests.conftest import REPO_ROOT

DEPLOY_SCRIPT = REPO_ROOT / "scripts" / "deploy.sh"


def _awk_after_first_equals(env_file: Path, key: str) -> str:
    result = subprocess.run(
        [
            "awk",
            f"/^{key}=/{{print substr($0, index($0, \"=\") + 1); exit}}",
            str(env_file),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.rstrip("\n")


def test_deploy_script_slices_env_values_after_first_equals() -> None:
    text = DEPLOY_SCRIPT.read_text(encoding="utf-8")
    assert 'substr($0, index($0, "=") + 1)' in text
    assert "index($0,$2)" not in text
    assert text.count('substr($0, index($0, "=") + 1)') >= 2


def test_deploy_env_parser_keeps_equals_in_secret_and_data_dir(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    secret = "A=xyz=keep-this-secret-value-32b"
    data_dir = "C=/tmp/canvas-data=keep"
    env_file.write_text(
        f"CANVAS_SECRET_KEY={secret}\nCANVAS_DATA_DIR={data_dir}\n",
        encoding="utf-8",
    )

    assert _awk_after_first_equals(env_file, "CANVAS_SECRET_KEY") == secret
    assert _awk_after_first_equals(env_file, "CANVAS_DATA_DIR") == data_dir

    # The previous index($0, $2) form truncates when $2 is a substring of the key.
    broken = subprocess.run(
        [
            "awk",
            "-F=",
            "/^CANVAS_SECRET_KEY=/{print substr($0, index($0,$2)); exit}",
            str(env_file),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert broken.stdout.rstrip("\n") != secret
