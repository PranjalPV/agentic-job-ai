from dataclasses import replace

import pytest

from agents.agent.cover_letter import review_cover_letter
from agents.agent.matcher import match_jobs, profile_text
from agents.graph.state import AgentContext
from agents.errors import InvalidLLMOutput
from conftest import PROFILE, fake_embed, make_jobs


def runtime(services):
    return AgentContext(services=services)


def test_cached_ranking_parity(fake):
    jobs = make_jobs("Cached (test)", 5)
    state = {"parsed_resume": PROFILE, "job_results": jobs}
    services = fake.as_services()
    expected = match_jobs(state, runtime(services))
    vectors = fake_embed([profile_text(PROFILE)] + [
        f"{job['title']}. {job['description']}" for job in jobs])
    for job, score in zip(jobs, vectors[1:] @ vectors[0]):
        job["_similarity"] = float(score)
    cached = replace(services, embed=lambda _: pytest.fail("redundant embedding"))
    assert match_jobs(state, runtime(cached)) == expected
    jobs[0]["_similarity"] = float("nan")
    assert match_jobs(state, runtime(services)) == expected


@pytest.mark.parametrize("score,approved", [(4, True), (5, True), (3, False),
                                            (None, False), (99, False), ("bad", False)])
def test_review_requires_valid_rating(fake, score, approved):
    review = lambda *_: {"approved": True, "score": score}
    state = {"parsed_resume": PROFILE, "job": make_jobs("test")[0], "draft": "Sample"}
    result = review_cover_letter(state, runtime(replace(fake.as_services(), llm_json=review)))
    assert result["approved"] is approved


def test_invalid_review_never_approves(fake):
    def broken(*args):
        raise InvalidLLMOutput("invalid")
    state = {"parsed_resume": PROFILE, "job": make_jobs("test")[0], "draft": "Sample"}
    result = review_cover_letter(state, runtime(replace(fake.as_services(), llm_json=broken)))
    assert result["approved"] is False
