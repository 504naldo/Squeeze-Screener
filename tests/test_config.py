from __future__ import annotations

import pytest

from squeeze.config import ScreenConfig, load_config


def test_default_config_loads_from_bundled_yaml():
    config = load_config()
    assert isinstance(config, ScreenConfig)
    assert config.universe.min_price == 1.0
    assert config.scoring.weights.short_interest == 0.25


def test_missing_explicit_path_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "does-not-exist.yaml")


def test_overrides_merge_onto_defaults(tmp_path):
    custom = tmp_path / "config.yaml"
    custom.write_text(
        """
universe:
  min_price: 2.5
scoring:
  weights:
    coil: 0.5
"""
    )
    config = load_config(custom)
    assert config.universe.min_price == 2.5
    # Untouched sibling fields keep their dataclass defaults.
    assert config.universe.max_price == 20.0
    assert config.scoring.weights.coil == 0.5
    assert config.scoring.weights.float == 0.20


def test_unknown_key_raises(tmp_path):
    custom = tmp_path / "config.yaml"
    custom.write_text("universe:\n  not_a_real_field: 1\n")
    with pytest.raises(ValueError):
        load_config(custom)


def test_empty_file_yields_defaults(tmp_path):
    custom = tmp_path / "config.yaml"
    custom.write_text("")
    config = load_config(custom)
    assert config == ScreenConfig()
