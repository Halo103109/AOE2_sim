"""Worker command admission at match, Studio and restore boundaries.

A bare HostController can still isolate a single mechanic in a research test.
Its low-level flag checks are not admission to a scripted match.
"""
WORKER_FLAGS = ("script_building_repair", "script_local_deposit")


def validate_worker_options(book, *, allow_approximate, auto_gather, shares_only=False):
    """Check the effective seat book, including flags inherited from the opening."""
    for flag in WORKER_FLAGS:
        enabled = book.get(flag, False)
        if type(enabled) is not bool:
            raise ValueError(f"expected boolean {flag}")
        if enabled and (allow_approximate is not True or auto_gather is not True or shares_only is not False):
            raise ValueError(f"{flag} requires approximate execution and full gathering")


def validate_worker_controller(ai, *, schedule=None):
    # HostController stores SHARES as auto_gather=True plus shares_only=True.
    book = ai.support.book
    validate_worker_options(book, allow_approximate=ai.allow_approximate, auto_gather=ai.auto_gather,
                            shares_only=ai.shares_only)
    if schedule is not None:
        validate_worker_options(book, allow_approximate=schedule.allow_approximate, auto_gather=schedule.auto_gather)
