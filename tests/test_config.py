import pytest

from lakepull import config
from lakepull.errors import LakepullError


def write(text):
    p = config.config_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def test_missing_config_is_error():
    with pytest.raises(LakepullError, match="lakepull init"):
        config.load_config()


def test_init_creates_and_never_overwrites(tmp_path):
    path, data, created = config.init()
    assert created and path.is_file() and data.is_dir()
    path.write_text("default_pages = 9\n")
    _, _, created = config.init()
    assert not created
    assert config.load_config().default_pages == 9


def test_defaults_from_template():
    config.init()
    cfg = config.load_config()
    assert (cfg.default_pages, cfg.timeout, cfg.max_retries) == (5, 10, 3)
    assert cfg.data_dir == config.default_data_dir()


@pytest.mark.parametrize(
    "text, match",
    [
        ("default_pages = [", "cannot read config"),
        ("default_pages = 0", "default_pages"),
        ('default_pages = "5"', "default_pages"),
        ("default_pages = true", "default_pages"),
        ("timeout = -1", "timeout"),
        ("max_retries = -1", "max_retries"),
        ("surprise = 1", "unknown key"),
        ('data_dir = "relative/dir"', "absolute"),
        ("data_dir = 5", "data_dir"),
    ],
)
def test_bad_config_fails_loudly(text, match):
    write(text)
    with pytest.raises(LakepullError, match=match):
        config.load_config()


def test_custom_data_dir(tmp_path):
    write(f'data_dir = "{tmp_path / "elsewhere"}"\n')
    cfg = config.load_config()
    assert cfg.db_path == tmp_path / "elsewhere" / "lakepull.duckdb"


def test_data_dir_expands_tilde(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    write('data_dir = "~/lake-data"\n')
    assert config.load_config().data_dir == tmp_path / "lake-data"
