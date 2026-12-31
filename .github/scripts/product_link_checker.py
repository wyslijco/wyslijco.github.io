"""Check organization product links without inspecting page content."""

from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import logging
import os
from pathlib import Path
import sys
import time
from typing import Any, Iterable
from urllib.parse import quote, urlparse

import requests
import yaml


LOGGER = logging.getLogger(__name__)
REQUEST_TIMEOUT = 15
HOST_REQUEST_INTERVAL = 1
DEFAULT_RETRY_AFTER = 10
MIN_RETRY_AFTER = 5
MAX_RETRY_AFTER = 30
SKIPPED_HOST_SUFFIXES = ("allegro.pl",)
REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:133.0) "
        "Gecko/20100101 Firefox/133.0"
    )
}
GITHUB_API_URL = "https://api.github.com"


@dataclass(frozen=True)
class CheckResult:
    organization_name: str
    organization_slug: str | None
    product_name: str
    url: str
    status_code: int | None
    redirect_history: tuple[tuple[int, str], ...]
    final_url: str | None
    classification: str

    @property
    def reportable(self) -> bool:
        return self.classification in {"not_found", "server_error"}


def _valid_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def extract_products(records: Iterable[Any]) -> list[tuple[str, str | None, str, str]]:
    """Return valid product links with organization and product identity."""
    extracted = []
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            LOGGER.warning("Skipping malformed organization record at index %s", index)
            continue
        organization = record.get("nazwa")
        raw_slug = record.get("adres")
        slug_candidates = raw_slug if isinstance(raw_slug, list) else [raw_slug]
        slug = next(
            (
                candidate.strip()
                for candidate in slug_candidates
                if isinstance(candidate, str) and candidate.strip()
            ),
            None,
        )
        products = record.get("produkty")
        if not isinstance(organization, str) or not organization.strip():
            LOGGER.warning("Skipping organization at index %s: missing nazwa", index)
            continue
        if slug is None:
            LOGGER.warning("Organization %s has no canonical adres slug", organization)
        if not isinstance(products, list):
            LOGGER.warning("Organization %s has malformed produkty", organization)
            continue
        for product_index, product in enumerate(products):
            if not isinstance(product, dict):
                LOGGER.warning(
                    "Skipping malformed product %s for %s", product_index, organization
                )
                continue
            name, link = product.get("nazwa"), product.get("link")
            if not isinstance(name, str) or not name.strip():
                LOGGER.warning(
                    "Skipping product with missing nazwa for %s", organization
                )
                continue
            if not _valid_url(link):
                LOGGER.warning(
                    "Skipping malformed product URL for %s / %s: %r",
                    organization,
                    name,
                    link,
                )
                continue
            extracted.append((organization, slug, name, link))
    return extracted


def classify_status(status_code: int | None) -> str:
    if status_code == 200:
        return "working"
    if status_code == 404:
        return "not_found"
    if status_code is not None and 500 <= status_code <= 599:
        return "server_error"
    return "inconclusive"


def _is_skipped_host(host: str) -> bool:
    return any(
        host == suffix or host.endswith(f".{suffix}")
        for suffix in SKIPPED_HOST_SUFFIXES
    )


def _retry_after_seconds(value: Any, now: datetime) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        seconds = float(value)
    else:
        try:
            retry_at = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        seconds = (retry_at - now).total_seconds()
    if seconds < 0:
        seconds = 0
    return seconds


def check_product(
    organization_name: str,
    organization_slug: str | None,
    product_name: str,
    url: str,
    session: Any = requests,
    host_request_times: dict[str, float] | None = None,
    clock: Any = time.monotonic,
    sleeper: Any = time.sleep,
    wall_clock: Any = lambda: datetime.now(timezone.utc),
    blocked_hosts: set[str] | None = None,
) -> CheckResult:
    host_request_times = host_request_times if host_request_times is not None else {}
    blocked_hosts = blocked_hosts if blocked_hosts is not None else set()
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    if _is_skipped_host(host):
        LOGGER.info(
            "Skipping %s / %s (%s): host %s is excluded from automated checks",
            organization_name,
            product_name,
            url,
            host,
        )
        return CheckResult(
            organization_name,
            organization_slug,
            product_name,
            url,
            None,
            (),
            None,
            "skipped",
        )
    if host in blocked_hosts:
        return CheckResult(
            organization_name,
            organization_slug,
            product_name,
            url,
            None,
            (),
            None,
            "inconclusive",
        )
    try:
        attempts = 0
        blocked_host_after_response = False
        while True:
            wait = host_request_times.get(host, 0) - clock()
            if wait > 0:
                sleeper(wait)
            host_request_times[host] = clock() + HOST_REQUEST_INTERVAL
            response = session.get(
                url,
                headers=REQUEST_HEADERS,
                timeout=REQUEST_TIMEOUT,
                allow_redirects=True,
                stream=True,
            )
            try:
                history = tuple(
                    (item.status_code, item.url) for item in response.history
                )
                status = response.status_code
                final_url = response.url
                retry_after_header = (
                    response.headers.get("Retry-After") if status == 429 else None
                )
                retry_after = (
                    _retry_after_seconds(retry_after_header, wall_clock())
                    if status == 429
                    else None
                )
            finally:
                response.close()
            if status != 429:
                break
            if retry_after is not None and retry_after > MAX_RETRY_AFTER:
                blocked_hosts.add(host)
                blocked_host_after_response = True
                break
            if attempts:
                break
            if retry_after is None:
                retry_after = DEFAULT_RETRY_AFTER
            else:
                retry_after = max(retry_after, MIN_RETRY_AFTER)
            wait_seconds = max(retry_after, host_request_times[host] - clock(), 0)
            LOGGER.warning(
                "Retrying %s / %s (%s) after HTTP 429; "
                "Retry-After=%r; waiting %.3f seconds",
                organization_name,
                product_name,
                url,
                retry_after_header,
                wait_seconds,
            )
            sleeper(wait_seconds)
            attempts += 1
            # The next request was already spaced from the previous request.
            host_request_times[host] = clock()
        classification = classify_status(status)
        if classification == "inconclusive":
            if blocked_host_after_response:
                LOGGER.warning(
                    "Inconclusive response for %s / %s (%s): HTTP 429; "
                    "Retry-After=%r exceeds %s seconds, stopping checks for host %s",
                    organization_name,
                    product_name,
                    url,
                    retry_after_header,
                    MAX_RETRY_AFTER,
                    host,
                )
            else:
                LOGGER.warning(
                    "Inconclusive response for %s / %s (%s): HTTP %s",
                    organization_name,
                    product_name,
                    url,
                    status,
                )
    except requests.RequestException as error:
        LOGGER.warning(
            "Could not check %s / %s (%s): %s",
            organization_name,
            product_name,
            url,
            error,
        )
        history, status, final_url, classification = (), None, None, "inconclusive"
    return CheckResult(
        organization_name,
        organization_slug,
        product_name,
        url,
        status,
        history,
        final_url,
        classification,
    )


def check_records(
    records: Iterable[Any],
    session: Any = requests,
    clock: Any = time.monotonic,
    sleeper: Any = time.sleep,
    wall_clock: Any = lambda: datetime.now(timezone.utc),
) -> list[CheckResult]:
    host_request_times: dict[str, float] = {}
    blocked_hosts: set[str] = set()
    return [
        check_product(
            org,
            slug,
            product,
            url,
            session,
            host_request_times,
            clock,
            sleeper,
            wall_clock,
            blocked_hosts,
        )
        for org, slug, product, url in extract_products(records)
    ]


def load_organizations(paths: Iterable[str | Path]) -> list[Any]:
    records = []
    for path in paths:
        try:
            with open(path, encoding="utf-8") as source:
                record = yaml.safe_load(source)
            records.append(record)
        except (OSError, yaml.YAMLError) as error:
            LOGGER.warning("Could not load organization YAML %s: %s", path, error)
    return records


def _markdown_text(value: str) -> str:
    """Escape Markdown punctuation in link labels and plain text."""
    return "".join(
        f"\\{char}" if char in r"\`*_{}[]<>#+-.!|()" else char for char in value
    )


def _markdown_url(value: str) -> str:
    """Encode characters that could terminate or alter an inline link."""
    return quote(value, safe=":/?#[]@!$&'*,;=%")


def _markdown_link(label: str, url: str) -> str:
    return f"[{_markdown_text(label)}](<{_markdown_url(url)}>)"


def render_issue_body(
    results: Iterable[CheckResult], repository: str, run_id: str | int
) -> str:
    """Render reportable product checks as a deterministic aggregate issue body."""
    reportable = [result for result in results if result.reportable]
    run_url = f"https://github.com/{repository}/actions/runs/{run_id}"
    lines = [
        "Product link check results",
        "",
        f"Workflow run: {_markdown_link('View this Actions run', run_url)}",
    ]
    grouped: dict[str, list[CheckResult]] = {}
    for result in reportable:
        grouped.setdefault(result.organization_name, []).append(result)

    for organization in sorted(grouped, key=str.casefold):
        slug = next(
            (
                item.organization_slug
                for item in grouped[organization]
                if item.organization_slug
            ),
            None,
        )
        heading = _markdown_text(organization)
        if slug:
            heading = _markdown_link(
                organization, f"https://wyslij.co/{quote(slug, safe='')}/"
            )
        lines.extend(("", f"## {heading}"))
        for result in sorted(
            grouped[organization],
            key=lambda item: (item.product_name.casefold(), item.url),
        ):
            if result.status_code is None:
                continue
            if result.status_code == 404:
                description = "HTTP 404 — listing returned not found."
            else:
                description = (
                    f"HTTP {result.status_code} — server error; this does not establish "
                    "that the listing is permanently unavailable."
                )
            lines.extend(
                (
                    "",
                    f"- {_markdown_link(result.product_name, result.url)} — {description}",
                )
            )
            for status, url in result.redirect_history:
                lines.append(f"  - Redirect (HTTP {status}): <{_markdown_url(url)}>")
            if result.final_url:
                lines.append(f"  - Final URL: <{_markdown_url(result.final_url)}>")
    return "\n".join(lines)


def publish_results(
    results: Iterable[CheckResult],
    repository: str,
    run_id: str,
    token: str,
    session: Any = requests,
    run_date: datetime | None = None,
) -> bool:
    """Create one aggregate issue if any result is reportable."""
    reportable = [result for result in results if result.reportable]
    if not reportable:
        return False

    date = run_date or datetime.now(timezone.utc)
    title = f"Weryfikacja linków - {date.astimezone(timezone.utc):%Y-%m-%d}"
    body = render_issue_body(reportable, repository, run_id)
    response = session.post(
        f"{GITHUB_API_URL}/repos/{repository}/issues",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        json={"title": title, "body": body},
        timeout=REQUEST_TIMEOUT,
    )
    if not 200 <= response.status_code < 300:
        raise RuntimeError(
            f"GitHub issue creation failed with HTTP {response.status_code}"
        )
    return True


def main() -> int:
    repository = os.environ.get("GITHUB_REPOSITORY")
    run_id = os.environ.get("GITHUB_RUN_ID")
    token = os.environ.get("GITHUB_TOKEN")
    missing = [
        name
        for name, value in (
            ("GITHUB_REPOSITORY", repository),
            ("GITHUB_RUN_ID", run_id),
            ("GITHUB_TOKEN", token),
        )
        if not value
    ]
    if missing:
        print(
            f"Missing required environment variable(s): {', '.join(missing)}",
            file=sys.stderr,
        )
        return 2

    paths = sorted(Path("organizations").glob("*.yaml"))
    results = check_records(load_organizations(paths))
    try:
        created = publish_results(results, repository, run_id, token)
    except (requests.RequestException, RuntimeError) as error:
        diagnostic = (
            str(error)
            if isinstance(error, RuntimeError)
            else f"GitHub issue creation request failed ({type(error).__name__})"
        )
        print(diagnostic, file=sys.stderr)
        return 1
    if created:
        LOGGER.info("Created aggregate product-link check issue")
    else:
        LOGGER.info("No reportable product-link findings")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
