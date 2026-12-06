"""Memory Arena — Knowledge Base Benchmark. Find which retrieval architecture fits your data."""

from typing import TYPE_CHECKING

__version__ = "0.1.9"

from memory_arena.models.benchmark import BenchmarkResult, Question
from memory_arena.models.document import Document, Section
from memory_arena.models.graph import Entity, Relationship

if TYPE_CHECKING:
    from memory_arena.strategies.base import Strategy as Strategy

__all__ = [
    "Document",
    "Section",
    "Entity",
    "Relationship",
    "Question",
    "BenchmarkResult",
    "Strategy",
    "__version__",
]


def __getattr__(name: str):
    """Keep the legacy export without loading providers for offline commands."""
    if name == "Strategy":
        from memory_arena.strategies.base import Strategy

        return Strategy
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
