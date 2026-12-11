from __future__ import annotations

import base64
import json

import pytest

from github_mcp.models.outputs import RepoOverview
from github_mcp.pruners.files import prune_directory, prune_file
from github_mcp.pruners.issues import is_real_issue, prune_issue
from github_mcp.pruners.pulls import assess_risk, prune_pr_diff_summary, prune_pull_request
from github_mcp.pruners.repos import language_percentages, prune_repo_overview, prune_repo_summary
from github_mcp.tools._common import to_compact_json


def size(obj) -> int:
    return len(json.dumps(obj, separators=(",", ":")).encode())


def pruned_size(model) -> int:
    return len(to_compact_json(model.model_dump(mode="json")).encode())


# ------------------------------------------------------------------ repos
def test_repo_summary_drops_noise_and_shrinks(fx):
    raw = fx.body("search_repos")["items"][0]
    out = prune_repo_summary(raw)
    text = to_compact_json(out.model_dump(mode="json"))
    assert "api.github.com" not in text and "node_id" not in text and "avatar_url" not in text
    assert pruned_size(out) < size(raw) * 0.25


def test_repo_overview_open_issue_math_excludes_prs(fx):
    raw = fx.body("repo")
    out = prune_repo_overview(raw, languages=fx.body("languages"), open_pull_requests=3)
    assert out.open_issues == max(0, raw["open_issues_count"] - 3)
    assert out.open_pull_requests == 3
    RepoOverview.model_validate(out.model_dump())  # round-trips the schema


def test_repo_overview_without_pr_count_does_not_invent_issue_count(fx):
    out = prune_repo_overview(fx.body("repo"), languages=None, open_pull_requests=None)
    assert out.open_issues is None and out.languages_pct == {}


def test_repo_overview_shrinks_a_lot(fx):
    out = prune_repo_overview(fx.body("repo"), languages=fx.body("languages"), open_pull_requests=5)
    assert pruned_size(out) < size(fx.body("repo")) * 0.2


def test_language_percentages_fold_tail_into_other():
    pct = language_percentages({f"L{i}": 100 - i for i in range(8)}, top=3)
    assert list(pct)[-1] == "Other" and len(pct) == 4
    assert sum(pct.values()) == pytest.approx(100, abs=0.5)
    assert language_percentages({}) == {} and language_percentages({"A": 0}) == {}


# ------------------------------------------------------------------ issues
def test_issue_filter_removes_prs_and_keeps_real_issues(fx):
    raw = fx.body("issues_list")
    real = [i for i in raw if is_real_issue(i)]
    assert 0 < len(real) < len(raw)  # the live fixture really mixes both
    pr_numbers = {i["number"] for i in raw if not is_real_issue(i)}
    assert not pr_numbers & {i["number"] for i in real}


def test_issue_pruning_shrinks_and_flattens(fx):
    raw = [i for i in fx.body("issues_list") if is_real_issue(i)]
    pruned = [prune_issue(i) for i in raw]
    text = json.dumps([p.model_dump(mode="json", exclude_none=True) for p in pruned])
    assert "api.github.com" not in text and "reactions" not in text
    assert all(isinstance(lbl, str) for p in pruned for lbl in p.labels)
    assert sum(pruned_size(p) for p in pruned) < size(raw) * 0.25
    assert all(p.body_preview is None for p in pruned)  # opt-in only


def test_body_preview_is_collapsed_and_capped():
    raw = {"number": 1, "title": "t", "state": "open", "created_at": "x", "updated_at": "x",
           "html_url": "u", "body": ("word  \n" * 500)}
    preview = prune_issue(raw, include_body=True).body_preview
    assert len(preview) <= 300 and "\n" not in preview and preview.endswith("…")


# ------------------------------------------------------------------ pull requests
def test_pull_request_list_pruning(fx):
    raw = fx.body("pulls_list")
    pruned = [prune_pull_request(p) for p in raw]
    assert [p.number for p in pruned] == [p["number"] for p in raw]
    assert all(p.base and p.head for p in pruned)
    assert sum(pruned_size(p) for p in pruned) < size(raw) * 0.15


def test_pr_summary_uses_exact_totals_from_pr_detail(fx):
    pr, files = fx.body("pr_detail"), fx.body("pr_files")
    out = prune_pr_diff_summary(pr, files)
    assert out.files_changed == pr["changed_files"]
    assert (out.additions, out.deletions) == (pr["additions"], pr["deletions"])
    assert out.files_shown == len(files) and out.files_omitted == 0
    assert all(f.patch_excerpt is None for f in out.files)  # patches are opt-in


def test_pr_summary_patch_excerpt_is_capped(fx):
    out = prune_pr_diff_summary(fx.body("pr_detail"), fx.body("pr_files"),
                                include_patches=True, max_patch_chars=50)
    excerpts = [f.patch_excerpt for f in out.files if f.patch_excerpt]
    assert excerpts and all(len(e) <= 50 + len("\n…[patch truncated]") for e in excerpts)


def test_pr_summary_orders_by_change_size_and_reports_omitted():
    files = [{"filename": f"f{i}.py", "status": "modified", "additions": i, "deletions": 0, "changes": i}
             for i in range(1, 11)]
    pr = {"number": 1, "title": "t", "state": "open", "html_url": "u", "changed_files": 10,
          "additions": 55, "deletions": 0, "base": {"ref": "main"}, "head": {"ref": "x"}}
    out = prune_pr_diff_summary(pr, files, max_files=3)
    assert [f.filename for f in out.files] == ["f10.py", "f9.py", "f8.py"]
    assert out.files_shown == 3 and out.files_omitted == 7


def _f(name, adds=1):
    return {"filename": name, "additions": adds, "deletions": 0}


def test_risk_workflow_and_dependencies_and_env():
    notes = " ".join(assess_risk(
        [_f(".github/workflows/ci.yml"), _f("uv.lock"), _f("app/.env.production"), _f("db/migrations/001.sql")], 4, 0))
    assert "CI workflows" in notes and "dependency" in notes and ".env" in notes and "migration" in notes


def test_risk_flags_source_without_tests_only_when_true():
    assert any("no test" in n for n in assess_risk([_f("src/app.py")], 1, 0))
    assert not any("no test" in n for n in assess_risk([_f("src/app.py"), _f("tests/test_app.py")], 1, 0))
    assert not any("no test" in n for n in assess_risk([_f("README.md")], 1, 0))


def test_risk_size_thresholds():
    assert any("Very large" in n for n in assess_risk([_f("a.md")], 900, 200))
    assert any(n.startswith("Large") for n in assess_risk([_f("a.md")], 450, 0))
    assert not assess_risk([_f("a.md")], 10, 0)


# ------------------------------------------------------------------ files
def _file(content: bytes, **extra):
    return {"type": "file", "path": "a.txt", "size": len(content), "sha": "s", "encoding": "base64",
            "content": base64.b64encode(content).decode(), "download_url": "https://raw/x", **extra}


def test_text_file_decoded(fx):
    out = prune_file(fx.body("file_readme"), ref=None, max_chars=100_000)
    assert out.content and not out.truncated and not out.binary
    assert out.content.strip() == fx.body("readme_raw")["__text__"].strip()  # base64 path == raw path


def test_truncation_is_flagged_not_silent():
    out = prune_file(_file(b"x" * 1000), ref="main", max_chars=100)
    assert out.truncated and len(out.content) == 100 and "Truncated" in out.note and out.download_url


def test_binary_is_detected_and_refused():
    out = prune_file(_file(b"\x89PNG\r\n\x1a\n\x00\x00data"), ref=None, max_chars=100)
    assert out.binary and out.content is None


def test_over_1mb_file_has_no_inline_content():
    out = prune_file({"type": "file", "path": "big.bin", "size": 5_000_000, "encoding": "none",
                      "content": "", "download_url": "https://raw/big"}, ref=None, max_chars=100)
    assert out.truncated and out.content is None and out.download_url


def test_submodule_is_not_treated_as_file():
    out = prune_file({"type": "submodule", "path": "vendor/x", "size": 0}, ref=None, max_chars=10)
    assert out.type == "submodule" and out.content is None


def test_directory_listing_dirs_first_and_slim(fx):
    raw = fx.body("contents_root")
    out = prune_directory(raw, path="/", ref=None)
    types = [e.type for e in out.entries]
    assert types == sorted(types, key=lambda t: t != "dir")
    assert pruned_size(out) < size(raw) * 0.2