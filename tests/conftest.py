import shutil
import tempfile
from pathlib import Path

import pytest
from helpers import git_home, remote, run

__all__ = ["git_home", "remote", "run"]

_OWN_BASETEMP = pytest.StashKey[Path]()


def pytest_configure(config: pytest.Config) -> None:
    """Give this run a temporary folder no other run deletes.

    With ``tmp_path_retention_policy = "none"`` pytest keeps none of the numbered ``pytest-N`` folders
    it shares between runs, so a run that starts deletes the folder of one still going: its module
    fixtures (a built site) vanish mid-run. A folder of the run's own, removed when it ends, keeps
    the policy's no-leftovers and lets runs overlap. xdist workers are given theirs by the controller.
    """
    if config.option.basetemp is None and not hasattr(config, "workerinput"):
        own = Path(tempfile.mkdtemp(prefix="lantern-tests-"))
        config.option.basetemp = own
        config.stash[_OWN_BASETEMP] = own


def pytest_unconfigure(config: pytest.Config) -> None:
    """Remove the folder ``pytest_configure`` made, if it made one."""
    own = config.stash.get(_OWN_BASETEMP, None)
    if own is not None:
        shutil.rmtree(own, ignore_errors=True)
