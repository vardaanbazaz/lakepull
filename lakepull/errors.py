class LakepullError(Exception):
    """Expected failure. The CLI prints the message and exits 1, no traceback."""


class UsageError(LakepullError):
    """The command was used wrongly (for example a malformed --header). Exit code 2."""
