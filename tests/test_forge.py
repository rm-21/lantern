"""Tests for the forge interface (lantern.forge.base)."""

import pytest

from lantern.forge import base


@pytest.mark.parametrize("name", [name for name in dir(base) if name.endswith("Error")])
def test_every_forge_error_is_a_forge_error(name: str) -> None:
    assert issubclass(getattr(base, name), base.ForgeError)  # so one except catches whatever a forge raises


@pytest.mark.parametrize(
    ("closure", "said"),
    [
        (base.Closure(how="done"), "done"),
        (base.Closure(how="resolved", commit="abc1234def"), "updated in abc1234"),
        (base.Closure(how="resolved", note="no change needed"), "resolved: no change needed"),
        (base.Closure(how="resolved", note=""), "resolved"),  # a close comment emptied on GitHub, as the page says it
    ],
)
def test_a_closure_says_how_it_closed(closure: base.Closure, said: str) -> None:
    assert closure.said == said
