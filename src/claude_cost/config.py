"""Config: where Data roots, the store and the config file live, plus the settings in config.toml.

Everything is resolved from an explicit environment mapping so tests never touch
the real home directory. Settings are declared once in SETTINGS; loading, the
`config` display, `config get/set` validation and the commented default file all derive from it.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tomllib
import zoneinfo
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from .findings import DEFAULT_COMPARE_MODEL, all_thresholds
from .roots import DataRootInfo, RootNameError, resolve_roots

DEFAULT_PORT = 8765
DEFAULT_TOP_N = 10
UPDATE_CHECK_OFF = {"0", "false", "off", "no"}  # CLAUDE_COST_UPDATE_CHECK values that turn the check off


class ConfigError(ValueError):
    """A config value or key is invalid; the message is safe to show to the user."""


@dataclass(frozen=True)
class Config:
    data_roots: list[Path]
    store_path: Path
    config_path: Path
    timezone: str | None = None  # IANA name; None = system local time
    port: int = DEFAULT_PORT
    top_n: int = DEFAULT_TOP_N
    roots: list[DataRootInfo] = field(default_factory=list)  # data_roots with name, account and own Desktop store
    desktop_stores: list[Path] = field(default_factory=list)  # Desktop session store folders (global + per Data root)
    prices: dict[str, dict[str, float]] = field(default_factory=dict)  # model -> price override
    spotlight_key_pattern: str | None = None  # regex; one Auto-spotlight per key it finds
    sources: dict[str, str] = field(default_factory=dict)  # setting -> "default" | "config"
    thresholds: dict[str, int | None] = field(default_factory=dict)  # finding thresholds in effect
    fable_compare_model: str = DEFAULT_COMPARE_MODEL
    update_check: bool = True  # ask GitHub for a newer Release, at most once a day


@dataclass(frozen=True)
class Setting:
    name: str
    doc: str
    default: Any  # value in effect when the file does not set it (None = unset)
    default_text: str  # how the default is shown, e.g. '["~/.claude"]'
    example: str  # TOML value used in the commented line of the default file
    coerce: Callable[[Any], Any]  # validates a TOML value, returns the normalised value
    parse: Callable[[str], Any]  # parses a CLI string into a TOML-compatible value
    detect: Callable[[Path], Any] | None = None  # given HOME, a detected default; falsy = nothing found


def _int_in(name: str, lo: int, hi: int | None = None) -> Callable[[Any], int]:
    def coerce(v: Any) -> int:
        if isinstance(v, bool) or not isinstance(v, int):
            raise ConfigError(f"{name} must be an integer, got {v!r}")
        if v < lo or (hi is not None and v > hi):
            rng = f">= {lo}" if hi is None else f"between {lo} and {hi}"
            raise ConfigError(f"{name} must be {rng}, got {v}")
        return v
    return coerce


def _parse_int(name: str) -> Callable[[str], int]:
    def parse(text: str) -> int:
        try:
            return int(text.strip())
        except ValueError:
            raise ConfigError(f"{name} must be an integer, got {text!r}") from None
    return parse


def _coerce_model(v: Any) -> str:
    if not isinstance(v, str) or not v.strip():
        raise ConfigError(f"fable_compare_model must be a model name, got {v!r}")
    return v.strip()


def _coerce_bool(name: str) -> Callable[[Any], bool]:
    def coerce(v: Any) -> bool:
        if not isinstance(v, bool):
            raise ConfigError(f"{name} must be true or false, got {v!r}")
        return v
    return coerce


def _parse_bool(name: str) -> Callable[[str], bool]:
    def parse(text: str) -> bool:
        if text.strip().lower() not in ("true", "false"):
            raise ConfigError(f"{name} must be true or false, got {text!r}")
        return text.strip().lower() == "true"
    return parse


def _root_ok(x: Any) -> bool:
    if isinstance(x, str):
        return bool(x)
    return (isinstance(x, dict) and isinstance(x.get("path"), str) and bool(x["path"])
            and set(x) <= {"path", "name", "desktop_session_store"}
            and isinstance(x.get("desktop_session_store", ""), str)
            and isinstance(x.get("name", "n"), str) and bool(x.get("name", "n")))


def _coerce_roots(v: Any) -> list[Any]:
    if not isinstance(v, list) or not v or not all(_root_ok(x) for x in v):
        raise ConfigError(
            "data_roots must be a non-empty list of paths or { path = ..., name = ..., "
            "desktop_session_store = ... } tables, got " + repr(v))
    named: dict[str, str] = {}
    for x in v:
        if isinstance(x, dict) and "name" in x:
            if x["name"] in named:
                raise ConfigError(f"data_roots: name {x['name']!r} is used by both {named[x['name']]} and {x['path']}")
            named[x["name"]] = x["path"]
    return v


def _parse_roots(text: str) -> list[str]:
    return [p.strip() for p in text.split(",") if p.strip()]  # comma-separated on the CLI


def _coerce_stores(v: Any) -> list[str]:
    if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
        raise ConfigError(f"desktop_session_stores must be a list of paths, got {v!r}")
    return v


def _is_macos() -> bool:
    return sys.platform == "darwin"


def _detect_desktop_stores(home: Path) -> list[str]:
    """The Claude Desktop session folder, when on macOS and it exists."""
    folder = home / "Library" / "Application Support" / "Claude" / "claude-code-sessions"
    return [str(folder)] if _is_macos() and folder.is_dir() else []


def _coerce_tz(v: Any) -> str:
    if not isinstance(v, str) or not v:
        raise ConfigError(f"timezone must be an IANA time zone name, got {v!r}")
    try:
        zoneinfo.ZoneInfo(v)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        raise ConfigError(f"timezone {v!r} is not a known IANA time zone") from None
    return v


def _coerce_prices(v: Any) -> dict[str, dict[str, float]]:
    if not isinstance(v, dict):
        raise ConfigError(f"prices must be a table of model -> {{input, output, cache_read}}, got {v!r}")
    out: dict[str, dict[str, float]] = {}
    for model, p in v.items():
        if not isinstance(p, dict) or not {"input", "output"} <= set(p) <= {"input", "output", "cache_read"}:
            raise ConfigError(f"prices.{model} needs input and output (and optionally cache_read), got {p!r}")
        for k, x in p.items():
            if isinstance(x, bool) or not isinstance(x, (int, float)) or x < 0:
                raise ConfigError(f"prices.{model}.{k} must be a number >= 0, got {x!r}")
        out[model] = dict(p)
    return out


def _coerce_key_pattern(v: Any) -> str:
    if not isinstance(v, str) or not v:
        raise ConfigError(f"spotlight_key_pattern must be a regular expression, got {v!r}")
    try:
        re.compile(v)
    except re.error as e:
        raise ConfigError(f"spotlight_key_pattern {v!r} is not a valid regular expression: {e}") from None
    return v


def _parse_prices(text: str) -> Any:
    raise ConfigError("prices cannot be set from the command line; use `claude-cost config edit`")


SETTINGS: dict[str, Setting] = {s.name: s for s in [
    Setting("data_roots", "Claude config folders to read (Data roots); CLI: comma-separated. An entry "
            "can be { path = \"~/.claude\", name = \"work\", desktop_session_store = \"...\" } to name "
            "that root (unique; default: its account email) and add its Desktop session store.",
            None, '["~/.claude"]', '["~/.claude"]', _coerce_roots, _parse_roots),
    Setting("port", "Port for `claude-cost serve` (always bound to 127.0.0.1).",
            DEFAULT_PORT, str(DEFAULT_PORT), str(DEFAULT_PORT),
            _int_in("port", 1, 65535), _parse_int("port")),
    Setting("top_n", "Number of items in the top-N cards.",
            DEFAULT_TOP_N, str(DEFAULT_TOP_N), str(DEFAULT_TOP_N),
            _int_in("top_n", 1), _parse_int("top_n")),
    Setting("desktop_session_stores",
            "Desktop session store folders (scanned recursively for local_*.json) that link Side "
            "sessions, Forks and earlier transcripts; CLI: comma-separated. Applies to every Data "
            "root; a store for one root is set in data_roots. On macOS the Claude Desktop folder is used "
            "when it exists; an empty list turns Desktop links off.",
            [], "[]", '["~/Library/Application Support/Claude/claude-code-sessions"]',
            _coerce_stores, _parse_roots, _detect_desktop_stores),
    Setting("fable_compare_model",
            "Model whose prices the Fable usage Opportunity compares Fable requests against.",
            DEFAULT_COMPARE_MODEL, DEFAULT_COMPARE_MODEL, f'"{DEFAULT_COMPARE_MODEL}"',
            _coerce_model, str),
    Setting("update_check", "Ask GitHub once a day whether a newer Release exists: the only network call "
            "claude-cost makes. false = no network calls at all (also CLAUDE_COST_UPDATE_CHECK=0).",
            True, "true", "false", _coerce_bool("update_check"), _parse_bool("update_check")),
    Setting("timezone", "IANA time zone for days and weeks; unset = system local time.",
            None, "(system local time)", '"Europe/Berlin"', _coerce_tz, str),
    Setting("prices", "Price overrides in $ per million tokens, by model-name prefix "
            "(cache_read defaults to 0.1x input); also adds new models.",
            None, "(none)", '{ "claude-example-1" = { input = 3.0, output = 15.0, cache_read = 0.3 } }',
            _coerce_prices, _parse_prices),
    Setting("spotlight_key_pattern",
            "Regular expression whose matches (such as a ticket id) become Auto-spotlights, "
            "searched in custom title, git branch, worktree path and first prompt.",
            None, "(none)", '"PROJ-\\\\d+"', _coerce_key_pattern, str),
]}

# Finding thresholds: declared by each finding module (findings/*.py), exposed here as settings.
for _t in all_thresholds().values():
    SETTINGS[_t.name] = Setting(_t.name, _t.doc, _t.default, _t.default_text or str(_t.default),
                                str(_t.default if _t.default is not None else _t.example),
                                _int_in(_t.name, _t.minimum), _parse_int(_t.name))


def home(env: Mapping[str, str] | None) -> Path:
    return Path((os.environ if env is None else env).get("HOME", str(Path.home())))


def config_path_for(env: Mapping[str, str]) -> Path:
    home_dir = home(env)
    return Path(env.get("CLAUDE_COST_CONFIG_DIR") or home_dir / ".config" / "claude-cost") / "config.toml"


def default_file_text(env: Mapping[str, str] | None = None) -> str:
    parts = ["# claude-cost settings. Uncomment a line to override its default.\n"]
    for s in SETTINGS.values():
        found = s.detect(home(env)) if s.detect else None
        example = json.dumps(found) if found else s.example
        parts.append(f"\n# {s.doc}\n# {s.name} = {example}\n")
    return "".join(parts)


def ensure_config_file(path: Path, env: Mapping[str, str] | None = None) -> bool:
    """Create the config file with commented defaults on first run. True if created."""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(default_file_text(env))
    return True


def _read_raw(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path} is not valid TOML: {e}") from None


def _setting(name: str) -> Setting:
    if name not in SETTINGS:
        raise ConfigError(f"unknown config key {name!r}; known keys: {', '.join(SETTINGS)}")
    return SETTINGS[name]


def load_config(env: Mapping[str, str]) -> Config:
    home_dir = home(env)
    data_dir = Path(env.get("CLAUDE_COST_DATA_DIR") or home_dir / ".local" / "share" / "claude-cost")
    config_path = config_path_for(env)
    raw = _read_raw(config_path)
    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    for name, s in SETTINGS.items():
        if name in raw:
            values[name], sources[name] = s.coerce(raw[name]), "config"
        else:
            found = s.detect(home_dir) if s.detect else None
            values[name], sources[name] = (found, "default (detected)") if found else (s.default, "default")
    entries = values["data_roots"] or []
    try:
        named = resolve_roots(entries or [str(home_dir / ".claude")], home_dir)
    except RootNameError as e:
        raise ConfigError(str(e)) from None
    roots = [r.path for r in named]
    root_stores = [Path(e["desktop_session_store"]).expanduser() for e in entries
                   if isinstance(e, dict) and e.get("desktop_session_store")]
    stores = [Path(p).expanduser() for p in values["desktop_session_stores"]]
    stores += [p for p in root_stores if p not in stores]
    return Config(
        data_roots=roots,
        roots=named,
        store_path=data_dir / "store.sqlite",
        config_path=config_path,
        timezone=values["timezone"],
        port=values["port"],
        top_n=values["top_n"],
        desktop_stores=stores,
        prices=values["prices"] or {},
        spotlight_key_pattern=values["spotlight_key_pattern"],
        sources=sources,
        thresholds={n: values[n] for n in all_thresholds()},
        fable_compare_model=values["fable_compare_model"],
        update_check=values["update_check"]
        and env.get("CLAUDE_COST_UPDATE_CHECK", "").strip().lower() not in UPDATE_CHECK_OFF,
    )


@dataclass(frozen=True)
class SettingView:
    name: str
    value: str  # value in effect, as shown
    default: str
    source: str  # "default" or "config"
    typed_value: Any = None  # the value in effect as a JSON-ready value (int, bool, list...); None = unset
    typed_default: Any = None


def _typed_default(s: Setting) -> Any:
    """The default as a JSON-ready value: `default`, or the default text when that is JSON (the
    `data_roots` list); None when the setting is unset by default."""
    if s.default is not None:
        return s.default
    try:
        return json.loads(s.default_text)
    except ValueError:
        return None


def describe_settings(config_path: Path, env: Mapping[str, str] | None = None) -> list[SettingView]:
    raw = _read_raw(config_path)
    home_dir = home(env)
    out = []
    for name, s in SETTINGS.items():
        default = _typed_default(s)
        if name in raw:
            value = s.coerce(raw[name])
            out.append(SettingView(name, json.dumps(value), s.default_text, "config", value, default))
        else:
            found = s.detect(home_dir) if s.detect else None
            if found:
                out.append(SettingView(name, json.dumps(found), s.default_text, "default (detected)",
                                       found, default))
            else:
                out.append(SettingView(name, s.default_text, s.default_text, "default", default, default))
    return out


def get_setting(config_path: Path, name: str, env: Mapping[str, str] | None = None) -> SettingView:
    _setting(name)
    return next(v for v in describe_settings(config_path, env) if v.name == name)


def set_value(config_path: Path, name: str, text: str) -> str:
    """Validate and write one setting, keeping the file's comments. Returns the stored value."""
    s = _setting(name)
    return write_value(config_path, name, s.coerce(s.parse(text)))


def _toml(value: Any) -> str:
    """A TOML value: JSON text for scalars and arrays, inline tables for dicts."""
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{_toml_string(k)} = {_toml(v)}" for k, v in value.items()) + " }"
    if isinstance(value, list):
        return "[" + ", ".join(_toml(v) for v in value) + "]"
    if isinstance(value, str):
        return _toml_string(value)
    return json.dumps(value)


def _toml_string(text: str) -> str:
    """A TOML basic string: JSON escapes, but non-ASCII text as is (TOML rejects JSON's surrogate
    pairs for characters beyond the BMP) and DEL escaped (TOML forbids it raw)."""
    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")


def write_value(config_path: Path, name: str, value: Any) -> str:
    """Write one already validated setting, keeping the file's comments. Returns the stored value."""
    ensure_config_file(config_path)
    _read_raw(config_path)  # refuse to edit a file that is already broken
    lines = config_path.read_text().splitlines()
    new_line = f"{name} = {_toml(value)}"
    active = re.compile(rf"^{re.escape(name)}\s*=")
    commented = re.compile(rf"^#\s*{re.escape(name)}\s*=")
    start = next((i for i, l in enumerate(lines) if active.match(l)), None)
    if start is not None:
        end = start
        if lines[start].split("=", 1)[1].strip().startswith("[") and "]" not in lines[start]:
            end = next(i for i in range(start + 1, len(lines)) if "]" in lines[i])  # multi-line array
        lines[start:end + 1] = [new_line]
    else:
        at = next((i for i, l in enumerate(lines) if commented.match(l)), None)
        if at is not None:
            lines[at] = new_line
        else:
            lines.append(new_line)
    config_path.write_text("\n".join(lines) + "\n")
    _read_raw(config_path)
    return json.dumps(value)
