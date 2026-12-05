from lantern.cli import main


def test_main_reports_nothing_built() -> None:
    assert main([]) == 1
