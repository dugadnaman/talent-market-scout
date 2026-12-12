from datetime import UTC, datetime

import pytest

from scout.brief import compose
from scout.metrics import aggregate
from scout.models import QA, Attempt, Plan, Posting, Query, Scope
from scout.render import markdown
from scout.report import BatchResult, Extraction, Notes
from scout.samples import SampleError, main, validate_sample


def _sample(root, *, qa=(), name="clear"):
    post = Posting(
        id="sample-ad", title="Analyst", place="Chicago", snippet="SQL skills"
    )
    as_of = datetime(2026, 12, 12, tzinfo=UTC)
    stats = aggregate(
        [post],
        {0: BatchResult(index=0, rows=[Extraction(id=post.id, skills=["SQL"])])},
        as_of,
        "USD",
    )
    query = Query(title="Analyst", location="Chicago", country="us", days=30, page=1)
    plan = Plan(
        titles=[query.title],
        location=query.location,
        country=query.country,
        days=query.days,
        target=30,
    )
    notes = Notes(
        as_of=as_of,
        scope=Scope(role="Analyst", location="Chicago", country="us"),
        qa=list(qa),
        plans=[plan],
        attempts=[Attempt(query=query, received=1, added=1)],
        fetched=1,
        matched=1,
        analysed=1,
        warnings=[],
        assumptions=[],
    )
    brief = compose(stats, None, notes)
    path = root / name
    path.mkdir()
    (path / "brief.json").write_text(brief.model_dump_json(), encoding="utf-8")
    (path / "brief.md").write_text(markdown(brief), encoding="utf-8")
    return path, brief


def test_validates_both_sample_paths(tmp_path, capsys):
    _sample(tmp_path)
    _sample(
        tmp_path,
        name="ambiguous",
        qa=[QA(question="Which analyst?", answer="Data Analyst")],
    )
    assert main([str(tmp_path)]) == 0
    output = capsys.readouterr().out
    assert "clear: valid" in output and "ambiguous: valid" in output


def test_missing_sample_returns_nonzero(tmp_path):
    _sample(tmp_path)
    assert main([str(tmp_path)]) == 1


def test_wrong_history_and_divergent_markdown_fail(tmp_path):
    path, _ = _sample(tmp_path)
    with pytest.raises(SampleError, match="clarification history"):
        validate_sample(path, ambiguous=True)
    (path / "brief.md").write_text("Forged", encoding="utf-8")
    with pytest.raises(SampleError, match="Markdown does not match"):
        validate_sample(path, ambiguous=False)


@pytest.mark.parametrize(
    ("field", "value", "match"),
    [
        ("fetched", 25, "counts must reconcile"),
        ("source_url", "https://unverified.example/", "approved Adzuna source"),
    ],
)
def test_rejects_unverified_attribution_and_inconsistent_counts(
    tmp_path, field, value, match
):
    path, brief = _sample(tmp_path)
    altered = brief.model_copy(
        update={"notes": brief.notes.model_copy(update={field: value})}
    )
    (path / "brief.json").write_text(altered.model_dump_json(), encoding="utf-8")
    (path / "brief.md").write_text(markdown(altered), encoding="utf-8")

    with pytest.raises(SampleError, match=match):
        validate_sample(path, ambiguous=False)


def test_rejects_credentials_without_echoing_them(tmp_path):
    path, _ = _sample(tmp_path)
    secret = "a-configured-secret"
    (path / "brief.md").write_text(secret, encoding="utf-8")
    with pytest.raises(SampleError, match="configured credential") as exc:
        validate_sample(path, ambiguous=False, secrets=[secret])
    assert secret not in str(exc.value)
