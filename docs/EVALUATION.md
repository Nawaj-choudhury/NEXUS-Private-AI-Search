
# Evaluation

NEXUS includes a small, project-specific retrieval benchmark for regression checks and comparing retrieval configurations. It is not evidence of general-world search quality.

The benchmark contains 10 queries and uses the indexed sample documents. Relevance labels currently cover `sample_ml.md`, `sample_security.txt`, and `sample_search.txt`. The indexed corpus also contains `sample_ai.txt`, which is not explicitly labelled as relevant in the current dataset.

Precision@3, Recall@3, and NDCG@3 are averaged across the evaluation queries at **k = 3**. MRR is the mean reciprocal rank of the first relevant result over the full deduplicated result list. Retrieved chunks are deduplicated by filename before document-level metrics are calculated.

| Method | Precision@3 | Recall@3 | MRR | NDCG@3 |
| --- | ---: | ---: | ---: | ---: |
| BM25 | 0.5167 | 0.9500 | 0.9000 | 0.9018 |
| Semantic | 0.3667 | 1.0000 | 0.9500 | 0.9693 |
| Hybrid | 0.3667 | 1.0000 | 0.9000 | 0.9324 |
| Hybrid + Reranker | 0.3667 | 1.0000 | 0.9500 | 0.9693 |

These values were reproduced in an isolated local evaluation using temporary databases and local model caches in offline mode. Identical aggregate scores do not establish that the methods rank every query identically or that reranking provides no benefit on other datasets.

## Reproducing the results

Warning: The evaluation runner initializes or may alter the configured SQLite database schemas. Always use disposable evaluation databases, not your actual application databases.

Prepare the sample index and required local models, then run:

```bash
python -m evaluation.run
```

The evaluation queries cover machine-learning, security, and document-search concepts in the project samples. Treat these results as a small regression baseline, not a broad performance claim.
