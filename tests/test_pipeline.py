import json

from papertrail import merge, pipeline
from papertrail.schema import Paper


def write(path, title, source):
    path.write_text(json.dumps(Paper(title=title, abstract="An abstract.", source=source).to_dict()) + "\n")


def test_topic_run_loads_only_its_own_collector_files(tmp_path, monkeypatch):
    # "graph" and "graph neural networks" are separate topics whose file names share a prefix
    write(tmp_path / "papers_graph_arxiv.jsonl", "Graph Paper", "arxiv")
    write(tmp_path / "papers_graph_openalex.jsonl", "Graph Paper Two", "openalex")
    write(tmp_path / "papers_graph_neural_networks_arxiv.jsonl", "GNN Paper", "arxiv")
    write(tmp_path / "papers_graph_neural_networks.jsonl", "GNN Merged Paper", "arxiv")

    loaded = {}

    def fake_build_table(papers, backfill=True):
        loaded["titles"] = [p.title for p in papers]
        return papers

    monkeypatch.setattr(merge, "DATA_DIR", tmp_path)
    monkeypatch.setattr(pipeline, "DATA_DIR", tmp_path)
    monkeypatch.setattr(pipeline, "build_table", fake_build_table)
    monkeypatch.setattr(pipeline, "save", lambda papers, filename: None)
    monkeypatch.setattr(pipeline, "build_index", lambda **kwargs: None)

    pipeline.run(10, skip=[], collect=False, topic="graph")

    # arXiv first, so its free PDF link wins when duplicates are merged
    assert loaded["titles"] == ["Graph Paper", "Graph Paper Two"]
