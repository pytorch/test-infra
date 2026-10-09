import sys
from datetime import datetime

import pytest  # type: ignore[import-not-found]
from pytorch_pkg_helpers import version
from pytorch_pkg_helpers.__main__ import main
from pytorch_pkg_helpers.version import get_version_variables


DATE_STR = datetime.today().strftime("%Y%m%d")


@pytest.mark.parametrize(
    "platform,channel,gpu_arch_version,expected",
    [
        ("linux", "nightly", "cpu", f"0.12.1.dev{DATE_STR}+cpu"),
        ("linux", "test", "cpu", "0.12.1+cpu"),
        ("linux", "nightly", "cu116", f"0.12.1.dev{DATE_STR}+cu116"),
        ("linux", "test", "cu116", "0.12.1+cu116"),
        ("linux", "nightly", "rocm5.4.1", f"0.12.1.dev{DATE_STR}+rocm5.4.1"),
        ("linux", "test", "rocm5.4.1", "0.12.1+rocm5.4.1"),
        ("win32", "nightly", "cpu", f"0.12.1.dev{DATE_STR}+cpu"),
        ("win32", "test", "cpu", "0.12.1+cpu"),
        ("win32", "nightly", "cu116", f"0.12.1.dev{DATE_STR}+cu116"),
        ("win32", "test", "cu116", "0.12.1+cu116"),
        ("darwin", "nightly", "cpu", f"0.12.1.dev{DATE_STR}"),
        ("darwin", "test", "cpu", "0.12.1"),
    ],
)
def test_get_version_variables_wheel(platform, channel, gpu_arch_version, expected):
    assert get_version_variables(
        package_type="wheel",
        channel=channel,
        gpu_arch_version=gpu_arch_version,
        base_build_version="0.12.1",
        platform=platform,
    ) == [f"export BUILD_VERSION='{expected}'"]


class FrozenDatetime(datetime):
    """Already October 9 in UTC, still October 8 on the local clock."""

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 10, 9, 0, 30, tzinfo=tz) if tz else cls(2026, 10, 8, 17, 30)


@pytest.fixture
def frozen_clock(monkeypatch):
    monkeypatch.setattr(version, "datetime", FrozenDatetime)


def build_version(channel="nightly", nightly_date=""):
    return get_version_variables(
        package_type="wheel",
        channel=channel,
        gpu_arch_version="cpu",
        base_build_version="0.12.1",
        platform="linux",
        nightly_date=nightly_date,
    )


@pytest.mark.parametrize("given", ["20250101", "20261009"])
def test_nightly_date_pins_the_stamp(frozen_clock, given):
    assert build_version(nightly_date=given) == [
        f"export BUILD_VERSION='0.12.1.dev{given}+cpu'"
    ]


@pytest.mark.parametrize("bad", ["2025011", "20250230"])
def test_nightly_date_must_be_a_real_yyyymmdd_day(bad):
    with pytest.raises(ValueError):
        build_version(nightly_date=bad)


def test_nightly_date_rejects_the_future(frozen_clock):
    with pytest.raises(ValueError):
        build_version(nightly_date="20261010")


def test_release_version_never_looks_at_the_date():
    assert build_version(channel="test", nightly_date="notadate") == [
        "export BUILD_VERSION='0.12.1+cpu'"
    ]


def test_main_reads_the_date_from_the_environment(monkeypatch, capsys):
    monkeypatch.setenv("NIGHTLY_DATE", "20250101")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "pytorch_pkg_helpers",
            "--package-type=wheel",
            "--channel=nightly",
            "--gpu-arch-version=cpu",
            "--platform=linux",
            "--base-build-version=0.12.1",
        ],
    )
    main()
    assert "export BUILD_VERSION='0.12.1.dev20250101+cpu'" in capsys.readouterr().out
