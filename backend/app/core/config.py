"""
Application Configuration

All configuration is loaded from environment variables with sensible defaults
for local development. In production, these get injected by kubernetes secrets
and configmaps.
"""

from functools import lru_cache
from typing import List, Optional
from pydantic_settings import BaseSettings
from pydantic import Field, validator


class Settings(BaseSettings):
    """
    Central configuration for the NEXUS Relief platform.
    
    We use pydantic settings to validate and parse environment variables.
    This catches configuration errors at startup rather than at runtime
    when you're trying to figure out why something is broken.
    """
    
    # core application settings
    ENVIRONMENT: str = Field(default="development", description="Runtime environment")
    PORT: int = Field(default=8000, description="Port the server listens on")
    DEBUG: bool = Field(default=False, description="Enable debug mode")
    SECRET_KEY: str = Field(default="change-me-in-production-please", description="Secret for signing tokens")
    
    # database configuration
    # we use async postgresql with the asyncpg driver for better performance
    DATABASE_URL: str = Field(
        default="postgresql+asyncpg://nexus:nexus@localhost:5432/nexus_relief",
        description="PostgreSQL connection string"
    )
    DATABASE_POOL_SIZE: int = Field(default=20, description="Connection pool size")
    DATABASE_MAX_OVERFLOW: int = Field(default=10, description="Max connections above pool size")
    
    # redis for caching and pub/sub
    REDIS_URL: str = Field(default="redis://localhost:6379/0", description="Redis connection string")
    CACHE_TTL_SECONDS: int = Field(default=300, description="Default cache TTL")
    
    # kafka for event streaming
    KAFKA_BOOTSTRAP_SERVERS: str = Field(default="localhost:9092", description="Kafka broker addresses")
    KAFKA_CONSUMER_GROUP: str = Field(default="nexus-api", description="Consumer group for this service")
    
    # cors configuration
    # in production we lock this down to just our frontend domains
    CORS_ORIGINS: List[str] = Field(
        default=["http://localhost:5173", "http://localhost:3000"],
        description="Allowed CORS origins"
    )
    
    @validator("CORS_ORIGINS", pre=True)
    def parse_cors_origins(cls, v):
        """Handle comma-separated string from env vars."""
        if isinstance(v, str):
            return [origin.strip() for origin in v.split(",")]
        return v
    
    # jwt authentication settings
    JWT_ALGORITHM: str = Field(default="HS256", description="JWT signing algorithm")
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=30, description="Access token lifetime")
    JWT_REFRESH_TOKEN_EXPIRE_DAYS: int = Field(default=7, description="Refresh token lifetime")
    
    # organization and multi-tenancy settings
    MAX_ORGS_PER_USER: int = Field(default=10, description="Max organizations a user can belong to")
    DEFAULT_ORG_RESOURCE_LIMIT: int = Field(default=10000, description="Default resource limit per org")
    
    # geospatial settings
    DEFAULT_SRID: int = Field(default=4326, description="Spatial reference system (WGS84)")
    MAX_SEARCH_RADIUS_KM: float = Field(default=500.0, description="Maximum search radius in kilometers")
    ENABLE_GEO_CACHE_WARMUP: bool = Field(default=True, description="Warm geospatial cache on startup")
    
    # optimization service settings
    OPTIMIZATION_TIMEOUT_SECONDS: int = Field(default=300, description="Max time for optimization runs")
    OPTIMIZATION_QUEUE_NAME: str = Field(default="optimization-jobs", description="Redis queue name")
    MAX_OPTIMIZATION_NODES: int = Field(default=5000, description="Max nodes in optimization graph")
    
    # file storage for incident attachments
    STORAGE_BACKEND: str = Field(default="local", description="Storage backend: local, s3, or gcs")
    STORAGE_BUCKET: Optional[str] = Field(default=None, description="Cloud storage bucket name")
    LOCAL_STORAGE_PATH: str = Field(default="/tmp/nexus-uploads", description="Local file storage path")
    MAX_UPLOAD_SIZE_MB: int = Field(default=50, description="Maximum file upload size")
    
    # rate limiting to prevent abuse
    RATE_LIMIT_REQUESTS_PER_MINUTE: int = Field(default=100, description="API rate limit")
    RATE_LIMIT_BURST: int = Field(default=20, description="Burst allowance above rate limit")
    
    # external service integrations
    MAPBOX_ACCESS_TOKEN: Optional[str] = Field(default=None, description="Mapbox API token for geocoding")
    OPENWEATHER_API_KEY: Optional[str] = Field(default=None, description="OpenWeather API key")
    TWILIO_ACCOUNT_SID: Optional[str] = Field(default=None, description="Twilio account for SMS alerts")
    TWILIO_AUTH_TOKEN: Optional[str] = Field(default=None, description="Twilio auth token")
    
    # feature flags
    # we use these to gradually roll out new features and quickly disable
    # things that break in production
    FEATURE_REAL_TIME_TRACKING: bool = Field(default=True, description="Enable real-time GPS tracking")
    FEATURE_AI_PREDICTIONS: bool = Field(default=True, description="Enable ML demand predictions")
    FEATURE_FEDERATED_SHARING: bool = Field(default=False, description="Enable cross-org data federation")
    FEATURE_OFFLINE_MODE: bool = Field(default=True, description="Enable offline-first mobile support")
    
    # monitoring and observability
    SENTRY_DSN: Optional[str] = Field(default=None, description="Sentry DSN for error tracking")
    ENABLE_PROFILING: bool = Field(default=False, description="Enable performance profiling")
    LOG_LEVEL: str = Field(default="INFO", description="Logging level")
    
    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = True


@lru_cache()
def get_settings() -> Settings:
    """
    Returns cached settings instance.
    
    We cache this because parsing env vars and validating settings is
    relatively expensive and we don't want to do it on every request.
    """
    return Settings()


# convenience export so other modules can just import settings directly
settings = get_settings()


# derived configuration values that depend on multiple settings
def get_database_url_sync() -> str:
    """Returns synchronous database URL for alembic migrations."""
    return settings.DATABASE_URL.replace("+asyncpg", "")


def is_production() -> bool:
    """Quick check for production environment."""
    return settings.ENVIRONMENT == "production"


def is_development() -> bool:
    """Quick check for development environment."""
    return settings.ENVIRONMENT == "development"
