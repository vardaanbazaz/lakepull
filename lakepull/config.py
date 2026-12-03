import tomllib
from dataclasses import dataclass
from pathlib import Path

import platformdirs

from lakepull.errors import LakepullError

APP = "lakepull"

TEMPLATE = """\
# lakepull config

# Pages fetched by `lakepull run` when --pages is not given.
default_pages = 5

# HTTP request timeout, seconds.
timeout = 10

# Retries for 429 and 5xx responses (exponential backoff).
max_retries = 3

# Where the DuckDB file and Parquet files go. Absolute path; a leading ~ is expanded.
# Default: the platform data folder (Linux: ~/.local/share/lakepull).
# data_dir = "/absolute/path/to/lakepull-data"
"""


def config_dir() -> Path:
    return platformdirs.user_config_path(APP, appauthor=False)


def config_file() -> Path:
    return config_dir() / "config.toml"


def default_data_dir() -> Path:
    return platformdirs.user_data_path(APP, appauthor=False)


@dataclass(frozen=True)
class Config:
    default_pages: int
    timeout: float
    max_retries: int
    data_dir: Path

    @property
    def db_path(self) -> Path:
        return self.data_dir / "lakepull.duckdb"

    @property
    def lake_dir(self) -> Path:
        return self.data_dir / "lake"


def _check(key: str, value, typ, label: str, minimum=None):
    ok = isinstance(value, typ) and not isinstance(value, bool)
    if not ok or (minimum is not None and value < minimum):
        floor = f" >= {minimum}" if minimum is not None else ""
        raise LakepullError(
            f"config {config_file()}: {key!r} must be {label}{floor}, got {value!r}"
        )
    return value


def load_config() -> Config:
    path = config_file()
    if not path.is_file():
        raise LakepullError(f"config file not found: {path}. Run `lakepull init` first.")
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError, OSError) as err:
        raise LakepullError(f"cannot read config {path}: {err}") from err

    allowed = {"default_pages", "timeout", "max_retries", "data_dir"}
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise LakepullError(f"config {path}: unknown key(s) {unknown}. Allowed: {sorted(allowed)}")

    data_dir = default_data_dir()
    if "data_dir" in raw:
        _check("data_dir", raw["data_dir"], str, "a string")
        try:
            data_dir = Path(raw["data_dir"]).expanduser()
        except RuntimeError as err:  # "~user" with no resolvable home
            raise LakepullError(f"config {path}: cannot expand 'data_dir': {err}") from err
        if not data_dir.is_absolute():
            raise LakepullError(
                f"config {path}: 'data_dir' must be an absolute path, got {raw['data_dir']!r}"
            )
    return Config(
        default_pages=_check("default_pages", raw.get("default_pages", 5), int, "an integer", 1),
        timeout=_check("timeout", raw.get("timeout", 10), (int, float), "a number", 0.001),
        max_retries=_check("max_retries", raw.get("max_retries", 3), int, "an integer", 0),
        data_dir=data_dir,
    )


def load_or_init() -> Config:
    """Load the config, creating it and the data folder first if this is the first use."""
    if not config_file().is_file():
        init()
    cfg = load_config()
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    return cfg


def init() -> tuple[Path, Path, bool]:
    """Create config file (never overwrites) and data folder. Returns (config, data, created)."""
    path = config_file()
    created = not path.exists()
    if created:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(TEMPLATE, encoding="utf-8")
    data_dir = load_config().data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    return path, data_dir, created
