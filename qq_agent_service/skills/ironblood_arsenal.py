from __future__ import annotations

import sys

from plugins.arsenal import runtime as _runtime

sys.modules[__name__] = _runtime
