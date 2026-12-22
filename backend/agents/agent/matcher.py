import numpy as np
from langgraph.graph import END
from langgraph.types import Send

from agents.graph.runtime import Runtime, get_runtime
from agents.agent.job_discovery import profile_text, search_queries
from agents.utils import emit_progress, logger


def dedupe_jobs(jobs):
    """Drop jobs without a description and repeats of the same title + company."""
    unique = {}
    for job in jobs:
        if not job.get("description") or not job.get("title"):
            continue
        key = (job["title"].strip().lower(), (job.get("company") or "").strip().lower())
        unique.setdefault(key, job)
    return list(unique.values())


def match_jobs(state, runtime: Runtime = None):
    """
    LangGraph node:
    Rank all jobs found so far against the resume profile (local embeddings)
    """
    r = get_runtime(runtime)
    jobs = dedupe_jobs(state.get("job_results", []))
    if not jobs:
        emit_progress("No jobs found yet", stage="match")
        return {"ranked_jobs": []}

    # pgvector already compared these jobs to this exact profile. For partial
    # hits or older cache adapters, rerank the whole batch in one embedding space.
    if all((job.get("source") or "").startswith("Cached (")
           and isinstance(job.get("_similarity"), (int, float))
           and -1.00001 <= job["_similarity"] <= 1.00001 for job in jobs):
        scores = np.asarray([job["_similarity"] for job in jobs])
        vectors = None
    else:
        vectors = np.asarray(r.context.services.embed(
            [profile_text(state["parsed_resume"])]
            + [f"{job['title']}. {job['description']}" for job in jobs]
        ))
        scores = vectors[1:] @ vectors[0]

    order = np.argsort(-scores)[: r.context.top_n_jobs]
    ranked = []
    for rank, idx in enumerate(order):
        job = dict(jobs[idx])
        job.pop("_similarity", None)
        job["id"] = rank
        job["score"] = round(float(scores[idx]), 4)
        ranked.append(job)

    # Save newly discovered live jobs into shared vector database cache
    if r.context.services.cache_jobs and vectors is not None:
        live_indices = [
            i for i, job in enumerate(jobs)
            if not (job.get("source") or "").startswith("Cached")
        ]
        if live_indices:
            live_jobs = [jobs[i] for i in live_indices]
            live_vectors = [vectors[i + 1] for i in live_indices]
            try:
                r.context.services.cache_jobs(live_jobs, live_vectors)
            except Exception as e:
                logger.info("Background cache write skipped: %s", e)

    emit_progress(f"Ranked {len(jobs)} jobs, keeping the top {len(ranked)}", stage="match")
    return {"ranked_jobs": ranked}


def route_after_matching(state, runtime: Runtime = None):
    """
    Conditional edge:
    - too few matches and attempts left -> search again with a broader query
    - no matches at all -> stop
    - otherwise -> analyze every top job in parallel
    """
    r = get_runtime(runtime)
    ranked = state.get("ranked_jobs", [])

    max_attempts = min(
        r.context.max_search_attempts,
        len(search_queries(state.get("parsed_resume", {}))),
    )
    if len(ranked) < r.context.min_jobs and state.get("search_attempts", 0) < max_attempts:
        return "build_search_query"

    if not ranked:
        return END

    return [
        Send("analyze_job", {"job": job, "parsed_resume": state["parsed_resume"]})
        for job in ranked
    ]
