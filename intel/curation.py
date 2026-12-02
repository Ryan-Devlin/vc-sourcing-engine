"""Workspace-scoped collections, bookmarks and saved searches."""

from __future__ import annotations

from typing import Any

from .util import dumps, loads, new_id, utc_now


def create_collection(conn, workspace_id: str, *, name: str, description: str = "", actor: str) -> dict[str, Any]:
    if not name.strip():
        raise ValueError("Collection name required")
    collection_id = new_id("col")
    conn.execute(
        "INSERT INTO collections(collection_id,workspace_id,name,description,created_by,created_at) VALUES (?,?,?,?,?,?)",
        (collection_id, workspace_id, name.strip(), description, actor, utc_now()))
    return {"collection_id": collection_id, "name": name.strip(), "description": description}


def _own_collection(conn, workspace_id: str, collection_id: str) -> None:
    if not conn.execute("SELECT 1 FROM collections WHERE collection_id=? AND workspace_id=?",
                        (collection_id, workspace_id)).fetchone():
        raise LookupError("Collection not found")


def list_collections(conn, workspace_id: str) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(
        "SELECT c.*, (SELECT count(*) FROM collection_items i WHERE i.collection_id=c.collection_id) AS items "
        "FROM collections c WHERE c.workspace_id=? ORDER BY c.created_at DESC", (workspace_id,))]


def add_item(conn, workspace_id: str, collection_id: str, *, entity_type: str, entity_id: str, note: str = "",
             actor: str) -> None:
    _own_collection(conn, workspace_id, collection_id)
    conn.execute(
        "INSERT INTO collection_items(collection_id,entity_type,entity_id,note,added_by,added_at) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(collection_id,entity_type,entity_id) DO UPDATE SET note=excluded.note",
        (collection_id, entity_type, entity_id, note, actor, utc_now()))


def remove_item(conn, workspace_id: str, collection_id: str, *, entity_type: str, entity_id: str) -> None:
    _own_collection(conn, workspace_id, collection_id)
    conn.execute("DELETE FROM collection_items WHERE collection_id=? AND entity_type=? AND entity_id=?",
                 (collection_id, entity_type, entity_id))


def collection_items(conn, workspace_id: str, collection_id: str) -> list[dict[str, Any]]:
    _own_collection(conn, workspace_id, collection_id)
    rows = conn.execute(
        "SELECT i.*, COALESCE(c.name, p.full_name) AS label FROM collection_items i "
        "LEFT JOIN companies c ON i.entity_type='company' AND c.company_id=i.entity_id "
        "LEFT JOIN people p ON i.entity_type='person' AND p.person_id=i.entity_id WHERE i.collection_id=? "
        "ORDER BY i.added_at DESC", (collection_id,)).fetchall()
    return [dict(r) for r in rows]


def save_search(conn, workspace_id: str, member_id: str, *, name: str, entity_type: str, query: dict[str, Any],
                shared: bool = False) -> dict[str, Any]:
    if entity_type not in {"company", "person"}:
        raise ValueError("entity_type must be company or person")
    from .queries import compile_filter

    compile_filter(entity_type, query.get("filters"), {"workspace_id": workspace_id})  # validate now, not at use
    search_id = new_id("srch")
    now = utc_now()
    conn.execute(
        "INSERT INTO saved_searches(search_id,workspace_id,member_id,name,entity_type,query_json,shared,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)", (search_id, workspace_id, member_id, name, entity_type, dumps(query), int(shared), now, now))
    return {"search_id": search_id, "name": name, "entity_type": entity_type, "query": query, "shared": shared}


def list_searches(conn, workspace_id: str, member_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM saved_searches WHERE workspace_id=? AND (member_id=? OR shared=1) ORDER BY updated_at DESC",
        (workspace_id, member_id)).fetchall()
    return [{**dict(r), "query": loads(r["query_json"], {}), "shared": bool(r["shared"])} for r in rows]


def delete_search(conn, workspace_id: str, member_id: str, search_id: str) -> None:
    cursor = conn.execute("DELETE FROM saved_searches WHERE search_id=? AND workspace_id=? AND member_id=?",
                          (search_id, workspace_id, member_id))
    if not cursor.rowcount:
        raise LookupError("Saved search not found")
