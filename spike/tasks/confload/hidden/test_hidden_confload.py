import pytest

from confload import ConfigError, load


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_relative_include_resolved_from_including_file(tmp_path, monkeypatch):
    write(tmp_path / "conf" / "common.conf", "[db]\nport = 5432\n")
    main = write(tmp_path / "conf" / "main.conf", "@include common.conf\n")
    monkeypatch.chdir(tmp_path)
    assert load(main) == {"db": {"port": "5432"}}


def test_included_file_may_reference_parent_keys(tmp_path):
    base = write(tmp_path / "base.conf", "[db]\nurl = postgres://${app.host}/db\n")
    main = write(tmp_path / "main.conf", f"[app]\nhost = example\n@include {base}\n")
    assert load(main)["db"] == {"url": "postgres://example/db"}


def test_dollar_escape(tmp_path):
    f = write(tmp_path / "a.conf", "[a]\nx = 1\nprice = $$5 and $${a.x} and ${a.x}\n")
    assert load(f)["a"]["price"] == "$5 and ${a.x} and 1"


def test_reference_cycle_raises_config_error(tmp_path):
    f = write(tmp_path / "a.conf", "[s]\na = ${s.b}\nb = ${s.a}\n")
    with pytest.raises(ConfigError):
        load(f)


def test_include_cycle_raises_config_error(tmp_path):
    write(tmp_path / "a.conf", "@include b.conf\n")
    write(tmp_path / "b.conf", "@include a.conf\n")
    with pytest.raises(ConfigError):
        load(tmp_path / "a.conf")


def test_section_restored_after_include(tmp_path):
    write(tmp_path / "inc.conf", "[other]\ny = 2\n")
    main = write(tmp_path / "main.conf", "[main]\n@include inc.conf\nx = 1\n")
    assert load(main) == {"main": {"x": "1"}, "other": {"y": "2"}}
