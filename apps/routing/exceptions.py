"""Domain errors raised by the routing services. The API layer maps them to HTTP responses, so
services stay independent of DRF."""


class RoutePlanningError(Exception):
    status_code = 500
    code = "route_planning_error"
    default_message = "The route could not be planned."

    def __init__(self, message: str | None = None) -> None:
        self.message = message or self.default_message
        super().__init__(self.message)


class LocationNotFoundError(RoutePlanningError):
    status_code = 400
    code = "location_not_found"
    default_message = "The location could not be resolved."


class RouteNotFoundError(RoutePlanningError):
    status_code = 422
    code = "route_not_found"
    default_message = "No drivable route exists between these locations."


class FuelPlanInfeasibleError(RoutePlanningError):
    status_code = 422
    code = "fuel_plan_infeasible"
    default_message = "The route cannot be completed with the available fuel stations."


class RoutingServiceUnavailableError(RoutePlanningError):
    status_code = 503
    code = "routing_service_unavailable"
    default_message = "The routing service is temporarily unavailable. Please retry shortly."


class RoutingServiceError(RoutePlanningError):
    status_code = 502
    code = "routing_service_error"
    default_message = "The routing service returned an unexpected response."
