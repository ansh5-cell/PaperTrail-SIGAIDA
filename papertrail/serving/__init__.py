"""The serving path: search without torch or Chroma, for a deploy that has to stay small.

On a laptop, search runs sentence-transformers on torch against a Chroma database. Installed on
Linux that is about 2 GB, four times what a Vercel function may hold. This package does the same
search with the same two models in ONNX form (onnxruntime), the index as a matrix of vectors plus
a JSON file of metadata, and a numpy dot product in place of Chroma.

    index.py         reads the exported index and answers queries the way a Chroma collection does
    models.py        the two models on onnxruntime: embed() and rerank_scores()
    export.py        laptop only: writes serving/index/ from the Chroma database
    fetch_models.py  downloads the two ONNX files at a pinned revision and checks their SHA-256

papertrail/search.py is the only caller, and everything after "get the candidates" (widening,
reranking, dedupe, the response shape) is the same code for both paths. config.SEARCH_BACKEND
chooses: "chroma" on a laptop, "onnx" on Vercel.
"""
