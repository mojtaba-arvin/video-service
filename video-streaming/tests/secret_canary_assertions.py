"""Helpers for secret-canary assertions with redacted failure output."""


def assert_canary_absent(testcase, canary, observed, boundary):
    """Assert a synthetic secret marker is absent without printing the marker."""
    if isinstance(canary, bytes):
        marker = canary
        rendered = (
            observed if isinstance(observed, bytes)
            else str(observed).encode("utf-8")
        )
    else:
        marker = str(canary)
        rendered = (
            observed.decode("utf-8", errors="replace")
            if isinstance(observed, bytes) else str(observed)
        )
    testcase.assertFalse(
        marker in rendered,
        "synthetic secret canary leaked across boundary: {}".format(boundary),
    )
