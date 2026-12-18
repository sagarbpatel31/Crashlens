"""Command line interface: one JSON capture in, one JSON investigation out."""
import argparse
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from . import (EvidenceRemovalError, IncidentBundle, analyze, compare_bundles,
               evaluate_counterfactual)
from .provenance import verify_bundle_digest

MAX_BUNDLE_BYTES = 8 * 1024 * 1024


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _nonfinite(_value):
    raise ValueError("non-finite JSON number")


def parse_bundle_bytes(raw: bytes) -> IncidentBundle:
    if len(raw) > MAX_BUNDLE_BYTES:
        raise ValueError("input exceeds the 8 MiB limit")
    bundle = IncidentBundle.model_validate(json.loads(raw.decode("utf-8"),
                                       object_pairs_hook=_unique_object,
                                       parse_constant=_nonfinite))
    return verify_bundle_digest(bundle)


def load_bundle(stream) -> IncidentBundle:
    return parse_bundle_bytes(stream.read(MAX_BUNDLE_BYTES + 1))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m crashlens", description=__doc__)
    parser.add_argument("bundle", help="path to a v1 JSON bundle, or - for stdin")
    parser.add_argument("--without", action="append", default=[], metavar="POINTER",
                        help="remove an evidence item in memory and report the counterfactual (repeatable)")
    parser.add_argument("--compare-with", metavar="BUNDLE",
                        help="compare this execution with a second bundle")
    args = parser.parse_args(argv)
    if args.compare_with and args.without:
        parser.error("--compare-with cannot be combined with --without")
    try:
        if args.bundle == "-":
            bundle = load_bundle(sys.stdin.buffer)
        else:
            with Path(args.bundle).open("rb") as stream:
                bundle = load_bundle(stream)
        if args.compare_with:
            with Path(args.compare_with).open("rb") as stream:
                other = load_bundle(stream)
            report = compare_bundles(bundle, other)
        else:
            report = evaluate_counterfactual(bundle, args.without) if args.without else analyze(bundle)
    except ValidationError as exc:
        errors = exc.errors(include_url=False, include_context=False, include_input=False)
        for error in errors[:10]:
            path = ".".join(map(str, error["loc"])) or "bundle"
            # Escape user-controlled input such as unexpected field names.
            print(f"crashlens: {json.dumps(path)}: {error['msg']}", file=sys.stderr)
        if len(errors) > 10:
            print(f"crashlens: {len(errors) - 10} additional validation errors", file=sys.stderr)
        return 2
    except EvidenceRemovalError as exc:
        print(f"crashlens: invalid removal pointer: {exc!s}".replace("\n", "\\n"), file=sys.stderr)
        return 2
    except (OSError, ValueError, RecursionError) as exc:
        print(f"crashlens: cannot read bundle: {exc!s}".replace("\n", "\\n"), file=sys.stderr)
        return 2
    print(report.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
