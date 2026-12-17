import pytest

from confload import ConfigError, get_int, load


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


def test_continuation_lines(tmp_path):
    f = write(tmp_path / "a.conf", "[a]\nmsg = hello\n    big\n\tworld\nnext = 1\n")
    assert load(f)["a"] == {"msg": "hello big world", "next": "1"}


def test_single_quoted_is_literal(tmp_path):
    f = write(tmp_path / "a.conf", "[a]\npattern = '${not.interpolated}'\n")
    assert load(f)["a"]["pattern"] == "${not.interpolated}"


def test_missing_reference(tmp_path):
    f = write(tmp_path / "a.conf", "[a]\nx = ${a.nope}\n")
    with pytest.raises(ConfigError):
        load(f)


def test_get_int(tmp_path):
    f = write(tmp_path / "a.conf", "[db]\nport = 5432\n")
    assert get_int(load(f), "db.port") == 5432
    assert get_int(load(f), "db.timeout", 30) == 30
