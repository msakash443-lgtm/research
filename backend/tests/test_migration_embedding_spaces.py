"""The embedding cache upgrade keeps old research and never assigns legacy vectors a space."""

import uuid

import sqlalchemy as sa
from alembic import command


def test_embedding_space_upgrade_and_rollback_preserve_clustering_history(migrator):
    config, engine = migrator
    original = "20261223_0117"
    command.upgrade(config, original)
    owner, project, source, legacy, fresh, old_run, new_run = (uuid.uuid4() for _ in range(7))
    identity = {"owner": owner, "project": project, "source": source}
    cache_insert = "INSERT INTO source_embeddings (id, project_id, source_id, model, text_hash, dims, vector"
    cache_values = " VALUES (:id, :project, :source, 'model', :hash, 2, '[1, 0]'"
    run_insert = "INSERT INTO cluster_runs (id, project_id, model_id, k, seed, n_sources, created_by"
    run_values = " VALUES (:id, :project, 'model', 2, 0, 2, 'tester'"
    with engine.begin() as db:
        db.execute(sa.text("INSERT INTO users (id, email) VALUES (:owner, 'embedding-migration@example.test')"), identity)
        db.execute(sa.text("INSERT INTO projects (id, owner_id, title) VALUES (:project, :owner, 'Migration')"), identity)
        db.execute(sa.text(
            "INSERT INTO sources (id, project_id, title, source_type, metadata_verified) "
            "VALUES (:source, :project, 'Paper', 'article', false)"
        ), identity)
        db.execute(sa.text(cache_insert + ")" + cache_values + ")"), {**identity, "id": legacy, "hash": "a" * 64})
        db.execute(sa.text(run_insert + ")" + run_values + ")"), {**identity, "id": old_run})

    command.upgrade(config, "head")
    with engine.begin() as db:
        assert db.execute(sa.text("SELECT id, embedding_space_id FROM source_embeddings")).one() == (legacy, None)
        assert db.execute(sa.text("SELECT id, embedding_space_id FROM cluster_runs")).one() == (old_run, None)
        space = "b" * 64
        db.execute(sa.text("INSERT INTO embedding_spaces (id, dims) VALUES (:space, 2)"), {"space": space})
        db.execute(sa.text(cache_insert + ", embedding_space_id)" + cache_values + ", :space)"),
                   {**identity, "id": fresh, "hash": "a" * 64, "space": space})
        db.execute(sa.text(run_insert + ", embedding_space_id)" + run_values + ", :space)"),
                   {**identity, "id": new_run, "space": space})

    command.downgrade(config, original)
    with engine.connect() as db:
        assert db.scalars(sa.text("SELECT id FROM source_embeddings")).all() == [legacy]
        assert set(db.scalars(sa.text("SELECT id FROM cluster_runs"))) == {old_run, new_run}

    command.upgrade(config, "head")
    command.check(config)
