#!/usr/bin/env python3
"""Build and validate the SignalMerge release.json image digest manifest."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
IMAGE_NAMES = (
    "analysis-service",
    "report-service",
    "migrate",
    "gateway",
)
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
GIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def validate_digest(digest: str, label: str) -> str:
    value = digest.strip()
    if not DIGEST_RE.fullmatch(value):
        raise ValueError(
            f"{label} must be sha256: followed by 64 lowercase hex chars; got {digest!r}"
        )
    return value


def validate_git_sha(git_sha: str) -> str:
    value = git_sha.strip().lower()
    if not GIT_SHA_RE.fullmatch(value):
        raise ValueError(f"git_sha must be a 40-char lowercase hex commit; got {git_sha!r}")
    return value


def validate_image_prefix(prefix: str) -> str:
    value = prefix.strip().lower().rstrip("/")
    if not value.startswith("ghcr.io/") or value.count("/") < 2:
        raise ValueError(
            f"image_prefix must look like ghcr.io/<owner>/<repo>; got {prefix!r}"
        )
    return value


def build_manifest(
    *,
    git_sha: str,
    image_prefix: str,
    digests: dict[str, str],
) -> dict[str, Any]:
    sha = validate_git_sha(git_sha)
    prefix = validate_image_prefix(image_prefix)
    missing = [name for name in IMAGE_NAMES if name not in digests]
    if missing:
        raise ValueError(f"missing digests for: {', '.join(missing)}")

    images: dict[str, dict[str, str]] = {}
    for name in IMAGE_NAMES:
        digest = validate_digest(digests[name], name)
        repository = f"{prefix}/{name}"
        images[name] = {
            "repository": repository,
            "tag": sha,
            "digest": digest,
            "reference": f"{repository}@{digest}",
        }

    return {
        "schema_version": SCHEMA_VERSION,
        "release_tag": f"release-{sha}",
        "git_sha": sha,
        "images": images,
    }


def validate_manifest(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("manifest must be a JSON object")

    schema_version = data.get("schema_version")
    if schema_version != SCHEMA_VERSION:
        raise ValueError(f"schema_version must be {SCHEMA_VERSION}; got {schema_version!r}")

    git_sha = validate_git_sha(str(data.get("git_sha", "")))
    release_tag = data.get("release_tag")
    expected_tag = f"release-{git_sha}"
    if release_tag != expected_tag:
        raise ValueError(f"release_tag must be {expected_tag!r}; got {release_tag!r}")

    images = data.get("images")
    if not isinstance(images, dict):
        raise ValueError("images must be an object")
    if set(images) != set(IMAGE_NAMES):
        raise ValueError(
            f"images must contain exactly {list(IMAGE_NAMES)}; got {sorted(images)}"
        )

    digests: dict[str, str] = {}
    for name in IMAGE_NAMES:
        entry = images[name]
        if not isinstance(entry, dict):
            raise ValueError(f"images.{name} must be an object")
        for key in ("repository", "tag", "digest", "reference"):
            if key not in entry or not isinstance(entry[key], str) or not entry[key]:
                raise ValueError(f"images.{name}.{key} must be a non-empty string")
        if entry["tag"] != git_sha:
            raise ValueError(f"images.{name}.tag must equal git_sha")
        digests[name] = entry["digest"]

    rebuilt = build_manifest(
        git_sha=git_sha,
        image_prefix=_prefix_from_repository(images["gateway"]["repository"]),
        digests=digests,
    )
    if data != rebuilt:
        raise ValueError("manifest fields are inconsistent with digest references")
    return rebuilt


def _prefix_from_repository(repository: str) -> str:
    # ghcr.io/owner/repo/gateway -> ghcr.io/owner/repo
    parts = repository.strip().lower().split("/")
    if len(parts) < 3:
        raise ValueError(f"invalid repository: {repository!r}")
    return "/".join(parts[:-1])


def write_manifest(path: Path, manifest: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(manifest, indent=2, sort_keys=False) + "\n"
    path.write_text(text, encoding="utf-8")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Validate an existing --output file instead of writing",
    )
    parser.add_argument("--git-sha")
    parser.add_argument("--image-prefix", help="ghcr.io/<owner>/<repo>")
    parser.add_argument("--analysis-digest")
    parser.add_argument("--report-digest")
    parser.add_argument("--migrate-digest")
    parser.add_argument("--gateway-digest")
    args = parser.parse_args(argv)
    if not args.validate_only:
        missing = [
            name
            for name, value in (
                ("--git-sha", args.git_sha),
                ("--image-prefix", args.image_prefix),
                ("--analysis-digest", args.analysis_digest),
                ("--report-digest", args.report_digest),
                ("--migrate-digest", args.migrate_digest),
                ("--gateway-digest", args.gateway_digest),
            )
            if not value
        ]
        if missing:
            parser.error("the following arguments are required: " + ", ".join(missing))
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.validate_only:
            raw = json.loads(args.output.read_text(encoding="utf-8"))
            validate_manifest(raw)
            print(f"validated {args.output}")
            return 0

        manifest = build_manifest(
            git_sha=args.git_sha,
            image_prefix=args.image_prefix,
            digests={
                "analysis-service": args.analysis_digest,
                "report-service": args.report_digest,
                "migrate": args.migrate_digest,
                "gateway": args.gateway_digest,
            },
        )
        validate_manifest(manifest)
        write_manifest(args.output, manifest)
        print(f"wrote {args.output}")
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
