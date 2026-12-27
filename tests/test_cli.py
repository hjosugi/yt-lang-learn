import pytest

from ytll.cli import build_parser, parse_time, service_units


def test_backup_is_only_scheduled_when_asked():
    assert set(service_units(False)) == {"ytll.service"}
    units = service_units(True)
    assert set(units) == {"ytll.service", "ytll-backup.service", "ytll-backup.timer"}
    assert "-m ytll backup" in units["ytll-backup.service"] and "{" not in "".join(units.values())


def test_service_can_find_the_review_cli(monkeypatch):
    monkeypatch.setattr("ytll.cli.shutil.which", lambda tool: "/opt/review/muse" if tool == "muse" else None)
    assert "/opt/review" in service_units(False)["ytll.service"]


def test_times():
    assert [parse_time(t) for t in ("90", "12:30", "1:00:00.5")] == [90_000, 750_000, 3_600_500]
    with pytest.raises(SystemExit):
        build_parser().parse_args(["video", "x", "--from", "soon"])
