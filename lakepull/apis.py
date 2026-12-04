"""Saved APIs: one TOML file per API in <config dir>/apis/. Never holds a secret."""

import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from lakepull import config, keys
from lakepull.errors import LakepullError

NAME_RULE = "lowercase letters, digits and underscores, starting with a letter, at most 40 characters"
_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")


@dataclass
class SavedApi:
    name: str
    url: str  # secret query parameters removed
    saved_at: str
    records_path: list[str] = field(default_factory=list)
    headers: dict = field(default_factory=dict)  # non-secret headers only
    pagination: dict = field(default_factory=dict)  # style, confidence, via, param, next_key, next_is_url
    fields: list = field(default_factory=list)  # [{name, type}] as detected when saved
    primary_key: str | None = None
    auth: dict = field(default_factory=dict)  # needed, header_names, query_params, status
    dates: str = ""  # "day-first" or "month-first": how DD-MM-YYYY style dates are read ("" = only when certain)
    match: list[str] = field(default_factory=list)  # --match fields: together they identify a record (used instead of primary_key)

    @property
    def key_placement(self) -> keys.Placement | None:
        return keys.placement_from_saved(self.auth.get("key_in"), self.auth.get("key_prefix", ""))

    @property
    def secret_names(self) -> list[str]:
        return [*self.auth.get("header_names", []), *self.auth.get("query_params", [])]


def check_name(name: str) -> str:
    if not _NAME.fullmatch(name):
        raise LakepullError(
            f"{name!r} is not a valid API name. Use {NAME_RULE}, for example 'cats' or 'open_meteo'."
        )
    return name


def apis_dir() -> Path:
    return config.config_dir() / "apis"


def api_file(name: str) -> Path:
    return apis_dir() / f"{check_name(name)}.toml"


def names() -> list[str]:
    d = apis_dir()
    return sorted(p.stem for p in d.glob("*.toml") if _NAME.fullmatch(p.stem)) if d.is_dir() else []


def exists(name: str) -> bool:
    return api_file(name).is_file()


def _s(value) -> str:
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _list(items) -> str:
    return "[" + ", ".join(_s(i) for i in items) + "]"


def to_toml(api: SavedApi) -> str:
    p, a = api.pagination, api.auth
    out = [
        "# Saved by lakepull. Contains no secrets: keys never go in this file.",
        f"name = {_s(api.name)}",
        f"url = {_s(api.url)}",
        f"saved_at = {_s(api.saved_at)}",
        f"records_path = {_list(api.records_path)}",
    ]
    if api.primary_key:
        out.append(f"primary_key = {_s(api.primary_key)}")
    if api.match:
        out.append(f"match = {_list(api.match)}")
    if api.dates:
        out.append(f"dates = {_s(api.dates)}")
    out += ["", "[headers]", *(f"{_s(k)} = {_s(v)}" for k, v in api.headers.items())]
    out += ["", "[pagination]", f"style = {_s(p.get('style', 'none'))}", f"confidence = {_s(p.get('confidence', 'guessed'))}"]
    if p.get("via"):
        out.append(f"via = {_s(p['via'])}")
    if p.get("param"):
        out.append(f"param = {_s(p['param'])}")
    if p.get("next_key"):
        out.append(f"next_key = {_list(p['next_key'])}")
    out.append(f"next_is_url = {'true' if p.get('next_is_url') else 'false'}")
    out += [
        "",
        "# Only names and the place the key goes are kept here. The key itself is in your system keychain",
        f"# or the environment variable {keys.env_var(api.name)}. Set it with `lakepull key set {api.name}`.",
        "[auth]",
        f"needed = {_s(a.get('needed', 'no'))}",
        f"header_names = {_list(a.get('header_names', []))}",
        f"query_params = {_list(a.get('query_params', []))}",
    ]
    if a.get("key_in"):
        out.append(f"key_in = {_s(a['key_in'])}")
        if a.get("key_prefix"):
            out.append(f"key_prefix = {_s(a['key_prefix'])}")
    for f in api.fields:
        out += ["", "[[fields]]", f"name = {_s(f['name'])}", f"type = {_s(f['type'])}"]
    return "\n".join(out) + "\n"


def write(api: SavedApi) -> Path:
    path = api_file(api.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(to_toml(api), encoding="utf-8")
    return path


def load(name: str) -> SavedApi:
    path = api_file(name)
    if not path.is_file():
        have = names()
        hint = f" Saved APIs: {', '.join(have)}." if have else " None saved yet."
        raise LakepullError(
            f"no saved API named {name!r}.{hint} Save one with `lakepull save {name} <url>`."
        )
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        if raw["name"] != name:
            raise ValueError(f"name inside is {raw['name']!r}")
        return SavedApi(
            name=name,
            url=str(raw["url"]),
            saved_at=str(raw.get("saved_at", "")),
            records_path=[str(x) for x in raw.get("records_path", [])],
            headers={str(k): str(v) for k, v in raw.get("headers", {}).items()},
            pagination=dict(raw.get("pagination", {})),
            fields=[{"name": str(f["name"]), "type": str(f["type"])} for f in raw.get("fields", [])],
            primary_key=raw.get("primary_key"),
            match=[str(x) for x in raw.get("match", [])],
            dates=str(raw.get("dates", "")),
            auth=dict(raw.get("auth", {})),
        )
    except (tomllib.TOMLDecodeError, UnicodeDecodeError, OSError, KeyError, ValueError, TypeError, AttributeError) as err:
        raise LakepullError(
            f"the settings file of API {name!r} is damaged ({type(err).__name__}: {err}): {path}. "
            f"Fix the file, or delete it and save the API again with `lakepull save {name} <url>`."
        ) from err
