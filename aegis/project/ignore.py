DEFAULT_IGNORED_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        ".gradle",
        ".idea",
        ".mypy_cache",
        ".next",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
        ".vscode",
        "__pycache__",
        "backups",
        "build",
        "cache",
        "dist",
        "node_modules",
        "target",
        "venv",
    }
)


DEFAULT_IGNORED_SUFFIXES: frozenset[str] = frozenset(
    {
        ".class",
        ".dex",
        ".jar",
        ".o",
        ".obj",
        ".pyc",
        ".so",
    }
)


def should_ignore_name(name: str) -> bool:
    return name in DEFAULT_IGNORED_NAMES


def should_ignore_suffix(suffix: str) -> bool:
    return suffix.lower() in DEFAULT_IGNORED_SUFFIXES
