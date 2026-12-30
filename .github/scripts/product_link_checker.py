"""Check organization product links without inspecting page content."""

from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote, urlparse

import requests
import yaml


LOGGER = logging.getLogger(__name__)
REQUEST_TIMEOUT = 15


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
        slug = record.get("adres")
        products = record.get("produkty")
        if not isinstance(organization, str) or not organization.strip():
            LOGGER.warning("Skipping organization at index %s: missing nazwa", index)
            continue
        if not isinstance(slug, str) or not slug.strip():
            LOGGER.warning("Organization %s has no canonical adres slug", organization)
            slug = None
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


def check_product(
    organization_name: str,
    organization_slug: str | None,
    product_name: str,
    url: str,
    session: Any = requests,
) -> CheckResult:
    try:
        response = session.get(
            url, timeout=REQUEST_TIMEOUT, allow_redirects=True, stream=True
        )
        try:
            history = tuple((item.status_code, item.url) for item in response.history)
            status = response.status_code
            final_url = response.url
        finally:
            response.close()
        classification = classify_status(status)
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


def check_records(records: Iterable[Any], session: Any = requests) -> list[CheckResult]:
    return [
        check_product(org, slug, product, url, session)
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
