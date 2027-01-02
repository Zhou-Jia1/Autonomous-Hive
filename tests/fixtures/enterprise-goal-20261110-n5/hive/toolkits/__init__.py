"""Built-in workspace tools with the same authorization and receipt boundary as all tools."""

from hive.toolkits.local import LocalTools
from hive.toolkits.schemas import DEFINITIONS

__all__ = ["DEFINITIONS", "LocalTools"]
