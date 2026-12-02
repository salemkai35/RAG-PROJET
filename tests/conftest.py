from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable, Mapping
from typing import Any


def pytest_asyncio_loop_factories(
    config: Any, item: Any
) -> Mapping[str, Callable[[], asyncio.AbstractEventLoop]] | None:
    # psycopg asynchrone exige une boucle « selector » sous Windows (poste de dev).
    if sys.platform == "win32":
        return {"selector": asyncio.SelectorEventLoop}
    return None
