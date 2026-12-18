"""Canonical bundle fingerprints used for provenance and counterfactual linkage."""
import hashlib
import json

from .schemas import IncidentBundle


def canonical_json(data: dict) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def bundle_sha256(bundle: IncidentBundle) -> str:
    data = bundle.model_dump(mode="json")
    provenance = data.get("provenance")
    if isinstance(provenance, dict):
        provenance.pop("capture_sha256", None)
    return hashlib.sha256(canonical_json(data).encode("utf-8")).hexdigest()


def verify_bundle_digest(bundle: IncidentBundle) -> IncidentBundle:
    if bundle.provenance and bundle.provenance.capture_sha256:
        if bundle_sha256(bundle) != bundle.provenance.capture_sha256:
            raise ValueError("capture digest does not match the bundle contents")
    return bundle
