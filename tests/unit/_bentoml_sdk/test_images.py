from __future__ import annotations

from pathlib import Path

import pytest

from _bentoml_sdk.images import Image
from _bentoml_sdk.images import _absolutize_find_links
from _bentoml_sdk.images import _relocate_find_links


def test_image_system_packages_are_shell_quoted() -> None:
    image = Image(distro="debian")

    image.system_packages("libpq-dev", "package name", "foo$(touch /tmp/pwned)")

    assert image.commands[-1] == (
        "apt-get install -q -y -o Dpkg::Options::=--force-confdef "
        "libpq-dev 'package name' 'foo$(touch /tmp/pwned)'"
    )


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("--find-links wheels", "--find-links ../../src/wheels"),
        ("--find-links ./wheels", "--find-links ../../src/wheels"),
        ("--find-links=wheels/extra", "--find-links ../../src/wheels/extra"),
        ("-f wheels", "--find-links ../../src/wheels"),
        ("--find-links ../wheels", "--find-links ../../wheels"),
        ("--find-links ${WHEELS}", "--find-links ${WHEELS}"),
        ("--find-links ~/wheels", "--find-links ~/wheels"),
        ("--find-links /opt/wheels", "--find-links /opt/wheels"),
        (
            "--find-links https://example.com/simple",
            "--find-links https://example.com/simple",
        ),
        ("--find-links file:///opt/wheels", "--find-links file:///opt/wheels"),
        ("--index-url https://pypi.org/simple", "--index-url https://pypi.org/simple"),
        ("./wheels/pkg-1.0-py3-none-any.whl", "./wheels/pkg-1.0-py3-none-any.whl"),
        ("requests==2.32.0", "requests==2.32.0"),
    ],
)
def test_relocate_find_links(line: str, expected: str) -> None:
    assert _relocate_find_links(f"{line}\n") == f"{expected}\n"


def test_frozen_requirements_find_links_are_relative_to_env_python(tmp_path) -> None:
    bento_fs = tmp_path
    (bento_fs / "src" / "wheels").mkdir(parents=True)
    image = Image(lock_python_packages=False)
    image.python_packages(
        "bentoml @ https://example.com/bentoml-1.0-py3-none-any.whl",
        "--find-links wheels",
        "requests==2.32.0",
    )

    frozen = image._freeze_python_requirements(bento_fs)

    assert "--find-links ../../src/wheels" in frozen.splitlines()
    assert "--find-links wheels" not in frozen.splitlines()
    assert (bento_fs / "env/python/requirements.txt").read_text() == frozen


def test_relocate_find_links_rewrites_only_matching_lines() -> None:
    requirements = (
        "--index-url https://pypi.org/simple\n"
        "--find-links wheels\n"
        "\n"
        "requests==2.32.0\n"
        "-f extra\n"
        "./wheels/pkg-1.0-py3-none-any.whl\n"
    )

    assert _relocate_find_links(requirements) == (
        "--index-url https://pypi.org/simple\n"
        "--find-links ../../src/wheels\n"
        "\n"
        "requests==2.32.0\n"
        "--find-links ../../src/extra\n"
        "./wheels/pkg-1.0-py3-none-any.whl\n"
    )


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("--find-links wheels", "--find-links /bento/src/wheels"),
        ("--find-links ./wheels", "--find-links /bento/src/wheels"),
        ("--find-links ../wheels", "--find-links /bento/wheels"),
        ("--find-links /opt/wheels", "--find-links /opt/wheels"),
        (
            "--find-links https://example.com/simple",
            "--find-links https://example.com/simple",
        ),
        ("--find-links ${WHEELS}", "--find-links ${WHEELS}"),
        ("requests==2.32.0", "requests==2.32.0"),
    ],
)
def test_absolutize_find_links(line: str, expected: str) -> None:
    assert _absolutize_find_links(f"{line}\n", Path("/bento/src")) == f"{expected}\n"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("--find-links /bento/src/wheels", "--find-links ../../src/wheels"),
        ("--find-links /bento/src", "--find-links ../../src"),
        ("--find-links /bento/src/a/../wheels", "--find-links ../../src/wheels"),
        ("--find-links /bento/wheels", "--find-links /bento/wheels"),
        ("--find-links /opt/wheels", "--find-links /opt/wheels"),
    ],
)
def test_relocate_find_links_maps_absolute_paths_under_src(
    line: str, expected: str
) -> None:
    assert _relocate_find_links(f"{line}\n", Path("/bento/src")) == f"{expected}\n"


def test_locked_requirements_compile_with_absolute_find_links(
    tmp_path, monkeypatch
) -> None:
    (tmp_path / "src" / "wheels").mkdir(parents=True)
    compiled_input = []

    def fake_compile(cmd, **kwargs):
        requirements_in = Path(cmd[cmd.index("compile") + 1])
        compiled_input.append(requirements_in.read_text())
        output = next(arg for arg in cmd if arg.startswith("--output-file="))
        # uv emits the find-links path as it was given.
        Path(output.removeprefix("--output-file=")).write_text(
            f"--index-url https://pypi.org/simple\n--find-links {tmp_path / 'src' / 'wheels'}\n"
        )

    monkeypatch.setattr("_bentoml_sdk.images.subprocess.check_call", fake_compile)
    image = Image()
    image.python_packages(
        "bentoml @ https://example.com/bentoml-1.0-py3-none-any.whl",
        "--find-links wheels",
    )

    frozen = image._freeze_python_requirements(tmp_path)

    assert (
        f"--find-links {tmp_path / 'src' / 'wheels'}" in compiled_input[0].splitlines()
    )
    assert "--find-links ../../src/wheels" in frozen.splitlines()
    assert "wheels" in image.build_include_paths
