"""Tests for the forge interface (lantern.forge.base)."""

import pytest

from lantern.forge import base


@pytest.mark.parametrize("name", [name for name in dir(base) if name.endswith("Error")])
def test_every_forge_error_is_a_forge_error(name: str) -> None:
    assert issubclass(getattr(base, name), base.ForgeError)  # so one except catches whatever a forge raises
