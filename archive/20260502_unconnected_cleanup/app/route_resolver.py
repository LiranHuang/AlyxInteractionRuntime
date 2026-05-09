from __future__ import annotations

from typing import Any


class RouteResolver:
    def __init__(self, routes_config: dict[str, Any]):
        self.routes = routes_config.get("routes", {})

    def get_route(self, route_key: str) -> dict[str, Any] | None:
        route = self.routes.get(route_key)
        if route and route.get("enabled", False):
            return route
        return None
