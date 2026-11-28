"""Small thread-safe proxy for importing expensive modules on first use."""
from __future__ import annotations

from importlib import import_module
from threading import RLock
from types import ModuleType
from typing import Any


class LazyModule:
    """Behave like a module without importing it until an attribute is read.

    The proxy deliberately does not cache forwarded attributes. Besides keeping the
    implementation small, that preserves normal ``mock.patch.object`` behavior for
    tests that replace functions such as ``audioplay.get``.
    """

    def __init__(self, module_name: str):
        self._module_name = module_name
        self._module: ModuleType | None = None
        self._lock = RLock()

    def _load(self) -> ModuleType:
        module = self._module
        if module is not None:
            return module
        with self._lock:
            module = self._module
            if module is None:
                module = import_module(self._module_name)
                self._module = module
        return module

    def __getattr__(self, name: str) -> Any:
        return getattr(self._load(), name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
        else:
            setattr(self._load(), name, value)

    def __delattr__(self, name: str) -> None:
        if name.startswith("_"):
            object.__delattr__(self, name)
        else:
            delattr(self._load(), name)

    def __dir__(self) -> list[str]:
        return sorted(set(super().__dir__()) | set(dir(self._load())))

    def __repr__(self) -> str:
        state = "loaded" if self._module is not None else "deferred"
        return f"<LazyModule {self._module_name!r} ({state})>"
