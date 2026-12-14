import subprocess
import sys
from pathlib import Path

import pytest

from labsheet.cli import main
from labsheet.config import ConfigError, load_config

ROOT = Path(__file__).resolve().parent.parent
COMMANDS = ["serve", "extract", "generate", "eval"]


def test_help_lists_all_commands():
    result = subprocess.run(
        [sys.executable, "-m", "labsheet.cli", "--help"],
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=True,
    )
    for command in COMMANDS:
        assert command in result.stdout


@pytest.mark.parametrize("command", COMMANDS)
def test_each_command_has_help(command, capsys):
    with pytest.raises(SystemExit) as exc:
        main([command, "--help"])
    assert exc.value.code == 0
    assert "usage: labsheet" in capsys.readouterr().out


def test_generate_command_writes_documents(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(ROOT)
    assert main(["generate", "--n", "3", "--out", str(tmp_path)]) == 0
    assert "Wrote 3 documents" in capsys.readouterr().out
    assert len(list(tmp_path.glob("*.truth.json"))) == 3


def test_missing_config_is_reported(tmp_path, capsys):
    assert main(["--config", str(tmp_path / "missing.yaml"), "eval"]) == 2
    assert "Cannot read config file" in capsys.readouterr().err


def test_repo_config_loads_and_binds_to_localhost():
    cfg = load_config(ROOT / "config.yaml")
    assert cfg["server"]["host"] == "127.0.0.1"
    ext = cfg["extraction"]
    assert ext["default"] in ext["configs"]
    for config in ext["configs"].values():
        passes = config["passes"]
        assert len(passes) == 2
        for p in passes:
            assert p["model"] in cfg["pricing_usd_per_mtok"]


def test_non_mapping_config_is_rejected(tmp_path):
    bad = tmp_path / "config.yaml"
    bad.write_text("- just\n- a list\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(bad)
