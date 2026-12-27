"""Real owner isolation and legacy backfill against one disposable loopback Qdrant."""
from contextlib import contextmanager
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import time
from uuid import uuid4

import pytest
from qdrant_client import QdrantClient
from qdrant_client.models import PointStruct, VectorParams, Distance

from app.core import qdrant


@pytest.fixture(scope='module')
def vector_server():
    docker_ready = shutil.which('docker') and subprocess.run(['docker', 'info'], capture_output=True).returncode == 0
    # Keep missing Docker an error in CI so a green run proves this test ran.
    if not docker_ready and not os.environ.get('GITHUB_ACTIONS'):
        pytest.skip('Docker is not running; owner isolation needs a disposable Qdrant')
    name = f'autocoach-doors-qdrant-{uuid4().hex[:10]}'
    subprocess.run(['docker','run','--detach','--rm','--name',name,'--publish','127.0.0.1::6333','qdrant/qdrant'], capture_output=True, check=True)
    try:
        mapping = subprocess.check_output(['docker','port',name,'6333/tcp'], text=True).strip()
        client = QdrantClient(url=f'http://127.0.0.1:{mapping.rsplit(":",1)[1]}', timeout=3)
        deadline = time.monotonic() + 30
        while True:
            try:
                client.get_collections()
                break
            except Exception:
                if time.monotonic() > deadline: raise
                time.sleep(0.1)
        yield client
        client.close()
    finally:
        subprocess.run(['docker','rm','--force','--volumes',name], capture_output=True, check=True)


def test_real_owner_isolation_indexes_and_repeat_safe_backfill(vector_server, monkeypatch):
    client = vector_server
    collection = 'doors_owner_proof'
    client.create_collection(collection, vectors_config=VectorParams(size=3, distance=Distance.COSINE))
    monkeypatch.setattr(qdrant, 'qdrant_client', client)
    qdrant.ensure_collection_exists(collection)
    qdrant.ensure_collection_exists(collection)
    assert {'user_id','document_id'} <= set(client.get_collection(collection).payload_schema)
    document, owner, other = [str(uuid4()) for _ in range(3)]
    point_ids = qdrant.store_vectors(document, [{'content':'private source','chunk_index':0}], [[1.,0.,0.]], collection, user_id=owner)
    assert qdrant.search_vectors([1.,0.,0.], document, collection_name=collection, user_id=other) == []
    assert len(qdrant.search_vectors([1.,0.,0.], document, collection_name=collection, user_id=owner)) == 1
    qdrant.delete_document_vectors(document, collection, user_id=other)
    assert client.count(collection).count == 1
    legacy = str(uuid4())
    client.upsert(collection, points=[PointStruct(id=legacy, vector=[0.,1.,0.], payload={'document_id': document})], wait=True)
    script = Path(__file__).resolve().parents[1] / 'scripts/backfill_vector_owner.py'
    spec = importlib.util.spec_from_file_location('doors_backfill', script)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    docs = [{'id':document,'user_id':owner}]
    dry = module.backfill(dry_run=True, client=client, documents=docs, collection=collection)
    assert dry == {'documents':1,'points':2,'would_change':1}
    assert client.retrieve(collection, [legacy])[0].payload.get('user_id') is None
    applied = module.backfill(dry_run=False, client=client, documents=docs, collection=collection)
    assert applied == {'documents':1,'points':2,'changed':1}
    assert client.retrieve(collection, [legacy])[0].payload['user_id'] == owner
    assert module.backfill(dry_run=False, client=client, documents=docs, collection=collection)['changed'] == 0
    qdrant.delete_user_vectors(owner, collection)
    assert client.count(collection).count == 0
