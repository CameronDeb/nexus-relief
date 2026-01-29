"""
Resource Models

Represents all physical assets tracked in the system: supplies, vehicles, equipment,
and personnel. Each resource has a current location, status, and owning organization.
"""

from datetime import datetime
from typing import Optional, List
from enum import Enum
import uuid

from sqlalchemy import (
    Column, String, Integer, Float, DateTime, ForeignKey, 
    Enum as SQLEnum, Text, Boolean, Index, CheckConstraint
)
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import relationship, Mapped, mapped_column
from geoalchemy2 import Geometry
from pydantic import BaseModel, Field, validator

from app.core.database import Base


class ResourceType(str, Enum):
    """Categories of trackable resources."""
    # supplies that get consumed
    FOOD = "food"
    WATER = "water"
    MEDICAL = "medical"
    SHELTER = "shelter"
    HYGIENE = "hygiene"
    CLOTHING = "clothing"
    FUEL = "fuel"
    
    # equipment that gets deployed and returned
    GENERATOR = "generator"
    COMMUNICATION = "communication"
    LIGHTING = "lighting"
    TOOLS = "tools"
    
    # vehicles for transport
    TRUCK = "truck"
    VAN = "van"
    HELICOPTER = "helicopter"
    BOAT = "boat"
    AMBULANCE = "ambulance"
    
    # personnel with specific skills
    MEDIC = "medic"
    ENGINEER = "engineer"
    LOGISTICS = "logistics"
    TRANSLATOR = "translator"
    DRIVER = "driver"


class ResourceStatus(str, Enum):
    """Current operational status of a resource."""
    AVAILABLE = "available"      # ready for deployment
    RESERVED = "reserved"        # allocated but not yet deployed
    IN_TRANSIT = "in_transit"    # moving to destination
    DEPLOYED = "deployed"        # actively in use at a location
    MAINTENANCE = "maintenance"  # temporarily unavailable
    DEPLETED = "depleted"        # consumed or destroyed
    RETURNED = "returned"        # back from deployment, needs inspection


class ResourceCondition(str, Enum):
    """Physical condition for equipment and vehicles."""
    EXCELLENT = "excellent"
    GOOD = "good"
    FAIR = "fair"
    POOR = "poor"
    DAMAGED = "damaged"
    UNUSABLE = "unusable"


class Resource(Base):
    """
    SQLAlchemy model for resources in the database.
    
    This is the core table that tracks everything in the system. We use PostGIS
    for location data so we can do efficient spatial queries like "find all
    water supplies within 50km of this point".
    """
    __tablename__ = "resources"
    
    # primary identifier - we use UUIDs so IDs can be generated client-side
    # for offline-first mobile apps
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), 
        primary_key=True, 
        default=uuid.uuid4
    )
    
    # human readable identifier that organizations can customize
    # like "TRUCK-001" or "MED-KIT-2024-0042"
    external_id: Mapped[Optional[str]] = mapped_column(String(100), index=True)
    
    # basic resource information
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text)
    resource_type: Mapped[ResourceType] = mapped_column(
        SQLEnum(ResourceType), 
        nullable=False,
        index=True
    )
    
    # for consumable supplies, track quantity and unit
    # null for equipment and personnel
    quantity: Mapped[Optional[float]] = mapped_column(Float)
    unit: Mapped[Optional[str]] = mapped_column(String(50))  # kg, liters, units, etc
    
    # current status and condition
    status: Mapped[ResourceStatus] = mapped_column(
        SQLEnum(ResourceStatus),
        nullable=False,
        default=ResourceStatus.AVAILABLE,
        index=True
    )
    condition: Mapped[Optional[ResourceCondition]] = mapped_column(
        SQLEnum(ResourceCondition)
    )
    
    # ownership - which organization controls this resource
    # we use this for row-level security and sharing policies
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True
    )
    organization = relationship("Organization", back_populates="resources")
    
    # current location as a PostGIS point
    # we store this in WGS84 (SRID 4326) which is what GPS uses
    location = Column(
        Geometry("POINT", srid=4326),
        nullable=True  # some resources might not have a known location
    )
    
    # human readable location name for display
    location_name: Mapped[Optional[str]] = mapped_column(String(255))
    
    # for resources currently at a warehouse or facility
    facility_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("facilities.id", ondelete="SET NULL")
    )
    
    # if this resource is assigned to an allocation
    current_allocation_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("allocations.id", ondelete="SET NULL")
    )
    
    # for vehicles - capacity info
    capacity_weight_kg: Mapped[Optional[float]] = mapped_column(Float)
    capacity_volume_m3: Mapped[Optional[float]] = mapped_column(Float)
    capacity_passengers: Mapped[Optional[int]] = mapped_column(Integer)
    
    # for personnel - skills and certifications
    # stored as JSONB so we can query against it efficiently
    skills: Mapped[Optional[dict]] = mapped_column(JSONB)
    certifications: Mapped[Optional[List[str]]] = mapped_column(JSONB)
    
    # expiration tracking for perishables and medical supplies
    expiration_date: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    
    # cost tracking for reporting and budgeting
    unit_cost: Mapped[Optional[float]] = mapped_column(Float)
    currency: Mapped[Optional[str]] = mapped_column(String(3), default="USD")
    
    # metadata for custom fields organizations might need
    metadata: Mapped[Optional[dict]] = mapped_column(JSONB, default={})
    
    # sharing controls - determines visibility to other organizations
    sharing_level: Mapped[str] = mapped_column(
        String(20),
        default="private",  # private, partners, public
        index=True
    )
    
    # audit fields
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False
    )
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True))
    updated_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True))
    
    # soft delete support - we rarely actually delete data
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    
    # relationships
    location_history = relationship(
        "ResourceLocationHistory",
        back_populates="resource",
        order_by="desc(ResourceLocationHistory.recorded_at)"
    )
    status_history = relationship(
        "ResourceStatusHistory",
        back_populates="resource",
        order_by="desc(ResourceStatusHistory.changed_at)"
    )
    
    # indexes for common query patterns
    __table_args__ = (
        # spatial index for location queries
        Index("idx_resources_location", location, postgresql_using="gist"),
        # composite index for filtering available resources by type
        Index("idx_resources_type_status", resource_type, status),
        # composite for org-scoped queries
        Index("idx_resources_org_type", organization_id, resource_type),
        # constraint to ensure quantities are non-negative
        CheckConstraint("quantity >= 0", name="check_quantity_non_negative"),
    )
    
    def __repr__(self):
        return f"<Resource {self.id}: {self.name} ({self.resource_type.value})>"


class ResourceLocationHistory(Base):
    """
    Tracks location changes over time for resources.
    
    This gives us a complete movement history which is useful for auditing,
    route optimization, and understanding deployment patterns.
    """
    __tablename__ = "resource_location_history"
    
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    resource_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("resources.id", ondelete="CASCADE"),
        nullable=False,
        index=True
    )
    
    # the location at this point in time
    location = Column(Geometry("POINT", srid=4326), nullable=False)
    location_name: Mapped[Optional[str]] = mapped_column(String(255))
    
    # when this location was recorded
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        nullable=False,
        index=True
    )
    
    # how we got this location - gps, manual entry, system inference
    source: Mapped[str] = mapped_column(String(50), default="gps")
    
    # accuracy in meters if from GPS
    accuracy_meters: Mapped[Optional[float]] = mapped_column(Float)
    
    resource = relationship("Resource", back_populates="location_history")
    
    __table_args__ = (
        Index("idx_location_history_resource_time", resource_id, recorded_at.desc()),
    )


class ResourceStatusHistory(Base):
    """
    Tracks status changes for audit trail and analytics.
    
    Every time a resource status changes, we record it here with who made
    the change and why.
    """
    __tablename__ = "resource_status_history"
    
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    resource_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("resources.id", ondelete="CASCADE"),
        nullable=False,
        index=True
    )
    
    # the status transition
    previous_status: Mapped[Optional[ResourceStatus]] = mapped_column(SQLEnum(ResourceStatus))
    new_status: Mapped[ResourceStatus] = mapped_column(SQLEnum(ResourceStatus), nullable=False)
    
    # when and who
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        nullable=False
    )
    changed_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True))
    
    # why - free text explanation
    reason: Mapped[Optional[str]] = mapped_column(Text)
    
    # if related to an allocation or incident
    allocation_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True))
    incident_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True))
    
    resource = relationship("Resource", back_populates="status_history")


# pydantic schemas for API request/response validation

class ResourceBase(BaseModel):
    """Base schema with common resource fields."""
    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = None
    resource_type: ResourceType
    quantity: Optional[float] = Field(None, ge=0)
    unit: Optional[str] = Field(None, max_length=50)
    status: ResourceStatus = ResourceStatus.AVAILABLE
    condition: Optional[ResourceCondition] = None
    external_id: Optional[str] = Field(None, max_length=100)
    
    class Config:
        use_enum_values = True


class ResourceCreate(ResourceBase):
    """Schema for creating a new resource."""
    latitude: Optional[float] = Field(None, ge=-90, le=90)
    longitude: Optional[float] = Field(None, ge=-180, le=180)
    location_name: Optional[str] = None
    facility_id: Optional[uuid.UUID] = None
    
    # vehicle specific
    capacity_weight_kg: Optional[float] = Field(None, ge=0)
    capacity_volume_m3: Optional[float] = Field(None, ge=0)
    capacity_passengers: Optional[int] = Field(None, ge=0)
    
    # personnel specific
    skills: Optional[dict] = None
    certifications: Optional[List[str]] = None
    
    # supply specific
    expiration_date: Optional[datetime] = None
    unit_cost: Optional[float] = Field(None, ge=0)
    currency: str = "USD"
    
    metadata: Optional[dict] = None
    sharing_level: str = "private"
    
    @validator("sharing_level")
    def validate_sharing_level(cls, v):
        allowed = ["private", "partners", "public"]
        if v not in allowed:
            raise ValueError(f"sharing_level must be one of {allowed}")
        return v


class ResourceUpdate(BaseModel):
    """Schema for updating an existing resource."""
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    description: Optional[str] = None
    quantity: Optional[float] = Field(None, ge=0)
    status: Optional[ResourceStatus] = None
    condition: Optional[ResourceCondition] = None
    latitude: Optional[float] = Field(None, ge=-90, le=90)
    longitude: Optional[float] = Field(None, ge=-180, le=180)
    location_name: Optional[str] = None
    metadata: Optional[dict] = None
    sharing_level: Optional[str] = None
    
    class Config:
        use_enum_values = True


class ResourceResponse(ResourceBase):
    """Schema for resource API responses."""
    id: uuid.UUID
    organization_id: uuid.UUID
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    location_name: Optional[str] = None
    facility_id: Optional[uuid.UUID] = None
    current_allocation_id: Optional[uuid.UUID] = None
    created_at: datetime
    updated_at: datetime
    
    class Config:
        from_attributes = True


class ResourceSearchParams(BaseModel):
    """Parameters for searching resources."""
    resource_types: Optional[List[ResourceType]] = None
    statuses: Optional[List[ResourceStatus]] = None
    latitude: Optional[float] = Field(None, ge=-90, le=90)
    longitude: Optional[float] = Field(None, ge=-180, le=180)
    radius_km: Optional[float] = Field(None, ge=0, le=500)
    organization_id: Optional[uuid.UUID] = None
    include_shared: bool = True
    query: Optional[str] = None  # text search on name/description
    limit: int = Field(50, ge=1, le=500)
    offset: int = Field(0, ge=0)
