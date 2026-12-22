"""Measure a full cache hit with five jobs, excluding database and network time.

A deterministic embedding adapter makes the two paths comparable. Only the old
path re-embeds the same six texts after lookup. No artificial sleeps.
"""
import json
import statistics
import sys
import time
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from conftest import PROFILE, FakeServices, fake_embed, make_jobs
from agents.agent.job_discovery import search_cache
from agents.agent.matcher import match_jobs
from agents.graph.state import AgentContext


def run(n=200):
    jobs = make_jobs("Cached (demo)", 5)
    vectors = fake_embed([f"{j['title']}. {j['description']}" for j in jobs])
    services = FakeServices().as_services()
    times = {False: [], True: []}
    counts = {}
    for i in range(n + 10):
        results = []
        for reuse in ([True, False] if i % 2 else [False, True]):
            calls = []
            def embed(texts):
                calls.append(len(texts))
                return fake_embed(texts)

            def search(query, limit):
                scores = vectors @ query
                return [dict(job, _similarity=float(score)) if reuse else dict(job)
                        for job, score in zip(jobs[:limit], scores)]

            ctx = AgentContext(services=replace(services, embed=embed, vector_search=search))
            state = {"parsed_resume": PROFILE}
            start = time.perf_counter_ns()
            state.update(search_cache(state, ctx))
            results.append(match_jobs(state, ctx))
            elapsed = (time.perf_counter_ns() - start) / 1000
            assert calls == ([1] if reuse else [1, 6])
            counts[reuse] = {"requests": len(calls), "texts": sum(calls)}
            if i >= 10:
                times[reuse].append(elapsed)
        assert results[0] == results[1] and len(results[0]["ranked_jobs"]) == 5
    return {"pairs": n, "identical_rankings": n,
            "before": dict(counts[False], median_us=statistics.median(times[False])),
            "after": dict(counts[True], median_us=statistics.median(times[True]))}


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
