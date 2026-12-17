import os
import json
import uuid
from qdrant_client import QdrantClient
from qdrant_client.http.models import Distance, VectorParams, PointStruct
from dotenv import load_dotenv
load_dotenv()
from langchain_text_splitters import RecursiveCharacterTextSplitter

import sys
from pathlib import Path
REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(REPO_ROOT))
from app.db import get_db_connection, init_db

QDRANT_PATH = os.getenv("QDRANT_PATH", "qdrant_storage")
COLLECTION_NAME = os.getenv("COLLECTION_NAME", "chunks_v2")
CORPUS_VERSION = int(os.getenv("CORPUS_VERSION", "2"))
DATA_PATH = os.getenv("RAG_DATA_PATH", "data/seed_data.jsonl")
CHUNK_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_DNS, 'rag.chunks')

def main():
    from sentence_transformers import SentenceTransformer
    print("Initializing Qdrant client and embedding model...")
    from contextlib import closing
    with closing(QdrantClient(path=QDRANT_PATH)) as client:
        ingest(client, SentenceTransformer("all-MiniLM-L6-v2"))


def ingest(client, model):
    init_db()


    if not client.collection_exists(COLLECTION_NAME):
        client.create_collection(
            collection_name=COLLECTION_NAME,
            vectors_config=VectorParams(size=384, distance=Distance.COSINE)
        )

    print("Loading seed data...")
    documents = []
    with open(DATA_PATH, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                documents.append(json.loads(line))

    # We use roughly 500 tokens. Using RecursiveCharacterTextSplitter as a simple approximation
    # (assuming ~4 chars per token -> 2000 chars, 200 overlap)
    text_splitter = RecursiveCharacterTextSplitter(
        chunk_size=2000,
        chunk_overlap=200,
        length_function=len,
        is_separator_regex=False,
    )

    points = []
    seen = set()
    print("Chunking and embedding documents...")
    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        for doc in documents:
            chunks = text_splitter.create_documents([doc["content"]])

            # Only the bundled, synthetic corpus receives a default grant.
            seed = DATA_PATH == "data/seed_data.jsonl" and "tenant_id" not in doc
            tenant_id = "apex" if seed else doc["tenant_id"]
            classification = "public" if seed else doc["classification"]
            roles = ["reader"] if seed else doc["allowed_roles"]
            users = [] if seed else doc["allowed_users"]
            acl_version = 2 if seed else doc["acl_version"]
            if (not isinstance(doc["id"], str) or not doc["id"]
                    or not isinstance(tenant_id, str) or not tenant_id
                    or type(acl_version) is not int or acl_version < 1
                    or not isinstance(roles, list) or not isinstance(users, list)
                    or not all(isinstance(x, str) and x and x == x.strip().lower()
                               for x in roles + users)):
                raise ValueError("Invalid document ACL")
            allowed_roles, allowed_users = json.dumps(roles), json.dumps(users)
            if doc["id"] in seen:
                raise ValueError("Duplicate document ID")
            seen.add(doc["id"])
            previous = cursor.execute(
                "SELECT tenant_id, classification, allowed_roles, allowed_users, acl_version "
                "FROM documents_acl WHERE document_id=?", (doc["id"],)).fetchone()
            values = (tenant_id, classification, allowed_roles, allowed_users, acl_version)
            if previous and previous != values:
                if seed and previous != ("apex", "public", "[]", "[]", 1):
                    raise ValueError("Refusing to replace custom grants with seed grants")
                if previous[0] != tenant_id or acl_version <= previous[4]:
                    raise ValueError("Use globally unique IDs and increase acl_version for ACL changes")
            cursor.execute("INSERT OR REPLACE INTO documents_acl "
                           "(document_id, tenant_id, classification, allowed_roles, allowed_users, acl_version) "
                           "VALUES (?, ?, ?, ?, ?, ?)", (doc["id"], *values))

            for i, chunk in enumerate(chunks):
                chunk_id = str(uuid.uuid5(CHUNK_NAMESPACE, f"{doc['id']}:{i}"))
                text = chunk.page_content
                embedding = model.encode(text).tolist()

                payload = {
                    "document_id": doc["id"],
                    "tenant_id": tenant_id,
                    "classification": classification,
                    "allowed_roles": json.loads(allowed_roles),
                    "allowed_users": json.loads(allowed_users),
                    "acl_version": acl_version,
                    "text": text,
                    "corpus_version": CORPUS_VERSION
                }

                points.append(
                    PointStruct(
                        id=chunk_id,
                        vector=embedding,
                        payload=payload
                    )
                )
        conn.commit()

    print(f"Upserting {len(points)} points into Qdrant...")
    client.upsert(
        collection_name=COLLECTION_NAME,
        points=points
    )
    print("Ingestion complete.")

if __name__ == "__main__":
    main()
