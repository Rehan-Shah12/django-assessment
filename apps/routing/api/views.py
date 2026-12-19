import time

from django.utils.csp import CSP
from django.utils.decorators import method_decorator
from django.views.decorators.csp import csp_override
from drf_spectacular.utils import OpenApiExample, OpenApiResponse, extend_schema
from rest_framework.renderers import JSONRenderer, TemplateHTMLRenderer
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.routing.services.route_planner import plan_route

from .serializers import RoutePlanQuerySerializer, RoutePlanSerializer, build_feature_collection

ERROR_RESPONSES = {
    400: OpenApiResponse(description="Invalid or unknown start/finish location."),
    422: OpenApiResponse(description="No drivable route, or a gap between stations > range."),
    429: OpenApiResponse(description="Rate limit exceeded."),
    502: OpenApiResponse(description="Unexpected response from the routing provider."),
    503: OpenApiResponse(description="Routing provider unavailable or not configured."),
}

MAP_CSP = {
    "default-src": [CSP.SELF],
    "script-src": [CSP.SELF, CSP.NONCE, "https://unpkg.com"],
    "style-src": [CSP.SELF, CSP.NONCE, "https://unpkg.com"],
    "img-src": [CSP.SELF, "data:", "https://unpkg.com", "https://*.tile.openstreetmap.org"],
    "connect-src": [CSP.SELF],
    "object-src": [CSP.NONE],
    "base-uri": [CSP.NONE],
    "frame-ancestors": [CSP.NONE],
}


def _plan_from_query(request: Request):
    query = RoutePlanQuerySerializer(data=request.query_params)
    query.is_valid(raise_exception=True)
    return plan_route(**query.validated_data)


class RoutePlanView(APIView):
    """Plan the cheapest fuel stops between two US locations."""

    renderer_classes = [JSONRenderer]

    @extend_schema(
        operation_id="route_plan",
        summary="Plan a route with the cheapest fuel stops",
        parameters=[RoutePlanQuerySerializer],
        responses={200: RoutePlanSerializer, **ERROR_RESPONSES},
        examples=[
            OpenApiExample(
                "Chicago to Los Angeles",
                value={"start": "Chicago, IL", "finish": "Los Angeles, CA"},
                request_only=True,
            )
        ],
    )
    def get(self, request: Request) -> Response:
        started = time.perf_counter()
        plan = _plan_from_query(request)
        data = RoutePlanSerializer(plan, context={"request": request}).data
        data["meta"]["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
        return Response(data)


class MapHTMLRenderer(TemplateHTMLRenderer):
    exception_template_names = ["routing/map_error.html"]


@method_decorator(csp_override(MAP_CSP), name="dispatch")
class RoutePlanMapView(APIView):
    """Interactive Leaflet map of a route plan (reuses the cached route: no extra routing call)."""

    renderer_classes = [MapHTMLRenderer]

    @extend_schema(
        operation_id="route_plan_map",
        summary="HTML map of the planned route and fuel stops",
        parameters=[RoutePlanQuerySerializer],
        responses={(200, "text/html"): OpenApiResponse(description="HTML page")},
    )
    def get(self, request: Request) -> Response:
        plan = _plan_from_query(request)
        response = Response(
            {"plan": plan, "feature_collection": build_feature_collection(plan)},
            template_name="routing/map.html",
        )
        # OpenStreetMap's tile policy requires a Referer header on tile requests.
        response["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return response
