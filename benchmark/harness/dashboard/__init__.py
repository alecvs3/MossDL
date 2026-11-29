"""MossDL Benchmark Suite: a local browser dashboard for the benchmark harness.

    python -m harness.dashboard [--port 8770] [--no-browser]      (from benchmark/)

The dashboard only observes: it starts ``python -m harness.runner`` as a separate,
detached process and reads the files that process writes. Closing it never affects a run.
"""
