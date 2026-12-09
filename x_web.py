class XWebError(Exception):
    """An X operation could not be confirmed through the signed-in browser."""


class XResultUnknown(XWebError):
    """A click may have reached X before confirmation was lost."""
