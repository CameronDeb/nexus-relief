"""
Incident Models

Represents crisis events, needs assessments, and evolving situations on the ground.
Uses a temporal model so we can reconstruct the state of any incident at any point.
"""

from datetime import datetime
from typing import Optional, List
from enum import Enum
import uuid

from sqlalchemy import (
    Column, String, Integer, Float, DateTime, ForeignKey,
    Enum as SQLEnum, Text, Boolean, Index
)
from sqlalchemy.dialects.postgresql import UUID, JSONB, ARRAY
from sqlalchemy.orm import relationship, Mapped, mapped_column
from geoalchemy2 import Geometry
from pydantic import BaseModel, Field, validator


from app.core.database import Base


class IncidentType(str, Enum):
    """Categories of incidents we track."""
    # natural disasters
    EARTHQUAKE = "earthquake"
    FLOOD = "flood"
    HURRICANE = "hurricane"
    TORNADO = "tornado"
    WILDFIRE = "wildfire"
    TSUNAMI = "tsunami"
    LANDSLIDE = "landslide"
    DROUGHT = "drought"
    
    # human-caused crises
    CONFLICT = "conflict"
    DISPLACEMENT = "displacement"
    INDUSTRIAL_ACCIDENT = "industrial_accident"
    
    # health emergencies
    DISEASE_OUTBREAK = "disease_outbreak"
    FAMINE = "famine"
    
    # infrastructure
    INFRASTRUCTURE_FAILURE = "infrastructure_failure"
    
    # general
    OTHER = "other"


class IncidentSeverity(str, Enum):
    """How severe is this incident on a standardized scale."""
    MINOR = "minor"           # localized, limited impact
    MODERATE = "moderate"     # significant local impact
    MAJOR = "major"           # regional impact, multi-agency response
    SEVERE = "severe"         # large scale, international attention
    CATASTROPHIC = "catastrophic"  # massive humanitarian crisis


class IncidentStatus(str, Enum):
    """Current status of the incident response."""
    REPORTED = "reported"         # initial report received
    CONFIRMED = "confirmed"       # verified as real
    ASSESSING = "assessing"       # needs assessment in progress
    RESPONDING = "responding"     # active response underway
    STABILIZING = "stabilizing"   # situation under control
    RECOVERY = "recovery"         # long-term recovery phase
    CLOSED = "closed"             # response complete


class NeedCategory(str, Enum):
    """Categories of humanitarian needs."""
    FOOD = "food"
    WATER = "water"
    SHELTER = "shelter"
    MEDICAL = "medical"
    SANITATION = "sanitation"
    PROTECTION = "protection"
    EDUCATION = "education"
    LIVELIHOOD = "livelihood"
    COMMUNICATION = "communication"
    TRANSPORTATION = "transportation"


class Incident(Base):
    """
    SQLAlchemy model for incidents.
    
    An incident represents a crisis event that requires humanitarian response.
    Incidents evolve over time, so we track all updates as a series of
    snapshots that let us reconstruct the timeline.
    """
    __tablename__ = "incidents"
    
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    
    # human readable identifier
    incident_code: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    
    # basic incident information
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text)
    incident_type: Mapped[IncidentType] = mapped_column(
        SQLEnum(IncidentType),
        nullable=False,
        index=True
    )
    severity: Mapped[IncidentSeverity] = mapped_column(
        SQLEnum(IncidentSeverity),
        nullable=False,
        index=True
    )
    status: Mapped[IncidentStatus] = mapped_column(
        SQLEnum(IncidentStatus),
        nullable=False,
        default=IncidentStatus.REPORTED,
        index=True
    )
    
    # affected area - can be a point, polygon, or multi-polygon
    # we store the centroid separately for quick distance queries
    affected_area = Column(Geometry("GEOMETRY", srid=4326))
    centroid = Column(Geometry("POINT", srid=4326))
    
    # human readable location
    location_name: Mapped[str] = mapped_column(String(255), nullable=False)
    country_code: Mapped[str] = mapped_column(String(3), index=True)  # ISO 3166-1 alpha-3
    admin_level_1: Mapped[Optional[str]] = mapped_column(String(100))  # state/province
    admin_level_2: Mapped[Optional[str]] = mapped_column(String(100))  # district/county
    
    # impact estimates
    population_affected: Mapped[Optional[int]] = mapped_column(Integer)
    population_displaced: Mapped[Optional[int]] = mapped_column(Integer)
    casualties_confirmed: Mapped[Optional[int]] = mapped_column(Integer)
    casualties_estimated: Mapped[Optional[int]] = mapped_column(Integer)
    buildings_damaged: Mapped[Optional[int]] = mapped_column(Integer)
    buildings_destroyed: Mapped[Optional[int]] = mapped_column(Integer)
    
    # when the incident occurred vs when we learned about it
    occurred_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    reported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        nullable=False
    )
    
    # who reported and which org is leading the response
    reported_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    reporting_organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id"),
        nullable=False
    )
    lead_organization_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id")
    )
    
    # coordination info
    is_multi_agency: Mapped[bool] = mapped_column(Boolean, default=False)
    coordination_url: Mapped[Optional[str]] = mapped_column(String(500))  # link to OCHA or cluster site
    
    # priority scoring for allocation algorithm
    # higher scores get resources first
    priority_score: Mapped[float] = mapped_column(Float, default=0.0, index=True)
    
    # tags for filtering and categorization
    tags: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String(50)))
    
    # flexible metadata for custom fields
    metadata: Mapped[Optional[dict]] = mapped_column(JSONB, default={})
    
    # audit fields
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        onupdate=datetime.utcnow
    )
    
    # relationships
    needs = relationship("IncidentNeed", back_populates="incident", cascade="all, delete-orphan")
    updates = relationship(
        "IncidentUpdate",
        back_populates="incident",
        order_by="desc(IncidentUpdate.created_at)",
        cascade="all, delete-orphan"
    )
    attachments = relationship("IncidentAttachment", back_populates="incident", cascade="all, delete-orphan")
    allocations = relationship("Allocation", back_populates="incident")
    
    __table_args__ = (
        Index("idx_incidents_affected_area", affected_area, postgresql_using="gist"),
        Index("idx_incidents_centroid", centroid, postgresql_using="gist"),
        Index("idx_incidents_status_severity", status, severity),
        Index("idx_incidents_country_status", country_code, status),
    )


class IncidentNeed(Base):
    """
    Tracks specific needs for an incident.
    
    Each incident can have multiple needs (food, water, shelter, etc.) with
    their own quantities and fulfillment status.
    """
    __tablename__ = "incident_needs"
    
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    incident_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("incidents.id", ondelete="CASCADE"),
        nullable=False,
        index=True
    )
    
    category: Mapped[NeedCategory] = mapped_column(SQLEnum(NeedCategory), nullable=False)
    
    # what specifically is needed
    description: Mapped[str] = mapped_column(Text, nullable=False)
    
    # how much is needed vs how much has been committed/delivered
    quantity_needed: Mapped[float] = mapped_column(Float, nullable=False)
    quantity_committed: Mapped[float] = mapped_column(Float, default=0)
    quantity_delivered: Mapped[float] = mapped_column(Float, default=0)
    unit: Mapped[str] = mapped_column(String(50), nullable=False)
    
    # priority within this incident (1 = highest)
    priority: Mapped[int] = mapped_column(Integer, default=5)
    
    # deadline if time-sensitive
    needed_by: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    
    # specific location if different from incident centroid
    delivery_location = Column(Geometry("POINT", srid=4326))
    delivery_location_name: Mapped[Optional[str]] = mapped_column(String(255))
    
    # audit
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        onupdate=datetime.utcnow
    )
    
    incident = relationship("Incident", back_populates="needs")
    
    @property
    def fulfillment_percentage(self) -> float:
        """Calculate how much of this need has been met."""
        if self.quantity_needed == 0:
            return 100.0
        return min(100.0, (self.quantity_delivered / self.quantity_needed) * 100)
    
    @property
    def gap(self) -> float:
        """Calculate the remaining unfulfilled quantity."""
        return max(0, self.quantity_needed - self.quantity_committed)


class IncidentUpdate(Base):
    """
    Timestamped updates to an incident.
    
    This creates an append-only log of all changes and new information,
    letting us reconstruct the incident timeline.
    """
    __tablename__ = "incident_updates"
    
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    incident_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("incidents.id", ondelete="CASCADE"),
        nullable=False,
        index=True
    )
    
    # what changed
    update_type: Mapped[str] = mapped_column(String(50), nullable=False)  # status_change, assessment, etc
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    
    # structured changes for programmatic access
    changes: Mapped[Optional[dict]] = mapped_column(JSONB)
    
    # who made this update
    created_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        nullable=False,
        index=True
    )
    
    incident = relationship("Incident", back_populates="updates")


class IncidentAttachment(Base):
    """
    Files attached to incidents - photos, documents, assessments, etc.
    """
    __tablename__ = "incident_attachments"
    
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    incident_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("incidents.id", ondelete="CASCADE"),
        nullable=False,
        index=True
    )
    
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    storage_path: Mapped[str] = mapped_column(String(500), nullable=False)
    
    # optional metadata
    description: Mapped[Optional[str]] = mapped_column(Text)
    
    # if this is a geotagged photo
    location = Column(Geometry("POINT", srid=4326))
    captured_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    
    uploaded_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    
    incident = relationship("Incident", back_populates="attachments")


# pydantic schemas

class IncidentCreate(BaseModel):
    """Schema for creating a new incident."""
    title: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = None
    incident_type: IncidentType
    severity: IncidentSeverity
    
    # location - either provide coordinates or an area polygon
    latitude: float = Field(..., ge=-90, le=90)
    longitude: float = Field(..., ge=-180, le=180)
    location_name: str = Field(..., max_length=255)
    country_code: str = Field(..., min_length=3, max_length=3)
    admin_level_1: Optional[str] = None
    admin_level_2: Optional[str] = None
    
    # optional area as GeoJSON
    affected_area_geojson: Optional[dict] = None
    
    # impact estimates
    population_affected: Optional[int] = Field(None, ge=0)
    population_displaced: Optional[int] = Field(None, ge=0)
    
    occurred_at: Optional[datetime] = None
    tags: Optional[List[str]] = None
    metadata: Optional[dict] = None
    
    class Config:
        use_enum_values = True


class IncidentNeedCreate(BaseModel):
    """Schema for adding a need to an incident."""
    category: NeedCategory
    description: str
    quantity_needed: float = Field(..., gt=0)
    unit: str = Field(..., max_length=50)
    priority: int = Field(5, ge=1, le=10)
    needed_by: Optional[datetime] = None
    
    # optional specific delivery location
    delivery_latitude: Optional[float] = Field(None, ge=-90, le=90)
    delivery_longitude: Optional[float] = Field(None, ge=-180, le=180)
    delivery_location_name: Optional[str] = None


class IncidentUpdateCreate(BaseModel):
    """Schema for adding an update to an incident."""
    update_type: str = Field(..., max_length=50)
    title: str = Field(..., max_length=255)
    content: str
    changes: Optional[dict] = None


class IncidentResponse(BaseModel):
    """Schema for incident API responses."""
    id: uuid.UUID
    incident_code: str
    title: str
    description: Optional[str]
    incident_type: IncidentType
    severity: IncidentSeverity
    status: IncidentStatus
    
    latitude: float
    longitude: float
    location_name: str
    country_code: str
    
    population_affected: Optional[int]
    population_displaced: Optional[int]
    
    occurred_at: Optional[datetime]
    reported_at: datetime
    
    priority_score: float
    tags: Optional[List[str]]
    
    created_at: datetime
    updated_at: datetime
    
    class Config:
        from_attributes = True
