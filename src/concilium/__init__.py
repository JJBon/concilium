"""Concilium: an embeddable, ontology-driven master data management engine."""

from .backend import Backend, DuckDBBackend, WriterBusy
from .config import ConfigError, EntityType
from .engine import DefinitionChanged, Engine, GuardError, Model, Person

__version__ = "0.3.0a1"

__all__ = [
    "Backend",
    "ConfigError",
    "DefinitionChanged",
    "DuckDBBackend",
    "Engine",
    "EntityType",
    "GuardError",
    "Model",
    "Person",
    "WriterBusy",
]
