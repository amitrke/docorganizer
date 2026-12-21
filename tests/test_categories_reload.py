from fastapi.testclient import TestClient

from docorg.config import load_config
from docorg.web import create_app


def test_category_changes_apply_without_restart(tmp_path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "paths: {inbox: inbox, documents: documents, database: test.db}\n"
        "categories: [tax]\n"
    )
    cfg = load_config(config_path)
    client = TestClient(create_app(cfg, config_path=config_path))

    assert client.post("/api/categories", json={"name": "immigration"}).status_code == 201
    assert cfg["categories"] == ["tax", "immigration"]

    assert client.delete("/api/categories/tax").status_code == 204
    assert cfg["categories"] == ["immigration"]
