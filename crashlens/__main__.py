"""Command line interface: one JSON capture in, one JSON investigation out."""
import argparse
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from . import IncidentBundle, analyze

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


def load_bundle(stream) -> IncidentBundle:
    raw = stream.read(MAX_BUNDLE_BYTES + 1)
    if len(raw) > MAX_BUNDLE_BYTES:
        raise ValueError("input exceeds the 8 MiB limit")
    return IncidentBundle.model_validate(json.loads(raw.decode("utf-8"),
                                         object_pairs_hook=_unique_object,
                                         parse_constant=_nonfinite))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m crashlens", description=__doc__)
    parser.add_argument("bundle", help="path to a v1 JSON bundle, or - for stdin")
    args = parser.parse_args(argv)
    try:
        if args.bundle == "-":
            bundle = load_bundle(sys.stdin.buffer)
        else:
            with Path(args.bundle).open("rb") as stream:
                bundle = load_bundle(stream)
    except ValidationError as exc:
        errors = exc.errors(include_url=False, include_context=False, include_input=False)
        for error in errors[:10]:
            path = ".".join(map(str, error["loc"])) or "bundle"
            # Escape user-controlled input such as unexpected field names.
            print(f"crashlens: {json.dumps(path)}: {error['msg']}", file=sys.stderr)
        if len(errors) > 10:
            print(f"crashlens: {len(errors) - 10} additional validation errors", file=sys.stderr)
        return 2
    except (OSError, ValueError, RecursionError) as exc:
        print(f"crashlens: cannot read bundle: {exc!s}".replace("\n", "\\n"), file=sys.stderr)
        return 2
    print(analyze(bundle).model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
