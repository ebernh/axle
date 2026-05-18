from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from .models import RegistryCandidate

ACTIVE_REPO_URL = "https://github.com/modelcontextprotocol/servers"
ARCHIVED_REPO_URL = "https://github.com/modelcontextprotocol/servers-archived"
ACTIVE_README_URL = "https://raw.githubusercontent.com/modelcontextprotocol/servers/main/README.md"
ARCHIVED_README_URL = "https://raw.githubusercontent.com/modelcontextprotocol/servers-archived/main/README.md"
ACTIVE_RAW_BASE = "https://raw.githubusercontent.com/modelcontextprotocol/servers/main"
ARCHIVED_RAW_BASE = "https://raw.githubusercontent.com/modelcontextprotocol/servers-archived/main"

REFERENCE_BULLET_RE = re.compile(
    r"- \*\*\[(?P<title>[^\]]+)\]\((?P<link>[^)]+)\)\*\* - (?P<description>.+?)(?=(?:\s+- \*\*\[)|(?:\s+### Archived)|(?:\s+## )|\Z)",
    re.DOTALL,
)
@dataclass
class ReferenceEntry:
    title: str
    description: str
    source_kind: str
    path: str
    repo_url: str
    raw_base_url: str

    @property
    def slug(self) -> str:
        tail = self.path.rstrip("/").split("/")[-1]
        slug = tail.lower().replace("_", "-")
        if slug.endswith("-server"):
            slug = slug[: -len("-server")]
        return slug


class OfficialReferenceClient:
    def __init__(self, timeout_seconds: float = 10.0) -> None:
        self.timeout_seconds = timeout_seconds

    def list_servers(self) -> list[RegistryCandidate]:
        active_readme = self._get_text(ACTIVE_README_URL)
        archived_readme = self._get_text(ARCHIVED_README_URL)

        entries = [
            *parse_active_reference_entries(active_readme),
            *parse_archived_reference_entries(active_readme, archived_readme),
        ]

        candidates: list[RegistryCandidate] = []
        for entry in entries:
            package_manifest = self._get_package_manifest(entry)
            candidate = normalize_reference_entry(entry, package_manifest=package_manifest)
            if candidate is not None:
                candidates.append(candidate)
        return candidates

    def _get_package_manifest(self, entry: ReferenceEntry) -> dict[str, Any] | None:
        package_url = f"{entry.raw_base_url}/{entry.path}/package.json"
        try:
            return self._get_json(package_url)
        except RuntimeError:
            return None

    def _get_text(self, url: str) -> str:
        request = urllib.request.Request(
            url,
            method="GET",
            headers={"Accept": "text/plain", "User-Agent": "tool-memory-mcp/0.1.0"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                return response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Official reference request failed with HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Official reference request failed: {exc.reason}") from exc

    def _get_json(self, url: str) -> dict[str, Any]:
        return json.loads(self._get_text(url))


def parse_active_reference_entries(readme: str) -> list[ReferenceEntry]:
    section = _slice_section(readme, "## Reference Servers", "### Archived")
    entries: list[ReferenceEntry] = []
    for match in REFERENCE_BULLET_RE.finditer(section):
        link = match.group("link").strip()
        if not link.startswith("src/"):
            continue
        entries.append(
            ReferenceEntry(
                title=_clean_text(match.group("title")),
                description=_clean_text(match.group("description")),
                source_kind="reference_active",
                path=link.strip("/"),
                repo_url=f"{ACTIVE_REPO_URL}/tree/main/{link.strip('/')}",
                raw_base_url=ACTIVE_RAW_BASE,
            )
        )
    return entries


def parse_archived_reference_entries(active_readme: str, archived_readme: str) -> list[ReferenceEntry]:
    archived_section = _slice_section(active_readme, "### Archived", "## Third-Party Servers")
    archive_names = {slugify_reference_name(name) for name in _archived_reference_names(archived_readme)}
    entries: list[ReferenceEntry] = []
    for match in REFERENCE_BULLET_RE.finditer(archived_section):
        link = match.group("link").strip()
        if "servers-archived/tree/main/" not in link:
            continue
        path = link.split("/tree/main/", 1)[1].strip("/")
        slug = slugify_reference_name(match.group("title"))
        if archive_names and slug not in archive_names:
            continue
        entries.append(
            ReferenceEntry(
                title=_clean_text(match.group("title")),
                description=_clean_text(match.group("description")),
                source_kind="reference_archived",
                path=path,
                repo_url=link,
                raw_base_url=ARCHIVED_RAW_BASE,
            )
        )
    return entries


def normalize_reference_entry(
    entry: ReferenceEntry,
    *,
    package_manifest: dict[str, Any] | None,
) -> RegistryCandidate | None:
    package_name = None
    package_version = None
    package_description = None
    if isinstance(package_manifest, dict):
        name = package_manifest.get("name")
        if isinstance(name, str) and name:
            package_name = name
        version = package_manifest.get("version")
        if isinstance(version, str) and version:
            package_version = version
        description = package_manifest.get("description")
        if isinstance(description, str) and description:
            package_description = description

    registry_name = package_name or f"@modelcontextprotocol/server-{entry.slug}"
    raw: dict[str, Any] = {
        "reference": {
            "sourceKind": entry.source_kind,
            "title": entry.title,
            "description": entry.description,
            "repoUrl": entry.repo_url,
            "path": entry.path,
            "slug": entry.slug,
        }
    }
    if package_name:
        raw["server"] = {
            "packages": [
                {
                    "registryType": "npm",
                    "identifier": package_name,
                    "version": package_version,
                    "transport": {"type": "stdio"},
                    "environmentVariables": [],
                }
            ]
        }

    return RegistryCandidate(
        registry_name=registry_name,
        title=entry.title,
        description=package_description or entry.description,
        version=package_version,
        status="active" if entry.source_kind == "reference_active" else "archived",
        is_latest=entry.source_kind == "reference_active",
        transport_type=None,
        endpoint_url=None,
        homepage_url=entry.repo_url,
        repository_url=entry.repo_url,
        repository_source="github",
        repository_subfolder=entry.path,
        requires_auth=False,
        auth_hint=None,
        published_at=None,
        updated_at=None,
        discovery_source="reference",
        source_list=["reference"],
        canonical_source="reference",
        canonical_registry_name=registry_name,
        reference_source_kind=entry.source_kind,
        reference_package_name=package_name or registry_name,
        reference_slug=entry.slug,
        raw=raw,
    )


def slugify_reference_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def _slice_section(text: str, start_heading: str, end_heading: str) -> str:
    start = text.find(start_heading)
    if start < 0:
        return ""
    start += len(start_heading)
    end = text.find(end_heading, start)
    if end < 0:
        end = len(text)
    return text[start:end]


def _clean_text(value: str) -> str:
    return " ".join(value.replace("\n", " ").split())


def _archived_reference_names(readme: str) -> list[str]:
    marker = "historical reference:"
    start = readme.lower().find(marker)
    if start < 0:
        names: list[str] = []
        for line in readme.splitlines():
            stripped = line.strip()
            if stripped.startswith("- "):
                names.append(stripped[2:].strip())
        return names
    start += len(marker)
    end = readme.find("## Contributing", start)
    if end < 0:
        end = len(readme)
    body = " ".join(readme[start:end].split())
    names = [item.strip(" -.") for item in body.split(" - ") if item.strip(" -.")]
    return names
