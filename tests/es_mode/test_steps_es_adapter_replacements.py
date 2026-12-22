import json
from types import SimpleNamespace

import pytest

from czjLLM.es_mode.adapters import elasticsearch_adapter as adapter_module
from czjLLM.es_mode.adapters.elasticsearch_adapter import ElasticsearchAdapter
from czjLLM.es_mode.entry import steps_es


def test_resolve_es_connection_uses_adapter_connect_and_propagates_transport(monkeypatch):
    created = []

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            created.append(self)

        def info(self):
            return {"version": {"number": "7-test"}}

    cfg = {
        "hosts": ["https://es.test.invalid:9200"],
        "es_user": "test-user",
        "es_pass": "test-pass",
        "es_index": "source",
        "es_src_index": "source",
        "es_tgt_index": "target",
        "id_col": "_id",
        "input_col": "rawInfo.content",
        "output_col": "analysis",
        "timeout": 17,
        "es_ca_certs": "/test/ca.pem",
        "es_verify_certs": True,
        "es_ssl_assert_hostname": True,
    }
    monkeypatch.setattr(steps_es, "load_es_cfg", lambda *args, **kwargs: cfg)
    monkeypatch.setattr(adapter_module, "Elasticsearch", FakeClient)

    ctx = SimpleNamespace(primary_key="_id")
    adapter, returned_cfg = steps_es.resolve_es_connection(
        ctx,
        lambda _name, default=None: default,
        SimpleNamespace(config="test"),
    )

    assert isinstance(adapter, ElasticsearchAdapter)
    assert returned_cfg is cfg
    assert adapter.es is created[0]
    assert created[0].kwargs == {
        "hosts": cfg["hosts"],
        "http_auth": ("test-user", "test-pass"),
        "timeout": 17,
        "max_retries": 3,
        "retry_on_timeout": True,
        "ca_certs": "/test/ca.pem",
        "verify_certs": True,
        "ssl_assert_hostname": True,
    }


@pytest.mark.parametrize(("overrides", "allowed"), [
    ({}, True),
    ({"es_ssl_assert_hostname": None}, True),
    ({"es_ssl_assert_hostname": False}, False),
    ({"es_ssl_assert_hostname": "overridden.invalid"}, False),
    ({"es_verify_certs": False}, False),
    ({"es_ca_certs": ""}, False),
    ({"hosts": ["http://es.test.invalid:9200"]}, False),
])
def test_managed_es_source_and_writeback_keep_hostname_verification(monkeypatch, overrides, allowed):
    created = []

    def client(**kwargs):
        created.append(kwargs)
        return SimpleNamespace(info=lambda: {"version": {"number": "7-test"}})

    cfg = {
        "hosts": ["https://es.test.invalid:9200"],
        "es_user": None, "es_pass": None, "es_index": "fixture",
        "es_ca_certs": "/test/ca.pem", "quality_retry": {"enabled": True},
        **overrides,
    }
    monkeypatch.setattr(steps_es, "load_es_cfg", lambda *args, **kwargs: cfg)
    monkeypatch.setattr(adapter_module, "Elasticsearch", client)
    args = (SimpleNamespace(primary_key="_id"), lambda _name, default=None: default,
            SimpleNamespace(config="test"))
    if not allowed:
        with pytest.raises(ValueError, match="managed ES quality requires strict TLS"):
            steps_es.resolve_es_connection(*args)
        assert not created
        return
    adapter, _ = steps_es.resolve_es_connection(*args)
    adapter.open_quality_transport()
    assert len(created) == 2
    assert all(item["verify_certs"] is True and item["ssl_assert_hostname"] is None
               for item in created)
    assert created[1]["max_retries"] == 0 and created[1]["retry_on_timeout"] is False


class FakeIndices:
    def __init__(self):
        self.mappings = {"source": {}, "target": {}}
        self.put_calls = []

    def exists(self, index):
        return index in self.mappings

    def create(self, index, body):
        self.mappings[index] = dict(body["mappings"].get("properties", {}))

    def get_mapping(self, index):
        return {index: {"mappings": {"properties": self.mappings[index]}}}

    def put_mapping(self, index, body):
        self.put_calls.append((index, body))
        self.mappings[index].update(body.get("properties", {}))


def test_ensure_schemas_applies_configured_mapping_through_adapter(tmp_path):
    mapping_file = tmp_path / "mapping.json"
    mapping_file.write_text(
        json.dumps({"properties": {"configured_field": {"type": "keyword"}}}),
        encoding="utf-8",
    )
    indices = FakeIndices()
    adapter = ElasticsearchAdapter(
        {
            "src_index": "source",
            "tgt_index": "target",
            "es_apply_mapping": True,
            "mapping_file": str(mapping_file),
            "rerun": {},
        }
    )
    adapter.es = SimpleNamespace(indices=indices)
    ctx = SimpleNamespace(
        output_col="analysis",
        es_output_type="OBJECT",
        es_meta_type="OBJECT",
        es_writeback_rules=[],
    )

    steps_es.ensure_schemas_es(ctx, adapter, columns=[])

    assert indices.put_calls[0] == (
        "target",
        {"properties": {"configured_field": {"type": "keyword"}}},
    )
    assert indices.mappings["target"]["configured_field"] == {"type": "keyword"}
    # The existing fallback behavior remains active alongside predefined mappings.
    assert indices.mappings["target"]["analysis"] == {"type": "object"}
    assert indices.mappings["target"]["analysis_meta"]["type"] == "object"
