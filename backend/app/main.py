"""
NEXUS Relief API Server

Main application entry point that wires up all the services, middleware, and routes.
This is where the magic happens when the server boots up.
"""

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
import structlog
from prometheus_client import make_asgi_app

from app.core.config import settings
from app.core.database import engine, sessionmanager
from app.core.events import event_bus
from app.core.exceptions import NexusException
from app.api.v1 import resources, incidents, organizations, allocations, analytics
from app.api.websocket import router as ws_router

# set up structured logging so our logs are actually parseable in production
structlog.configure(
    processors=[
        structlog.stdlib.filter_by_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
        structlog.processors.JSONRenderer() if settings.ENVIRONMENT == "production" else structlog.dev.ConsoleRenderer()
    ],
    wrapper_class=structlog.stdlib.BoundLogger,
    context_class=dict,
    logger_factory=structlog.stdlib.LoggerFactory(),
    cache_logger_on_first_use=True,
)

logger = structlog.get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """
    Handles startup and shutdown logic for the application.
    
    On startup we initialize database connections, warm up caches, and start
    background workers. On shutdown we gracefully close connections and flush
    any pending writes.
    """
    logger.info("starting_nexus_relief", environment=settings.ENVIRONMENT)
    
    # initialize the database connection pool
    # we use a pool because opening new connections is expensive and we want
    # to reuse them across requests
    await sessionmanager.init()
    
    # start the internal event bus for publishing domain events
    # other services subscribe to these events to react to changes
    await event_bus.start()
    
    # warm up the geospatial cache with frequently accessed regions
    # this makes the first few requests faster since we don't have to hit the db
    if settings.ENABLE_GEO_CACHE_WARMUP:
        logger.info("warming_geo_cache")
        # we'd call a cache warmup function here in production
    
    logger.info("nexus_relief_ready", port=settings.PORT)
    
    yield  # app runs here
    
    # shutdown sequence
    logger.info("shutting_down_nexus_relief")
    
    # stop accepting new events and drain the queue
    await event_bus.stop()
    
    # close database connections cleanly
    await sessionmanager.close()
    
    logger.info("nexus_relief_shutdown_complete")


# create the main app instance with OpenAPI docs configured
app = FastAPI(
    title="NEXUS Relief API",
    description="Real-time humanitarian crisis coordination platform",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs" if settings.ENVIRONMENT != "production" else None,
    redoc_url="/redoc" if settings.ENVIRONMENT != "production" else None,
)


# mount prometheus metrics endpoint for monitoring
# this exposes /metrics which our observability stack scrapes
metrics_app = make_asgi_app()
app.mount("/metrics", metrics_app)


# configure CORS for the frontend
# in production this gets locked down to specific origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# compress responses over 1kb to reduce bandwidth
# especially important for field workers on slow connections
app.add_middleware(GZipMiddleware, minimum_size=1000)


@app.middleware("http")
async def add_request_id(request: Request, call_next):
    """
    Adds a unique request ID to every request for tracing.
    
    This ID gets logged with every message and returned in the response headers
    so we can correlate frontend errors with backend logs.
    """
    import uuid
    request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    
    # bind the request id to the logger context for this request
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(request_id=request_id)
    
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    
    return response


@app.middleware("http")
async def log_requests(request: Request, call_next):
    """
    Logs every request with timing information.
    
    We log at the start and end of each request so we can see which requests
    are slow and correlate them with what was happening in the system.
    """
    import time
    
    start_time = time.perf_counter()
    
    logger.info(
        "request_started",
        method=request.method,
        path=request.url.path,
        client_ip=request.client.host if request.client else None,
    )
    
    response = await call_next(request)
    
    duration_ms = (time.perf_counter() - start_time) * 1000
    
    logger.info(
        "request_completed",
        method=request.method,
        path=request.url.path,
        status_code=response.status_code,
        duration_ms=round(duration_ms, 2),
    )
    
    return response


@app.exception_handler(NexusException)
async def nexus_exception_handler(request: Request, exc: NexusException):
    """
    Handles our custom exceptions and returns structured error responses.
    
    All our business logic errors inherit from NexusException so we can
    handle them consistently here.
    """
    logger.warning(
        "nexus_exception",
        error_code=exc.error_code,
        message=exc.message,
        details=exc.details,
    )
    
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {
                "code": exc.error_code,
                "message": exc.message,
                "details": exc.details,
            }
        }
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """
    Handles pydantic validation errors with helpful messages.
    
    The default fastapi validation errors are cryptic, so we reformat them
    to be more user friendly.
    """
    errors = []
    for error in exc.errors():
        field = " -> ".join(str(loc) for loc in error["loc"])
        errors.append({
            "field": field,
            "message": error["msg"],
            "type": error["type"],
        })
    
    logger.warning("validation_error", errors=errors)
    
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={
            "error": {
                "code": "VALIDATION_ERROR",
                "message": "Request validation failed",
                "details": errors,
            }
        }
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """
    Catches any unhandled exceptions and returns a generic error.
    
    We log the full stack trace but don't expose it to the client to avoid
    leaking implementation details.
    """
    logger.exception("unhandled_exception", exc_info=exc)
    
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "error": {
                "code": "INTERNAL_ERROR",
                "message": "An unexpected error occurred. Please try again later.",
                "details": None,
            }
        }
    )


# health check endpoint for load balancers and kubernetes probes
@app.get("/health")
async def health_check():
    """
    Returns the health status of the service.
    
    This gets called constantly by our infrastructure to make sure the
    service is alive and ready to handle traffic.
    """
    return {
        "status": "healthy",
        "version": "1.0.0",
        "environment": settings.ENVIRONMENT,
    }


# readiness check that verifies database connectivity
@app.get("/ready")
async def readiness_check():
    """
    Verifies the service can handle requests.
    
    Unlike the health check, this actually tests our dependencies to make
    sure we can serve real traffic.
    """
    try:
        # quick database ping
        async with sessionmanager.session() as session:
            await session.execute("SELECT 1")
        
        return {"status": "ready"}
    except Exception as e:
        logger.error("readiness_check_failed", error=str(e))
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "not ready", "reason": "database connection failed"}
        )


# wire up all the API routers
app.include_router(resources.router, prefix="/v1/resources", tags=["Resources"])
app.include_router(incidents.router, prefix="/v1/incidents", tags=["Incidents"])
app.include_router(organizations.router, prefix="/v1/organizations", tags=["Organizations"])
app.include_router(allocations.router, prefix="/v1/allocations", tags=["Allocations"])
app.include_router(analytics.router, prefix="/v1/analytics", tags=["Analytics"])
app.include_router(ws_router, prefix="/v1/ws", tags=["WebSocket"])


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=settings.PORT,
        reload=settings.ENVIRONMENT == "development",
    )
