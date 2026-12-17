import pytest

from confload import ConfigError, get, get_bool, get_int, get_list, load


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


# ---------------------------------------------------------------- includes

def test_relative_include_resolved_from_including_file(tmp_path, monkeypatch):
    write(tmp_path / "conf" / "common.conf", "[db]\nport = 5432\n")
    main = write(tmp_path / "conf" / "main.conf", "@include common.conf\n")
    monkeypatch.chdir(tmp_path)
    assert load(main) == {"db": {"port": "5432"}}


def test_included_file_may_reference_parent_keys(tmp_path):
    base = write(tmp_path / "base.conf", "[db]\nurl = postgres://${app.host}/db\n")
    main = write(tmp_path / "main.conf", f"[app]\nhost = example\n@include {base}\n")
    assert load(main)["db"] == {"url": "postgres://example/db"}


def test_include_cycle_raises_config_error(tmp_path):
    write(tmp_path / "a.conf", "@include b.conf\n")
    write(tmp_path / "b.conf", "@include a.conf\n")
    with pytest.raises(ConfigError):
        load(tmp_path / "a.conf")


def test_missing_include_raises_config_error(tmp_path):
    f = write(tmp_path / "a.conf", "@include nope.conf\n")
    with pytest.raises(ConfigError):
        load(f)


def test_optional_include_of_missing_file_is_skipped(tmp_path):
    f = write(tmp_path / "a.conf", "[a]\nx = 1\n@include? nope.conf\ny = 2\n")
    assert load(f) == {"a": {"x": "1", "y": "2"}}


def test_section_restored_after_include(tmp_path):
    write(tmp_path / "inc.conf", "[other]\ny = 2\n")
    main = write(tmp_path / "main.conf", "[main]\n@include inc.conf\nx = 1\n")
    assert load(main) == {"main": {"x": "1"}, "other": {"y": "2"}}


# ---------------------------------------------------------------- syntax

def test_double_quoted_escapes(tmp_path):
    f = write(tmp_path / "a.conf", '[a]\nx = "say \\"hi\\"\\tnow # not a comment"\ny = "a\\\\nb"\n')
    cfg = load(f)["a"]
    assert cfg["x"] == 'say "hi"\tnow # not a comment'
    assert cfg["y"] == "a\\nb"


def test_text_after_closing_quote_raises(tmp_path):
    f = write(tmp_path / "a.conf", '[a]\nx = "one" two\n')
    with pytest.raises(ConfigError):
        load(f)


def test_unset(tmp_path):
    write(tmp_path / "inc.conf", "[a]\nx = 1\ny = 2\n")
    f = write(tmp_path / "a.conf", "@include inc.conf\n[a]\n@unset x\n@unset never_set\n")
    assert load(f) == {"a": {"y": "2"}}


# ---------------------------------------------------------------- inheritance

def test_inheritance_is_transitive_and_sees_later_keys(tmp_path):
    f = write(tmp_path / "a.conf", "[base]\na = 1\n[mid : base]\nb = 2\n[leaf : mid]\nc = 3\n[base]\nlate = 4\n")
    assert load(f)["leaf"] == {"a": "1", "b": "2", "c": "3", "late": "4"}


def test_inherited_shorthand_resolves_in_inheriting_section(tmp_path):
    f = write(tmp_path / "a.conf",
              "[base]\nhost = base.local\nurl = http://${host}/\n[prod : base]\nhost = prod.local\n")
    cfg = load(f)
    assert cfg["prod"]["url"] == "http://prod.local/"
    assert cfg["base"]["url"] == "http://base.local/"


def test_inheritance_cycle_raises_config_error(tmp_path):
    f = write(tmp_path / "a.conf", "[a : b]\nx = 1\n[b : a]\ny = 2\n")
    with pytest.raises(ConfigError):
        load(f)


# ---------------------------------------------------------------- interpolation

def test_dollar_escape(tmp_path):
    f = write(tmp_path / "a.conf", "[a]\nx = 1\nprice = $$5 and $${a.x} and ${a.x}\n")
    assert load(f)["a"]["price"] == "$5 and ${a.x} and 1"


def test_reference_cycle_raises_config_error(tmp_path):
    f = write(tmp_path / "a.conf", "[s]\na = ${s.b}\nb = ${a}\n")
    with pytest.raises(ConfigError):
        load(f)


def test_env_fallback_used_when_unset_or_empty(tmp_path):
    f = write(tmp_path / "a.conf", "[a]\nx = ${env:A:-one}\ny = ${env:B:-two}\nz = ${env:C:-three}\n")
    assert load(f, {"A": "", "C": "set"})["a"] == {"x": "one", "y": "two", "z": "set"}


def test_section_names_with_dots(tmp_path):
    f = write(tmp_path / "a.conf", "[db.replica]\nhost = r1\n[app]\ndb = ${db.replica.host}\n")
    cfg = load(f)
    assert cfg["app"]["db"] == "r1"
    assert get(cfg, "db.replica.host") == "r1"


# ---------------------------------------------------------------- getters

def test_get_bool_ignores_case():
    cfg = {"a": {"x": "TRUE", "y": " Off "}}
    assert get_bool(cfg, "a.x") is True
    assert get_bool(cfg, "a.y") is False
    with pytest.raises(ConfigError):
        get_bool({"a": {"z": "maybe"}}, "a.z")


def test_get_int_bad_value_raises_config_error():
    with pytest.raises(ConfigError):
        get_int({"a": {"x": "12abc"}}, "a.x")


def test_get_list_drops_empty_items():
    assert get_list({"a": {"x": " a, ,b,"}}, "a.x") == ["a", "b"]


def test_missing_key_without_default_raises():
    with pytest.raises(ConfigError):
        get({"a": {}}, "a.x")
