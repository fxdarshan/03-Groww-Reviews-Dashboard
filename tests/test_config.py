"""Config loaders: the committed examples load, and invalid configs fail clearly."""

from pathlib import Path

import pytest

from groww_pulse.config import ConfigError, load_mcp_config, load_settings, load_taxonomy

CONFIG = Path(__file__).resolve().parents[1] / "config"


def test_settings_example_loads():
    settings = load_settings(CONFIG / "settings.example.toml")
    assert settings.app.play_package_id == "com.nextbillion.groww"
    assert settings.window.timezone == "Asia/Kolkata"
    assert (settings.llm.provider, settings.llm.model) == ("groq", "openai/gpt-oss-120b")


def test_mcp_example_loads():
    mcp = load_mcp_config(CONFIG / "mcp.example.toml")
    assert {"docs.create", "docs.update", "gmail.create_draft"} <= set(mcp.tools)


def test_themes_example_loads():
    taxonomy = load_taxonomy(CONFIG / "themes.example.yaml")
    assert 3 <= len(taxonomy.themes) <= 5


def test_missing_file_names_the_fix(tmp_path):
    with pytest.raises(ConfigError, match=r"settings\.example\.toml"):
        load_settings(tmp_path / "settings.toml")


def test_minimal_settings_use_defaults(tmp_path):
    path = tmp_path / "settings.toml"
    path.write_text("[app]\n", encoding="utf-8")
    settings = load_settings(path)
    assert settings.publish is None
    assert settings.ingest.source_timezone == "UTC"


def test_settings_reject_bad_recipient(tmp_path):
    path = tmp_path / "settings.toml"
    path.write_text('[publish]\ndraft_recipient = "not-an-email"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="draft_recipient"):
        load_settings(path)


def test_settings_reject_unknown_timezone(tmp_path):
    path = tmp_path / "settings.toml"
    path.write_text('[window]\ntimezone = "Mars/Olympus"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="unknown time zone"):
        load_settings(path)


def _write_themes(tmp_path: Path, ids: list[str]) -> Path:
    lines = ["taxonomy_ver: 1", "themes:"]
    for theme_id in ids:
        lines += [f"  - id: {theme_id}", f"    name: {theme_id}", "    description: x"]
    path = tmp_path / "themes.yaml"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


@pytest.mark.parametrize("count", [2, 6])
def test_taxonomy_needs_three_to_five_themes(tmp_path, count):
    path = _write_themes(tmp_path, [f"t{i}" for i in range(count)])
    with pytest.raises(ConfigError):
        load_taxonomy(path)


def test_taxonomy_rejects_duplicate_ids(tmp_path):
    path = _write_themes(tmp_path, ["kyc", "kyc", "support"])
    with pytest.raises(ConfigError, match="duplicate theme ids: kyc"):
        load_taxonomy(path)


MCP_BASE = """
[servers.g]
transport = "http"
url = "http://localhost:1/mcp"

[tools."docs.create"]
server = "g"
tool = "create_document"

[tools."docs.update"]
server = "g"
tool = "update_document"
"""


def _write_mcp(tmp_path: Path, extra: str) -> Path:
    path = tmp_path / "mcp.toml"
    path.write_text(MCP_BASE + extra, encoding="utf-8")
    return path


def test_mcp_rejects_send_tools(tmp_path):
    path = _write_mcp(tmp_path, '[tools."gmail.create_draft"]\nserver = "g"\ntool = "send_email"\n')
    with pytest.raises(ConfigError, match="send tool"):
        load_mcp_config(path)


def test_mcp_requires_every_operation(tmp_path):
    path = _write_mcp(tmp_path, "")
    with pytest.raises(ConfigError, match=r"gmail\.create_draft"):
        load_mcp_config(path)


def test_mcp_rejects_unknown_server(tmp_path):
    path = _write_mcp(tmp_path, '[tools."gmail.create_draft"]\nserver = "nope"\ntool = "draft"\n')
    with pytest.raises(ConfigError, match="unknown server"):
        load_mcp_config(path)
