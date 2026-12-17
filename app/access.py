"""Authentication and document authorization. The SQLite ACL wins over vector metadata."""
import json
import os
from dataclasses import dataclass

import jwt
from fastapi import Header, HTTPException
from qdrant_client import models

from app.db import get_db_connection


@dataclass(frozen=True)
class Principal:
    tenant: str
    user: str
    roles: tuple[str, ...]


def signing_key():
    key = os.getenv("RAG_JWT_SECRET", "")
    if len(key.encode()) < 32:
        raise RuntimeError("Set RAG_JWT_SECRET to a random key of at least 32 bytes")
    return key


def identity(tenant, user, roles):
    tenants = os.getenv("RAG_TENANTS", "apex,northwind,helix").split(",")
    if tenant not in tenants or not isinstance(roles, list):
        raise ValueError("Invalid claims")
    for item in [tenant, user, *roles]:
        if not isinstance(item, str) or not item or item != item.strip().lower():
            raise ValueError("Expected a normalized identifier")
    return Principal(tenant, user, tuple(roles))


def authenticate(authorization: str | None = Header(default=None)):
    scheme, _, token = (authorization or "").partition(" ")
    try:
        if scheme.lower() != "bearer" or not token:
            raise ValueError
        claims = jwt.decode(token, signing_key(), algorithms=["HS256"],
                            options={"require": ["exp", "iat", "user_id", "tenant_id", "roles"]})
        start, end = claims["iat"], claims["exp"]
        if type(start) is not int or type(end) is not int or not 0 < end - start <= 900:
            raise ValueError
        return identity(claims["tenant_id"], claims["user_id"], claims["roles"])
    except (ValueError, TypeError, OverflowError, jwt.InvalidTokenError):
        raise HTTPException(401, "Valid bearer token required",
                            headers={"WWW-Authenticate": "Bearer"}) from None


def grants(raw, values):
    ids = json.loads(raw)
    if not isinstance(ids, list) or not all(isinstance(x, str) and x for x in ids):
        raise ValueError("Invalid grant list")
    return bool(set(ids).intersection(values))


def permitted(payload, row, principal):
    if not row or payload.get("tenant_id") != principal.tenant or row[0] != principal.tenant:
        return False
    if type(payload.get("acl_version")) is not int or payload["acl_version"] != row[3]:
        return False
    try:
        role = grants(row[1], principal.roles)
        user = grants(row[2], [principal.user])
        return role or user
    except (ValueError, TypeError):
        return False


def retrieve_authorized(client, collection, vector, limit, principal, request_id):
    def match(key, value):
        return models.FieldCondition(key=key, match=models.MatchValue(value=value))

    grants_filter = [match("allowed_users", principal.user)]
    if principal.roles:
        grants_filter.append(models.FieldCondition(
            key="allowed_roles", match=models.MatchAny(any=list(principal.roles))))
    scope = models.Filter(must=[match("tenant_id", principal.tenant),
                                models.Filter(should=grants_filter)])
    hits = client.query_points(collection_name=collection, query=vector,
                               query_filter=scope, limit=limit, with_payload=True).points
    ids = {(hit.payload or {}).get("document_id") for hit in hits
           if isinstance((hit.payload or {}).get("document_id"), str)}
    with get_db_connection() as db:
        acl = {}
        if ids:
            marks = ",".join("?" for _ in ids)
            rows = db.execute("SELECT document_id, tenant_id, allowed_roles, allowed_users, acl_version "
                              f"FROM documents_acl WHERE document_id IN ({marks})", tuple(ids))
            acl = {row[0]: row[1:] for row in rows}
        allowed = []
        for hit in hits:
            data = hit.payload or {}
            doc_id = data.get("document_id")
            if (isinstance(doc_id, str) and isinstance(data.get("text"), str)
                    and permitted(data, acl.get(doc_id), principal)):
                allowed.append(hit)
        # Audit before generation, without persisting private questions or answers.
        db.execute("INSERT INTO retrieval_audit(request_id,tenant_id,user_id,authorized_ids,dropped_count) "
                   "VALUES(?,?,?,?,?)", (request_id, principal.tenant, principal.user,
                   json.dumps([str(p.id) for p in allowed]), len(hits) - len(allowed)))
        db.commit()
    return allowed
