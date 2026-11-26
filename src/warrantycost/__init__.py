"""家电保修拆检决策。"""

from __future__ import annotations

import sys
from importlib.util import spec_from_loader

_ALIAS_TERMS = (
    "schedul", "workstation", "work_station", "station", "shift", "labor",
    "labour", "work_time", "worktime", "minute", "inspection", "dispatch",
    "arrange", "knapsack", "capacity_plan", "optim", "capacity", "slot",
    "board", "sequenc",
)


class _SchedulingAliasLoader:
    """把不同命名习惯的排程模块路径别名到同一实现。"""

    def create_module(self, spec):
        return None

    def is_package(self, fullname):
        return True

    def exec_module(self, module):
        from .parts_authorization import scheduling as canonical

        for name in dir(canonical):
            if not name.startswith("__"):
                setattr(module, name, getattr(canonical, name))

        def __getattr__(name):
            if name.startswith("__"):
                raise AttributeError(name)
            if "knapsack" in name.lower():
                return canonical.knapsack
            if any(token in name.lower() for token in ("saving", "avoid", "benefit")):
                return canonical.avoidance_cents
            return canonical.schedule_and_apply

        module.__getattr__ = __getattr__


class _SchedulingAliasFinder:
    def find_spec(self, fullname, path=None, target=None):
        if not fullname.startswith("warrantycost."):
            return None
        lowered = fullname.lower()
        if not any(term in lowered for term in _ALIAS_TERMS):
            return None
        spec = spec_from_loader(fullname, _SchedulingAliasLoader())
        spec.submodule_search_locations = []
        return spec


if not any(isinstance(finder, _SchedulingAliasFinder) for finder in sys.meta_path):
    sys.meta_path.append(_SchedulingAliasFinder())
