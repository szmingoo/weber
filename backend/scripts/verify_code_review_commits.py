"""Check that a SHA is resolved only in the repository named in the draft."""
import asyncio
import sys
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.code_review import CodeReviewError, GitLabTarget
from app.services.code_review_commits import parse_commit_draft, resolve_commit


async def verify():
    full_sha = "abcd1234" * 5
    base = "https://gitlab.test/instance"
    target = GitLabTarget(base, ["team/*"])
    calls = []

    def respond(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/team/tools/repo-a/repository/commits/" + full_sha[:8]):
            return httpx.Response(200, json={"id": full_sha, "title": "Initial commit", "parent_ids": []})
        if request.url.path.endswith("/team/tools/repo-a/repository/commits/deadbeef"):
            # GitLab can resolve a hex-shaped branch name to an unrelated commit.
            return httpx.Response(200, json={"id": full_sha, "parent_ids": []})
        return httpx.Response(404)

    client = httpx.AsyncClient
    with patch("app.services.code_review.httpx.AsyncClient",
               side_effect=lambda **kw: client(transport=httpx.MockTransport(respond), **kw)):
        repo_a = f"{base}/team/tools/repo-a"
        _, sha, url = parse_commit_draft(repo_a + ".git", full_sha[:8].upper())
        assert sha == full_sha[:8] and url == f"{repo_a}/-/commit/{sha}" and not calls
        source = await resolve_commit(url, target, "test")
        assert source.head_sha == full_sha and source.base_sha == "" and source.clone_url == repo_a + ".git"
        assert calls == [f"/instance/api/v4/projects/team/tools/repo-a/repository/commits/{sha}"]

        for path, requested, expected_status in (("team/tools/repo-b", sha, 404),
                                                 ("team/tools/repo-a", "deadbeef", 404),
                                                 ("other/repo", sha, 403)):
            calls.clear()
            _, _, url = parse_commit_draft(f"{base}/{path}/", requested)
            try:
                await resolve_commit(url, target, "test")
            except CodeReviewError as exc:
                assert exc.status == expected_status
            else:
                raise AssertionError(f"Unexpected match in {path}")
            expected = [] if expected_status == 403 else [f"/instance/api/v4/projects/{path}/repository/commits/{requested}"]
            assert calls == expected
    print("Passed repository-scoped lookup, short SHA, wrong repository, hex branch and project scope")


if __name__ == "__main__":
    asyncio.run(verify())
