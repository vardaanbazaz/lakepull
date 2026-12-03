class LakepullError(Exception):
    """Expected failure. The CLI prints the message and exits 1, no traceback."""
