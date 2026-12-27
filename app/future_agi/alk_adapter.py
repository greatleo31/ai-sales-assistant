"""Optional ALK capabilities. No SDK import during local evaluation."""
from __future__ import annotations

from typing import Any


def load_alk() -> dict[str, Any]:
    try:
        from fi.alk.simulate import SimulationRunner, wrap_agent
        from fi.alk.evals import Evaluator, evaluate
    except ImportError:
        return {"available": False, "status": "unavailable", "reason_code": "ALK_NOT_INSTALLED"}
    return {"available": True, "status": "available", "wrap_agent": wrap_agent,
            "SimulationRunner": SimulationRunner, "evaluate": evaluate, "Evaluator": Evaluator}


def alk_status() -> dict[str, Any]:
    return {k: v for k, v in load_alk().items() if k in {"available", "status", "reason_code"}}
