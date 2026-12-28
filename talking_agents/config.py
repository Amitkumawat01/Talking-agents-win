"""Configuration: config.yaml defaults <- .env overrides <- CLI overrides."""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent

# .env variable -> (config path, type)
ENV_OVERRIDES: dict[str, tuple[tuple[str, ...], type]] = {
    # durations accept seconds or 45s / 20m / 2h / 1h30m
    "TARGET_SESSIONS": (("session", "max_sessions"), int),
    "MAX_SESSIONS": (("session", "max_sessions"), int),
    "MIN_SESSION_DURATION": (("session", "min_session_s"), str),
    "MAX_SESSION_DURATION": (("session", "max_session_s"), str),
    "TOTAL_DURATION": (("session", "total_duration_s"), str),
    "GAP_MIN": (("session", "gap_min_s"), str),
    "GAP_MAX": (("session", "gap_max_s"), str),
    "SILENCE_STEP_SECONDS": (("silence", "step_s"), float),
    "DASHBOARD_PORT": (("ports", "dashboard"), int),
    "BRIDGE_PORT": (("ports", "bridge"), int),
    "GEMINI_MODEL": (("gemini", "model"), str),
}


def _set(cfg: dict, path: tuple[str, ...], value: Any) -> None:
    node = cfg
    for key in path[:-1]:
        node = node.setdefault(key, {})
    node[path[-1]] = value


def load_config(config_path: str | Path | None = None, env_path: str | Path | None = None,
                cli: dict[tuple[str, ...], Any] | None = None) -> dict:
    """Return the merged config dict. `cli` maps config paths to values (None = not given)."""
    load_dotenv(env_path or ROOT / ".env", override=False, encoding="utf-8-sig")
    path = Path(config_path or ROOT / "config.yaml")
    with open(path, encoding="utf-8-sig") as fh:
        cfg = yaml.safe_load(fh) or {}
    cfg = copy.deepcopy(cfg)

    for var, (cpath, typ) in ENV_OVERRIDES.items():
        raw = os.environ.get(var)
        if raw not in (None, ""):
            _set(cfg, cpath, typ(raw))

    for cpath, value in (cli or {}).items():
        if value is not None:
            _set(cfg, cpath, value)

    cfg["api_keys"] = collect_api_keys(os.environ)
    pool = cfg["api_keys"]
    cfg["secrets"] = {
        "agent_a": os.environ.get("GEMINI_API_KEY_A", "") or (pool[0] if pool else ""),
        "agent_b": os.environ.get("GEMINI_API_KEY_B", "") or (pool[1 % len(pool)] if pool else ""),
    }
    cfg["room_url"] = os.environ.get("ZENCASTR_ROOM_URL", "").strip()
    for agent in cfg.get("agents", {}).values():
        agent["profile_dir"] = str((ROOT / agent["profile_dir"]).resolve())
    return cfg


def collect_api_keys(env) -> list[str]:
    """All Gemini keys from .env, in order, deduplicated:
    GEMINI_API_KEYS=k1,k2,... (comma/space/newline separated), GEMINI_API_KEY_1..GEMINI_API_KEY_50,
    then the original GEMINI_API_KEY_A / GEMINI_API_KEY_B."""
    import re
    keys: list[str] = []
    keys += [k for k in re.split(r"[\s,;]+", env.get("GEMINI_API_KEYS", "")) if k]
    keys += [env.get(f"GEMINI_API_KEY_{i}", "").strip() for i in range(1, 51)]
    keys += [env.get("GEMINI_API_KEY_A", "").strip(), env.get("GEMINI_API_KEY_B", "").strip()]
    out: list[str] = []
    for k in keys:
        if k and k not in out and not k.startswith("your-"):
            out.append(k)
    return out


def require(cfg: dict, *, room: bool = False, keys: tuple[str, ...] = ()) -> None:
    """Fail early with a readable message when required settings are missing."""
    missing = []
    if room and not cfg.get("room_url"):
        missing.append("ZENCASTR_ROOM_URL")
    for agent in keys:
        if not cfg["secrets"].get(agent):
            missing.append("GEMINI_API_KEY_" + agent[-1].upper())
    if missing:
        raise SystemExit(f"Missing in .env: {', '.join(missing)} (see .env.example)")
