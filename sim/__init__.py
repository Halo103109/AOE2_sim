"""Standalone, headless RTS research environment. Python 3.11+."""

from . import startup  # First: bind the source identity before any engine code loads.
from .map import Grid
from .scenario import reset
from .model import Order, Slot, Tribute, View
from .rules import Rules
from .world import World

__all__ = ["Grid", "reset", "Order", "Tribute", "Rules", "Slot", "View", "World"]
