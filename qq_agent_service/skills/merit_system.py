from __future__ import annotations

import sys

from plugins.economy import runtime_merit as _runtime

sys.modules[__name__] = _runtime
