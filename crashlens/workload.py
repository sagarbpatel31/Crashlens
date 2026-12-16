"""Expected output by input protocol, not by incident label or capture settings."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ExpectedOutput:
    records: int
    checksum: str


EXPECTED_OUTPUT = {
    "96x1MiB-byte-index-v1": ExpectedOutput(
        96, "5a38c7db7f1a2f9055e1ad1a9e65c0a4df610775b1dc2c216a45e59e5b301926"
    ),
}
