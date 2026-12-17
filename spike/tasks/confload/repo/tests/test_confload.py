import pytest

from confload import ConfigError, load


def write(path, text):
    path.write_text(text)
    return path


def test_sections_and_default(tmp_path):
    f = write(tmp_path / "a.conf", "top = 1\n[db]\nhost = h # not a comment\n")
    assert load(f) == {"default": {"top": "1"}, "db": {"host": "h # not a comment"}}


def test_env_interpolation(tmp_path):
    f = write(tmp_path / "a.conf", "[app]\nhome = ${env:HOME}/app\n")
    assert load(f, {"HOME": "/home/x"}) == {"app": {"home": "/home/x/app"}}


def test_override_after_include_is_seen_by_references(tmp_path):
    base = write(tmp_path / "base.conf", "[db]\nhost = localhost\nurl = postgres://${db.host}/app\n")
    main = write(tmp_path / "main.conf", f"@include {base}\n[db]\nhost = prod\n")
    assert load(main)["db"] == {"host": "prod", "url": "postgres://prod/app"}


def test_missing_reference(tmp_path):
    f = write(tmp_path / "a.conf", "[a]\nx = ${a.nope}\n")
    with pytest.raises(ConfigError):
        load(f)
