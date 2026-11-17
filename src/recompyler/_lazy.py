"""Defer compiler-only modules and replace their aliases on first use."""
import importlib


class _DeferredModule:
    def __init__(self, namespace, alias, name):
        self.namespace, self.alias, self.name = namespace, alias, name

    def __getattr__(self, name):
        module = importlib.import_module(self.name)
        # Preserve an explicit alias replacement made while this proxy was held.
        if self.namespace.get(self.alias) is self:
            self.namespace[self.alias] = module
        return getattr(module, name)


def defer(namespace, alias, name):
    namespace[alias] = _DeferredModule(namespace, alias, name)
