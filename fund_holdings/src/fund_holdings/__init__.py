"""Independent Q1 fund-holdings dashboard package."""

from .config import Config, ConfigError, load_config

__all__ = ["Config", "ConfigError", "load_config"]
__version__ = "0.2.0"
