"""FastAPI application entry point and API-wide error handling."""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute, APIRouter
from starlette.exceptions import HTTPException

from backend.app.api.documents import router as documents_router
from backend.app.api.health import router as health_router
from backend.app.api.invoices import router as invoices_router
from backend.app.api.jobs import router as jobs_router
from backend.app.api.search import router as search_router
from backend.app.schemas.contracts import ErrorBody, ErrorResponse

app = FastAPI(title="Document Intelligence API", version="0.1.0")


def _register_router(router: APIRouter) -> None:
    # Register concrete routes so route discovery and the contract checker see the API.
    for route in router.routes:
        if isinstance(route, APIRoute):
            app.add_api_route(
                route.path,
                route.endpoint,
                response_model=route.response_model,
                status_code=route.status_code,
                tags=route.tags,
                dependencies=route.dependencies,
                summary=route.summary,
                description=route.description,
                response_description=route.response_description,
                responses=route.responses,
                deprecated=route.deprecated,
                methods=route.methods,
                operation_id=route.operation_id,
                response_model_include=route.response_model_include,
                response_model_exclude=route.response_model_exclude,
                response_model_by_alias=route.response_model_by_alias,
                response_model_exclude_unset=route.response_model_exclude_unset,
                response_model_exclude_defaults=route.response_model_exclude_defaults,
                response_model_exclude_none=route.response_model_exclude_none,
                include_in_schema=route.include_in_schema,
                response_class=route.response_class,
                name=route.name,
                openapi_extra=route.openapi_extra,
                generate_unique_id_function=route.generate_unique_id_function,
                max_body_size=route.max_body_size,
                form_limits=route.form_limits,
            )


for api_router in (
    documents_router,
    jobs_router,
    invoices_router,
    search_router,
    health_router,
):
    _register_router(api_router)


@app.exception_handler(HTTPException)
async def handle_http_error(_request: Request, exc: HTTPException) -> JSONResponse:
    codes = {404: "not_found", 409: "invalid_transition", 422: "validation_error"}
    code = codes.get(exc.status_code, "http_error")
    message = exc.detail if isinstance(exc.detail, str) else "Request could not be completed."
    response = ErrorResponse(error=ErrorBody(code=code, message=message))
    return JSONResponse(status_code=exc.status_code, content=response.model_dump(mode="json"))


@app.exception_handler(RequestValidationError)
async def handle_validation_error(
    _request: Request, _exc: RequestValidationError
) -> JSONResponse:
    response = ErrorResponse(
        error=ErrorBody(code="validation_error", message="Request validation failed.")
    )
    return JSONResponse(status_code=422, content=response.model_dump(mode="json"))


@app.exception_handler(Exception)
async def handle_unexpected_error(_request: Request, _exc: Exception) -> JSONResponse:
    response = ErrorResponse(
        error=ErrorBody(code="internal_error", message="An internal error occurred.")
    )
    return JSONResponse(status_code=500, content=response.model_dump(mode="json"))
