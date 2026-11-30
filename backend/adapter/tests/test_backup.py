import io
import json
import tarfile
from datetime import datetime, timezone

from neo4j.time import DateTime as NeoDateTime

from app.services.backup_service import (
    BackupService,
    _Remap,
    _parse_temporal,
    decode_value,
    encode_value,
    primary_label,
)


def test_datetimes_survive_encoding():
    neo = NeoDateTime(2026, 11, 29, 16, 51, 7, 20071000, tzinfo=timezone.utc)
    encoded = json.loads(json.dumps(encode_value({"created_at": neo, "xs": [neo]})))
    decoded = decode_value(encoded)
    assert isinstance(decoded["created_at"], datetime)
    assert decoded["created_at"].tzinfo is not None
    assert decoded["created_at"] == datetime(2026, 11, 29, 16, 51, 7, 20071, tzinfo=timezone.utc)
    assert decoded["xs"][0] == decoded["created_at"]


def test_plain_values_untouched():
    props = {"fact_embedding": [0.1, -0.2], "name": "x", "n": 3, "flag": True}
    assert decode_value(encode_value(props)) == props


def test_parse_format1_strings():
    dt = _parse_temporal("2026-10-24T20:22:31.820968123Z")
    assert dt == datetime(2026, 10, 24, 20, 22, 31, 820968, tzinfo=timezone.utc)
    assert _parse_temporal("2026-10-24T20:22:31Z[Etc/UTC]").year == 2026
    assert _parse_temporal(None) is None
    assert _parse_temporal("null") is None


def test_primary_label_prefers_known_labels():
    assert primary_label(["Entity", "Person"]) == "Entity"
    assert primary_label(["Person", "Entity"]) == "Entity"
    assert primary_label(["CommunityDraft"]) is None


def test_remap_rewrites_group_and_uuids_consistently():
    r = _Remap("g1", "g2")
    ep = r.node(["Episodic"], {"uuid": "e1", "group_id": "g1", "name": "g1_2026", "entity_edges": ["r1"]})
    edge = r.rel({"uuid": "r1", "group_id": "g1", "episodes": ["e1"], "source_node_uuid": "n1", "target_node_uuid": "n2"})
    assert ep["group_id"] == "g2" and ep["name"] == "g2_2026"
    assert ep["uuid"] == edge["episodes"][0] != "e1"
    assert ep["entity_edges"][0] == edge["uuid"] != "r1"
    assert edge["source_node_uuid"] == r.key("Entity", "n1")
    assert r.key("User", "g1") == "g2"
    # deterministic: a second restore maps onto the same nodes
    assert _Remap("g1", "g2").uuid("e1") == ep["uuid"]


def test_remap_inactive_keeps_ids_but_drops_transient_state():
    r = _Remap("g1", None)
    assert r.node(["Entity"], {"uuid": "a", "group_id": "g1"}) == {"uuid": "a", "group_id": "g1"}
    state = r.node(["CommunityState"], {"group_id": "g1", "build_id": "b", "full_built_at": 1})
    assert "build_id" not in state and state["full_built_at"] == 1


def test_legacy_archive_rebuilds_mentions_and_dates():
    episodes = [{"uuid": "e1", "group_id": "g", "name": "g_1", "created_at": "2026-10-01T10:00:00Z",
                 "valid_at": "2026-10-01T10:00:00Z", "invalid_at": None, "entity_edges": ["r1"]}]
    entities = [{"uuid": "a", "group_id": "g", "name": "A", "labels": ["Entity", "Person"],
                 "created_at": "2026-10-01T10:00:00Z"}]
    edges = [{"uuid": "r1", "type": "RELATES_TO", "group_id": "g", "source_uuid": "a", "target_uuid": "b",
              "fact": "A knows B", "created_at": "2026-10-01T10:00:00Z", "valid_at": "2026-10-01T10:00:00Z",
              "invalid_at": None, "expired_at": None, "episodes": ["e1"]}]
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in [("episodes.json", episodes), ("entities.json", entities), ("edges.json", edges)]:
            raw = json.dumps(data).encode()
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
    buf.seek(0)
    with tarfile.open(fileobj=buf, mode="r:gz") as tar:
        nodes, rels = BackupService._legacy_records(tar, "g")

    entity = next(n for n in nodes if n["labels"][0] == "Entity")
    assert entity["labels"] == ["Entity", "Person"]
    assert isinstance(entity["props"]["created_at"], datetime)
    rel = next(r for r in rels if r["type"] == "RELATES_TO")
    assert "invalid_at" not in rel["props"] and rel["props"]["source_node_uuid"] == "a"
    mentions = sorted(r["end"] for r in rels if r["type"] == "MENTIONS")
    assert mentions == ["a", "b"]
