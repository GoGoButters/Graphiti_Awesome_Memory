"""
Backup / restore of memory groups.

Archive (tar.gz), format 2:

* ``metadata.json`` — ``{"format": 2, "created_at", "groups", "counts"}``
* ``nodes.jsonl``   — one ``{"labels", "props"}`` per line
* ``rels.jsonl``    — one ``{"type", "start", "start_label", "end", "end_label", "props"}`` per line

Everything that belongs to a group is exported verbatim: episodes, entities
(with extra labels and embeddings), communities and their state, pending
episodes, and all relationships between them (RELATES_TO, MENTIONS,
HAS_MEMBER, HAS_PENDING). Temporal values are tagged ``{"$dt": iso}`` so they
come back as Neo4j datetimes, not strings. Records are streamed to temporary
files, so the size of a group does not bound memory.

Restore always MERGEs: existing data is never deleted or overwritten.
Restoring a single-group archive into another group rewrites every uuid
deterministically (uuid5 of target + old uuid), so the copy never collides
with the original and re-running a restore is idempotent.

Format 1 archives (episodes/entities/edges.json, dates as strings, no
MENTIONS) are still restorable: dates are parsed back and MENTIONS links are
rebuilt from ``Episodic.entity_edges``.
"""

import io
import logging
import os
import tarfile
import tempfile
import uuid as uuid_lib
from datetime import date, datetime, timezone
# graphiti_client patches json.loads/dumps; use the codec classes directly
from json import JSONDecoder, JSONEncoder
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

from neo4j import AsyncDriver
from neo4j.time import Date as NeoDate, DateTime as NeoDateTime

from app.models.schemas import RestoreResponse

logger = logging.getLogger(__name__)

FORMAT = 2
BATCH = 500

_decoder = JSONDecoder()
_encoder = JSONEncoder(ensure_ascii=False, separators=(",", ":"))

# Label that identifies a node, in priority order, and the property that keys it.
_PRIMARY = [
    ("Episodic", "uuid"),
    ("Entity", "uuid"),
    ("Community", "uuid"),
    ("PendingEpisode", "uuid"),
    ("CommunityState", "group_id"),
    ("User", "id"),
]
_KEY_PROP = dict(_PRIMARY)

# Fields that format 1 exported as strings.
_TEMPORAL_FIELDS = ("created_at", "valid_at", "invalid_at", "expired_at", "reference_time")

# Transient community-build state: drafts are not exported, so neither is the
# pointer to them.
_STATE_TRANSIENT = ("build_id", "build_started_at")

_NODES_QUERY = """
MATCH (n)
WHERE NOT 'CommunityDraft' IN labels(n)
  AND (n.group_id IN $groups
       OR (n:PendingEpisode AND n.user_id IN $groups)
       OR (n:User AND n.id IN $groups))
RETURN labels(n) AS labels, properties(n) AS props
"""

_RELS_QUERY = """
MATCH (a)-[r]->(b)
WHERE NOT 'CommunityDraft' IN labels(a) AND NOT 'CommunityDraft' IN labels(b)
  AND (a.group_id IN $groups OR (a:User AND a.id IN $groups))
RETURN type(r) AS type, properties(r) AS props,
       labels(a) AS a_labels, a {.uuid, .id, .group_id} AS a_props,
       labels(b) AS b_labels, b {.uuid, .id, .group_id} AS b_props
"""


def primary_label(labels: Iterable[str]) -> Optional[str]:
    labels = set(labels)
    for label, _ in _PRIMARY:
        if label in labels:
            return label
    return None


def _node_key(labels: Iterable[str], props: Dict[str, Any]) -> Tuple[Optional[str], Any]:
    label = primary_label(labels)
    return label, (props.get(_KEY_PROP[label]) if label else None)


def encode_value(v: Any) -> Any:
    if isinstance(v, NeoDateTime):
        return {"$dt": v.to_native().isoformat()}
    if isinstance(v, datetime):
        return {"$dt": v.isoformat()}
    if isinstance(v, (NeoDate, date)):
        return {"$date": v.isoformat() if isinstance(v, date) else v.iso_format()}
    if isinstance(v, list):
        return [encode_value(x) for x in v]
    if isinstance(v, dict):
        return {k: encode_value(x) for k, x in v.items()}
    return v


def decode_value(v: Any) -> Any:
    if isinstance(v, dict):
        if len(v) == 1 and "$dt" in v:
            dt = datetime.fromisoformat(v["$dt"])
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        if len(v) == 1 and "$date" in v:
            return date.fromisoformat(v["$date"])
        return {k: decode_value(x) for k, x in v.items()}
    if isinstance(v, list):
        return [decode_value(x) for x in v]
    return v


def _parse_temporal(s: Any) -> Any:
    """Format 1 stored datetimes via toString(); 'null'/None stay None."""
    if not isinstance(s, str) or not s or s == "null":
        return None if s in (None, "", "null") else s
    try:
        # Neo4j toString may carry nanoseconds and a [zone id] suffix
        core = s.split("[", 1)[0]
        if "." in core:
            head, rest = core.split(".", 1)
            frac = ""
            while rest and rest[0].isdigit():
                frac, rest = frac + rest[0], rest[1:]
            core = f"{head}.{frac[:6]}{rest}"
        dt = datetime.fromisoformat(core.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return s


class _Remap:
    """Rewrites group ids and uuids when restoring a group under a new id."""

    def __init__(self, source: Optional[str], target: Optional[str]):
        self.source = source
        self.target = target
        self.active = bool(source and target and source != target)

    def uuid(self, u: Any) -> Any:
        if not self.active or not isinstance(u, str):
            return u
        return str(uuid_lib.uuid5(uuid_lib.NAMESPACE_URL, f"{self.target}:{u}"))

    def group(self, g: Any) -> Any:
        return self.target if self.active and g == self.source else g

    def node(self, labels: List[str], props: Dict[str, Any]) -> Dict[str, Any]:
        props = dict(props)
        label = primary_label(labels)
        if label == "CommunityState":
            for k in _STATE_TRANSIENT:
                props.pop(k, None)
        if not self.active:
            return props
        if "uuid" in props:
            props["uuid"] = self.uuid(props["uuid"])
        if "group_id" in props:
            props["group_id"] = self.group(props["group_id"])
        if label == "PendingEpisode" and "user_id" in props:
            props["user_id"] = self.group(props["user_id"])
        if label == "User" and "id" in props:
            props["id"] = self.group(props["id"])
        if label == "Episodic":
            if isinstance(props.get("entity_edges"), list):
                props["entity_edges"] = [self.uuid(u) for u in props["entity_edges"]]
            name = props.get("name")
            if isinstance(name, str) and name.startswith(f"{self.source}_"):
                props["name"] = f"{self.target}_" + name[len(self.source) + 1:]
        return props

    def rel(self, props: Dict[str, Any]) -> Dict[str, Any]:
        props = dict(props)
        if not self.active:
            return props
        for k in ("uuid", "source_node_uuid", "target_node_uuid"):
            if k in props:
                props[k] = self.uuid(props[k])
        if isinstance(props.get("episodes"), list):
            props["episodes"] = [self.uuid(u) for u in props["episodes"]]
        if "group_id" in props:
            props["group_id"] = self.group(props["group_id"])
        return props

    def key(self, label: str, key: Any) -> Any:
        if label == "User" or label == "CommunityState":
            return self.group(key)
        return self.uuid(key)


def _label_clause(labels: Iterable[str]) -> str:
    return "".join(f":`{l.replace('`', '')}`" for l in labels)


class BackupService:
    """Export and import memory groups (see module docstring)."""

    def __init__(self, driver: AsyncDriver):
        self.driver = driver

    # ------------------------------------------------------------------ export

    async def list_groups(self) -> List[str]:
        result = await self.driver.execute_query(
            """
            MATCH (n) WHERE (n:Episodic OR n:Entity) AND n.group_id IS NOT NULL
            RETURN DISTINCT n.group_id AS g ORDER BY g
            """
        )
        return [r["g"] for r in result.records]

    async def write_archive(self, groups: List[str], path: str) -> Dict[str, Any]:
        """Stream the groups into a tar.gz at ``path``; returns the metadata."""
        counts = {"nodes": 0, "rels": 0, "by_label": {}, "by_type": {}}
        with tempfile.TemporaryDirectory() as tmp:
            nodes_path = os.path.join(tmp, "nodes.jsonl")
            rels_path = os.path.join(tmp, "rels.jsonl")

            async with self.driver.session() as session:
                with open(nodes_path, "w", encoding="utf-8") as f:
                    result = await session.run(_NODES_QUERY, groups=groups)
                    async for rec in result:
                        labels = list(rec["labels"])
                        f.write(_encoder.encode({"labels": labels, "props": encode_value(dict(rec["props"]))}))
                        f.write("\n")
                        counts["nodes"] += 1
                        label = primary_label(labels) or "+".join(labels)
                        counts["by_label"][label] = counts["by_label"].get(label, 0) + 1

                with open(rels_path, "w", encoding="utf-8") as f:
                    result = await session.run(_RELS_QUERY, groups=groups)
                    async for rec in result:
                        a_label, a_key = _node_key(rec["a_labels"], rec["a_props"])
                        b_label, b_key = _node_key(rec["b_labels"], rec["b_props"])
                        if not a_label or not b_label:
                            continue
                        f.write(_encoder.encode({
                            "type": rec["type"],
                            "start": a_key, "start_label": a_label,
                            "end": b_key, "end_label": b_label,
                            "props": encode_value(dict(rec["props"])),
                        }))
                        f.write("\n")
                        counts["rels"] += 1
                        counts["by_type"][rec["type"]] = counts["by_type"].get(rec["type"], 0) + 1

            metadata = {
                "format": FORMAT,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "groups": groups,
                "counts": counts,
            }
            meta_bytes = _encoder.encode(metadata).encode("utf-8")
            with tarfile.open(path, "w:gz") as tar:
                info = tarfile.TarInfo("metadata.json")
                info.size = len(meta_bytes)
                tar.addfile(info, io.BytesIO(meta_bytes))
                tar.add(nodes_path, arcname="nodes.jsonl")
                tar.add(rels_path, arcname="rels.jsonl")

        logger.info(f"Backup of {groups} written to {path}: {counts['nodes']} nodes, {counts['rels']} rels")
        return metadata

    async def create_backup(self, user_id: str) -> bytes:
        """Single-group archive as bytes (kept for small callers and tests)."""
        with tempfile.NamedTemporaryFile(suffix=".tar.gz") as tmp:
            await self.write_archive([user_id], tmp.name)
            with open(tmp.name, "rb") as f:
                return f.read()

    # ----------------------------------------------------------------- restore

    async def restore_backup(
        self,
        archive_bytes: bytes = None,
        replace: bool = False,
        new_user_id: str = None,
        path: str = None,
    ) -> RestoreResponse:
        """
        Restore an archive (bytes or a file path). ``new_user_id`` restores a
        single-group archive under another group id. ``replace`` is ignored:
        restore never deletes.
        """
        try:
            fileobj = open(path, "rb") if path else io.BytesIO(archive_bytes)
            with fileobj, tarfile.open(fileobj=fileobj, mode="r:gz") as tar:
                metadata = _decoder.decode(tar.extractfile("metadata.json").read().decode("utf-8"))
                if metadata.get("format") == FORMAT:
                    groups = metadata.get("groups") or []
                    source = groups[0] if len(groups) == 1 else None
                    if new_user_id and not source:
                        raise ValueError("new_user_id needs a single-group archive")
                    remap = _Remap(source, new_user_id)
                    stats = await self._import(
                        self._iter_jsonl(tar, "nodes.jsonl"),
                        self._iter_jsonl(tar, "rels.jsonl"),
                        remap,
                    )
                    target_groups = [remap.group(g) for g in groups]
                else:
                    source = metadata["user_id"]
                    remap = _Remap(source, new_user_id)
                    nodes, rels = self._legacy_records(tar, source)
                    stats = await self._import(iter(nodes), iter(rels), remap)
                    target_groups = [remap.group(source)]

            target = ",".join(target_groups)
            return RestoreResponse(
                status="success",
                user_id=target,
                episodes_created=stats["by_label"].get("Episodic", 0),
                entities_created=stats["by_label"].get("Entity", 0),
                edges_created=stats["by_type"].get("RELATES_TO", 0),
                conflicts_skipped=stats["existing"],
                message=(
                    f"Restored into {target}: {stats['nodes']} nodes and {stats['rels']} "
                    f"relationships created, {stats['existing']} already present (MERGE, nothing deleted)"
                ),
            )
        except Exception as e:
            logger.error(f"Error restoring backup: {e}", exc_info=True)
            return RestoreResponse(status="error", user_id="unknown", message=f"Failed to restore backup: {e}")

    @staticmethod
    def _iter_jsonl(tar: tarfile.TarFile, name: str) -> Iterator[Dict[str, Any]]:
        f = tar.extractfile(name)
        for line in io.TextIOWrapper(f, encoding="utf-8"):
            line = line.strip()
            if line:
                yield decode_value(_decoder.decode(line))

    async def _import(self, nodes: Iterator[Dict], rels: Iterator[Dict], remap: _Remap) -> Dict[str, Any]:
        stats = {"nodes": 0, "rels": 0, "existing": 0, "by_label": {}, "by_type": {}}

        # Nodes, batched per label set so every query has static labels
        batches: Dict[Tuple[str, ...], List[Dict]] = {}
        for rec in nodes:
            labels = tuple(rec["labels"])
            if not primary_label(labels):
                continue
            batches.setdefault(labels, []).append(remap.node(list(labels), rec["props"]))
            if len(batches[labels]) >= BATCH:
                await self._merge_nodes(labels, batches.pop(labels), stats)
        for labels, rows in batches.items():
            await self._merge_nodes(labels, rows, stats)

        rbatches: Dict[Tuple[str, str, str], List[Dict]] = {}
        for rec in rels:
            key = (rec["type"], rec["start_label"], rec["end_label"])
            rbatches.setdefault(key, []).append({
                "s": remap.key(rec["start_label"], rec["start"]),
                "e": remap.key(rec["end_label"], rec["end"]),
                "props": remap.rel(rec["props"]),
            })
            if len(rbatches[key]) >= BATCH:
                await self._merge_rels(key, rbatches.pop(key), stats)
        for key, rows in rbatches.items():
            await self._merge_rels(key, rows, stats)

        logger.info(f"Restore stats: {stats}")
        return stats

    async def _merge_nodes(self, labels: Tuple[str, ...], rows: List[Dict], stats: Dict) -> None:
        label = primary_label(labels)
        key_prop = _KEY_PROP[label]
        extra = [l for l in labels if l != label]
        set_extra = f", n{_label_clause(extra)}" if extra else ""
        query = f"""
        UNWIND $rows AS row
        MERGE (n:`{label}` {{{key_prop}: row.{key_prop}}})
        ON CREATE SET n = row, n.__restored = true{set_extra}
        WITH n WHERE n.__restored = true
        REMOVE n.__restored
        RETURN count(n) AS created
        """
        result = await self.driver.execute_query(query, rows=rows)
        created = result.records[0]["created"] if result.records else 0
        stats["nodes"] += created
        stats["existing"] += len(rows) - created
        stats["by_label"][label] = stats["by_label"].get(label, 0) + created

    async def _merge_rels(self, key: Tuple[str, str, str], rows: List[Dict], stats: Dict) -> None:
        with_uuid = [r for r in rows if r["props"].get("uuid")]
        without = [r for r in rows if not r["props"].get("uuid")]
        if with_uuid:
            await self._merge_rel_batch(key, with_uuid, True, stats)
        if without:
            await self._merge_rel_batch(key, without, False, stats)

    async def _merge_rel_batch(self, key: Tuple[str, str, str], rows: List[Dict], by_uuid: bool, stats: Dict) -> None:
        # Keyed by uuid when there is one (parallel links between the same two
        # nodes are kept); otherwise by the whole property map.
        rtype, a_label, b_label = key
        rtype = rtype.replace("`", "")
        a_key, b_key = _KEY_PROP[a_label], _KEY_PROP[b_label]
        merge = (
            f"MERGE (a)-[r:`{rtype}` {{uuid: row.props.uuid}}]->(b)"
            if by_uuid
            else f"OPTIONAL MATCH (a)-[same:`{rtype}`]->(b) WHERE properties(same) = row.props\n"
            f"        WITH a, b, row, same WHERE same IS NULL\n"
            f"        CREATE (a)-[r:`{rtype}`]->(b)"
        )
        on_create = "ON CREATE SET r = row.props, r.__restored = true" if by_uuid else "SET r = row.props, r.__restored = true"
        query = f"""
        UNWIND $rows AS row
        MATCH (a:`{a_label}` {{{a_key}: row.s}})
        MATCH (b:`{b_label}` {{{b_key}: row.e}})
        {merge}
        {on_create}
        WITH r WHERE r.__restored = true
        REMOVE r.__restored
        RETURN count(r) AS created
        """
        result = await self.driver.execute_query(query, rows=rows)
        created = result.records[0]["created"] if result.records else 0
        stats["rels"] += created
        stats["existing"] += len(rows) - created
        stats["by_type"][rtype] = stats["by_type"].get(rtype, 0) + created

    # ----------------------------------------------------------- format 1 input

    @staticmethod
    def _legacy_records(tar: tarfile.TarFile, group: str) -> Tuple[List[Dict], List[Dict]]:
        def load(name: str) -> List[Dict]:
            f = tar.extractfile(name)
            content = f.read().decode("utf-8").strip() if f else ""
            return _decoder.decode(content) if content else []

        def fix_dates(props: Dict) -> Dict:
            props = {k: v for k, v in props.items() if v is not None}
            for k in _TEMPORAL_FIELDS:
                if k in props:
                    parsed = _parse_temporal(props[k])
                    if parsed is None:
                        props.pop(k)
                    else:
                        props[k] = parsed
            return props

        episodes, entities, edges = load("episodes.json"), load("entities.json"), load("edges.json")
        nodes, rels = [], []
        for ent in entities:
            props = fix_dates(ent)
            extra = [l for l in (props.get("labels") or []) if l != "Entity"]
            nodes.append({"labels": ["Entity"] + extra, "props": props})
        edge_ends: Dict[str, Tuple[str, str]] = {}
        for edge in edges:
            props = fix_dates(edge)
            src, dst = props.pop("source_uuid"), props.pop("target_uuid")
            rtype = props.pop("type", "RELATES_TO")
            props.setdefault("source_node_uuid", src)
            props.setdefault("target_node_uuid", dst)
            edge_ends[props["uuid"]] = (src, dst)
            rels.append({"type": rtype, "start": src, "start_label": "Entity",
                         "end": dst, "end_label": "Entity", "props": props})
        for ep in episodes:
            props = fix_dates(ep)
            nodes.append({"labels": ["Episodic"], "props": props})
            mentioned = set()
            for edge_uuid in props.get("entity_edges") or []:
                mentioned.update(edge_ends.get(edge_uuid, ()))
            for ent_uuid in mentioned:
                rels.append({
                    "type": "MENTIONS", "start": props["uuid"], "start_label": "Episodic",
                    "end": ent_uuid, "end_label": "Entity",
                    "props": {"uuid": str(uuid_lib.uuid5(uuid_lib.NAMESPACE_URL, f"{props['uuid']}>{ent_uuid}")),
                              "group_id": group, "created_at": props.get("created_at")},
                })
        return nodes, rels


# ---------------------------------------------------------------------------
# Stored backups (nightly instance backups with rotation)
# ---------------------------------------------------------------------------

def list_stored_backups(directory: str) -> List[Dict[str, Any]]:
    if not os.path.isdir(directory):
        return []
    out = []
    for name in sorted(os.listdir(directory), reverse=True):
        if name.endswith(".tar.gz"):
            st = os.stat(os.path.join(directory, name))
            out.append({
                "name": name,
                "size": st.st_size,
                "created_at": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(),
            })
    return out


async def write_instance_backup(service: BackupService, directory: str, keep: int) -> Dict[str, Any]:
    """Back up every group into ``directory`` and keep the newest ``keep`` archives."""
    os.makedirs(directory, exist_ok=True)
    groups = await service.list_groups()
    name = f"instance-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.tar.gz"
    final = os.path.join(directory, name)
    partial = final + ".partial"
    metadata = await service.write_archive(groups, partial)
    os.replace(partial, final)
    archives = [b["name"] for b in list_stored_backups(directory) if b["name"].startswith("instance-")]
    for old in archives[max(keep, 1):]:
        os.remove(os.path.join(directory, old))
    return {"name": name, "metadata": metadata}
