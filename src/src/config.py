"""Configuration loader: one JSON file (config/settings.json) is the single source of truth.

The path can be overridden with the NTSYNC_CONFIG environment variable.
Relative paths inside the config (log files, CSV files) are resolved against the project root.
"""
import json
import os

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DEFAULT_CONFIG = os.path.join(PROJECT_ROOT, "config", "settings.json")


def load_config(path=None):
    path = path or os.environ.get("NTSYNC_CONFIG") or DEFAULT_CONFIG
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def project_path(rel):
    """Resolve a config-relative path against the project root (absolute paths are kept)."""
    return rel if os.path.isabs(rel) else os.path.join(PROJECT_ROOT, rel)


def client_ip(cfg, index):
    """IP of client number `index` (1-based): <prefix>.<client_ip_base + index>."""
    n = cfg["network"]
    return "%s.%d" % (n["subnet_prefix"], n["client_ip_base"] + index)
