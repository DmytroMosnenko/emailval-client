import re
from pathlib import Path

import httpx
import pytest
import respx

import emailval
from emailval import AsyncEmailValidator, EmailValidator

BASE = "https://api.emailval.net"
OK = {"results": [{"email": "a@e.com", "score": 100, "valid_syntax": True}],
      "meta": {"processed": 1, "valid_count": 1, "invalid_count": 0, "duration_ms": 1}}


def test_version_matches_pyproject():
    """__version__ lives in emailval/_version.py and pyproject.toml — they must never drift apart."""
    pyproject = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(rf'^version\s*=\s*"{re.escape(emailval.__version__)}"', pyproject, re.M)


@respx.mock
def test_sync_requests_carry_the_emailval_user_agent():
    route = respx.post(f"{BASE}/v1/validate").mock(return_value=httpx.Response(200, json=OK))
    EmailValidator(api_key="k").validate(["a@e.com"])

    ua = route.calls[0].request.headers["User-Agent"]
    assert ua.startswith(f"emailval-client/{emailval.__version__} ")
    assert f"python-httpx/{httpx.__version__}" in ua
    assert route.calls[0].request.headers["Authorization"] == "Bearer k"     # still sent


@respx.mock
def test_job_requests_carry_it_too():
    route = respx.get(f"{BASE}/v1/jobs/job_1").mock(
        return_value=httpx.Response(200, json={"status": "running", "processed": 0, "total": 1}))
    EmailValidator(api_key="k").get_job("job_1")
    assert route.calls[0].request.headers["User-Agent"].startswith("emailval-client/")


@pytest.mark.asyncio
@respx.mock
async def test_async_requests_carry_the_emailval_user_agent():
    route = respx.post(f"{BASE}/v1/validate").mock(return_value=httpx.Response(200, json=OK))
    async with AsyncEmailValidator(api_key="k") as ev:
        await ev.validate(["a@e.com"])
    assert route.calls[0].request.headers["User-Agent"].startswith(f"emailval-client/{emailval.__version__} ")
