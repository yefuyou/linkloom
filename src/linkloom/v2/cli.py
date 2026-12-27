"""Command modules register handlers on import."""

from collections.abc import Callable

Handler = Callable[[list[str]], int]
_commands: dict[str, Handler] = {}


def register_command(name: str, handler: Handler) -> None:
    """Register a handler once, raising ValueError on duplicate names."""
    if name in _commands:
        raise ValueError(f"Duplicate command: {name}")
    _commands[name] = handler


def dispatch(name: str, argv: list[str]) -> int:
    """Return the handler exit code, raising KeyError for unknown commands."""
    return _commands[name](argv)
