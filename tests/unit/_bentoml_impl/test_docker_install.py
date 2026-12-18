from __future__ import annotations

from _bentoml_impl.docker import generate_dockerfile
from bentoml._internal.bento.bento import ImageInfo


def test_requirements_are_installed_from_stdin(tmp_path) -> None:
    dockerfile = generate_dockerfile(
        ImageInfo(python_version="3.12", python_requirements="--find-links wheels\n"),
        tmp_path,
    )

    # uv resolves a relative --find-links in a requirements file against the file's
    # directory (env/python). Reading from stdin resolves it against the install root
    # (src), where the bento keeps its wheels.
    assert (
        "uv --directory $INSTALL_ROOT pip install -r - < "
        "$BENTO_PATH/env/python/requirements.txt"
    ) in dockerfile
