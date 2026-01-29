"""
Resources API

Handles all operations related to resources: supplies, vehicles, equipment, personnel.
Supports spatial queries, filtering, and real-time location updates.
"""

from datetime import datetime
from typing import List, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, status, Query
from sqlalchemy import select, func, and_, or_
from sqlalchemy.ext.asyncio import AsyncSession
from geoalchemy2.functions import ST_DWithin, ST_Distance, ST_MakePoint, ST_SetSRID
import structlog

from app.core.database import get_session
from app.core.security import (
    get_current_user, require_permission, UserContext, Permission
)
from app.core.events import event_bus, EventType
from app.models.resource import (
    Resource, ResourceLocationHistory, ResourceStatusHistory,
    ResourceCreate, ResourceUpdate, ResourceResponse, ResourceSearchParams,
    ResourceType, ResourceStatus
)

logger = structlog.get_logger(__name__)
router = APIRouter()


@router.get("", response_model=List[ResourceResponse])
async def list_resources(
    # filter parameters
    resource_types: Optional[List[ResourceType]] = Query(None),
    statuses: Optional[List[ResourceStatus]] = Query(None),
    organization_id: Optional[uuid.UUID] = None,
    facility_id: Optional[uuid.UUID] = None,
    
    # spatial filter
    latitude: Optional[float] = Query(None, ge=-90, le=90),
    longitude: Optional[float] = Query(None, ge=-180, le=180),
    radius_km: Optional[float] = Query(None, ge=0, le=500),
    
    # text search
    query: Optional[str] = None,
    
    # include shared resources from other orgs
    include_shared: bool = True,
    
    # pagination
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    
    # dependencies
    session: AsyncSession = Depends(get_session),
    user: UserContext = Depends(require_permission(Permission.RESOURCE_VIEW)),
):
    """
    List resources with optional filtering.
    
    Resources are scoped by organization visibility rules:
    - Users see all resources owned by their organization
    - Users see resources from other orgs marked as 'partners' or 'public' sharing level
    - Platform admins see everything
    """
    logger.info(
        "listing_resources",
        user_id=user.user_id,
        org_id=user.org_id,
        filters={
            "types": resource_types,
            "statuses": statuses,
            "radius_km": radius_km,
        }
    )
    
    # build the base query
    stmt = select(Resource).where(Resource.is_deleted == False)
    
    # apply organization visibility rules
    # this is the key multi-tenancy logic
    if user.role.value != "platform_admin":
        visibility_conditions = [
            # always see own org's resources
            Resource.organization_id == uuid.UUID(user.org_id)
        ]
        
        if include_shared:
            # see other orgs' shared resources
            visibility_conditions.append(
                and_(
                    Resource.organization_id != uuid.UUID(user.org_id),
                    Resource.sharing_level.in_(["partners", "public"])
                )
            )
        
        stmt = stmt.where(or_(*visibility_conditions))
    
    # apply filters
    if resource_types:
        stmt = stmt.where(Resource.resource_type.in_(resource_types))
    
    if statuses:
        stmt = stmt.where(Resource.status.in_(statuses))
    
    if organization_id:
        stmt = stmt.where(Resource.organization_id == organization_id)
    
    if facility_id:
        stmt = stmt.where(Resource.facility_id == facility_id)
    
    # spatial filter - find resources within radius of a point
    if latitude is not None and longitude is not None and radius_km is not None:
        # convert km to meters for PostGIS
        radius_meters = radius_km * 1000
        
        # create the query point
        point = ST_SetSRID(ST_MakePoint(longitude, latitude), 4326)
        
        # use ST_DWithin for efficient spatial filtering
        # this uses the spatial index unlike a simple distance filter
        stmt = stmt.where(
            ST_DWithin(
                Resource.location,
                point,
                radius_meters,
                use_spheroid=True  # accurate distance on earth's surface
            )
        )
        
        # order by distance from the query point
        stmt = stmt.order_by(ST_Distance(Resource.location, point))
    else:
        # default ordering by updated time
        stmt = stmt.order_by(Resource.updated_at.desc())
    
    # text search on name and description
    if query:
        search_filter = or_(
            Resource.name.ilike(f"%{query}%"),
            Resource.description.ilike(f"%{query}%"),
            Resource.external_id.ilike(f"%{query}%"),
        )
        stmt = stmt.where(search_filter)
    
    # apply pagination
    stmt = stmt.limit(limit).offset(offset)
    
    # execute query
    result = await session.execute(stmt)
    resources = result.scalars().all()
    
    # convert to response format with lat/lng extracted from geometry
    responses = []
    for resource in resources:
        response = ResourceResponse.model_validate(resource)
        
        # extract coordinates from PostGIS point if present
        if resource.location is not None:
            # get coordinates using a subquery
            coord_stmt = select(
                func.ST_X(resource.location).label("lng"),
                func.ST_Y(resource.location).label("lat")
            )
            coord_result = await session.execute(coord_stmt)
            coords = coord_result.first()
            if coords:
                response.latitude = coords.lat
                response.longitude = coords.lng
        
        responses.append(response)
    
    return responses


@router.post("", response_model=ResourceResponse, status_code=status.HTTP_201_CREATED)
async def create_resource(
    resource_data: ResourceCreate,
    session: AsyncSession = Depends(get_session),
    user: UserContext = Depends(require_permission(Permission.RESOURCE_CREATE)),
):
    """
    Create a new resource.
    
    The resource is owned by the user's organization. Location can be
    provided as lat/lng coordinates.
    """
    logger.info(
        "creating_resource",
        user_id=user.user_id,
        resource_type=resource_data.resource_type,
        name=resource_data.name,
    )
    
    # build the resource object
    resource = Resource(
        name=resource_data.name,
        description=resource_data.description,
        resource_type=resource_data.resource_type,
        quantity=resource_data.quantity,
        unit=resource_data.unit,
        status=resource_data.status,
        condition=resource_data.condition,
        external_id=resource_data.external_id,
        organization_id=uuid.UUID(user.org_id),
        location_name=resource_data.location_name,
        facility_id=resource_data.facility_id,
        capacity_weight_kg=resource_data.capacity_weight_kg,
        capacity_volume_m3=resource_data.capacity_volume_m3,
        capacity_passengers=resource_data.capacity_passengers,
        skills=resource_data.skills,
        certifications=resource_data.certifications,
        expiration_date=resource_data.expiration_date,
        unit_cost=resource_data.unit_cost,
        currency=resource_data.currency,
        metadata=resource_data.metadata or {},
        sharing_level=resource_data.sharing_level,
        created_by=uuid.UUID(user.user_id),
        updated_by=uuid.UUID(user.user_id),
    )
    
    # set location if coordinates provided
    if resource_data.latitude is not None and resource_data.longitude is not None:
        resource.location = f"SRID=4326;POINT({resource_data.longitude} {resource_data.latitude})"
    
    session.add(resource)
    await session.commit()
    await session.refresh(resource)
    
    # record initial location in history
    if resource.location:
        location_history = ResourceLocationHistory(
            resource_id=resource.id,
            location=resource.location,
            location_name=resource.location_name,
            source="manual",
        )
        session.add(location_history)
    
    # record initial status
    status_history = ResourceStatusHistory(
        resource_id=resource.id,
        previous_status=None,
        new_status=resource.status,
        changed_by=uuid.UUID(user.user_id),
        reason="Resource created",
    )
    session.add(status_history)
    await session.commit()
    
    # publish event for other services
    await event_bus.publish(
        EventType.RESOURCE_CREATED,
        {
            "resource_id": str(resource.id),
            "resource_type": resource.resource_type.value,
            "organization_id": user.org_id,
        }
    )
    
    logger.info("resource_created", resource_id=str(resource.id))
    
    return ResourceResponse.model_validate(resource)


@router.get("/{resource_id}", response_model=ResourceResponse)
async def get_resource(
    resource_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: UserContext = Depends(require_permission(Permission.RESOURCE_VIEW)),
):
    """
    Get a single resource by ID.
    
    Returns 404 if the resource doesn't exist or the user doesn't have
    permission to view it.
    """
    resource = await _get_resource_with_access_check(session, resource_id, user)
    
    response = ResourceResponse.model_validate(resource)
    
    # extract coordinates
    if resource.location:
        coord_stmt = select(
            func.ST_X(resource.location).label("lng"),
            func.ST_Y(resource.location).label("lat")
        )
        coord_result = await session.execute(coord_stmt)
        coords = coord_result.first()
        if coords:
            response.latitude = coords.lat
            response.longitude = coords.lng
    
    return response


@router.patch("/{resource_id}", response_model=ResourceResponse)
async def update_resource(
    resource_id: uuid.UUID,
    update_data: ResourceUpdate,
    session: AsyncSession = Depends(get_session),
    user: UserContext = Depends(require_permission(Permission.RESOURCE_UPDATE)),
):
    """
    Update a resource.
    
    Only fields provided in the request body are updated. Status changes
    are recorded in history.
    """
    resource = await _get_resource_with_access_check(session, resource_id, user, require_ownership=True)
    
    logger.info(
        "updating_resource",
        resource_id=str(resource_id),
        user_id=user.user_id,
        updates=update_data.model_dump(exclude_unset=True),
    )
    
    # track status change for history
    old_status = resource.status
    
    # apply updates
    update_dict = update_data.model_dump(exclude_unset=True)
    
    # handle location update specially
    if "latitude" in update_dict and "longitude" in update_dict:
        lat = update_dict.pop("latitude")
        lng = update_dict.pop("longitude")
        if lat is not None and lng is not None:
            resource.location = f"SRID=4326;POINT({lng} {lat})"
            
            # record location change
            location_history = ResourceLocationHistory(
                resource_id=resource.id,
                location=resource.location,
                location_name=update_dict.get("location_name", resource.location_name),
                source="manual",
            )
            session.add(location_history)
    
    # apply remaining updates
    for field, value in update_dict.items():
        setattr(resource, field, value)
    
    resource.updated_by = uuid.UUID(user.user_id)
    
    # record status change if changed
    if "status" in update_dict and update_dict["status"] != old_status:
        status_history = ResourceStatusHistory(
            resource_id=resource.id,
            previous_status=old_status,
            new_status=update_dict["status"],
            changed_by=uuid.UUID(user.user_id),
            reason="Manual status update",
        )
        session.add(status_history)
    
    await session.commit()
    await session.refresh(resource)
    
    # publish update event
    await event_bus.publish(
        EventType.RESOURCE_UPDATED,
        {
            "resource_id": str(resource.id),
            "updates": update_dict,
            "organization_id": user.org_id,
        }
    )
    
    return ResourceResponse.model_validate(resource)


@router.delete("/{resource_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_resource(
    resource_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: UserContext = Depends(require_permission(Permission.RESOURCE_DELETE)),
):
    """
    Soft delete a resource.
    
    The resource is marked as deleted but not actually removed from the
    database for audit trail purposes.
    """
    resource = await _get_resource_with_access_check(session, resource_id, user, require_ownership=True)
    
    logger.info(
        "deleting_resource",
        resource_id=str(resource_id),
        user_id=user.user_id,
    )
    
    resource.is_deleted = True
    resource.deleted_at = datetime.utcnow()
    resource.updated_by = uuid.UUID(user.user_id)
    
    await session.commit()
    
    await event_bus.publish(
        EventType.RESOURCE_DELETED,
        {
            "resource_id": str(resource.id),
            "organization_id": user.org_id,
        }
    )


@router.post("/{resource_id}/location", response_model=ResourceResponse)
async def update_resource_location(
    resource_id: uuid.UUID,
    latitude: float = Query(..., ge=-90, le=90),
    longitude: float = Query(..., ge=-180, le=180),
    accuracy_meters: Optional[float] = None,
    source: str = "gps",
    session: AsyncSession = Depends(get_session),
    user: UserContext = Depends(require_permission(Permission.RESOURCE_UPDATE)),
):
    """
    Update resource location with GPS coordinates.
    
    This is a specialized endpoint for mobile apps sending frequent location
    updates. It's optimized for high throughput.
    """
    resource = await _get_resource_with_access_check(session, resource_id, user, require_ownership=True)
    
    # update current location
    resource.location = f"SRID=4326;POINT({longitude} {latitude})"
    resource.updated_at = datetime.utcnow()
    
    # record in history
    location_history = ResourceLocationHistory(
        resource_id=resource.id,
        location=resource.location,
        source=source,
        accuracy_meters=accuracy_meters,
    )
    session.add(location_history)
    
    await session.commit()
    await session.refresh(resource)
    
    # publish for real-time tracking subscribers
    await event_bus.publish(
        EventType.RESOURCE_LOCATION_UPDATED,
        {
            "resource_id": str(resource.id),
            "latitude": latitude,
            "longitude": longitude,
            "timestamp": datetime.utcnow().isoformat(),
        }
    )
    
    return ResourceResponse.model_validate(resource)


@router.get("/{resource_id}/history")
async def get_resource_history(
    resource_id: uuid.UUID,
    history_type: str = Query("all", regex="^(all|location|status)$"),
    limit: int = Query(100, ge=1, le=1000),
    session: AsyncSession = Depends(get_session),
    user: UserContext = Depends(require_permission(Permission.RESOURCE_VIEW)),
):
    """
    Get the history of changes for a resource.
    
    Returns location history, status history, or both depending on the
    history_type parameter.
    """
    resource = await _get_resource_with_access_check(session, resource_id, user)
    
    result = {}
    
    if history_type in ("all", "location"):
        stmt = (
            select(ResourceLocationHistory)
            .where(ResourceLocationHistory.resource_id == resource_id)
            .order_by(ResourceLocationHistory.recorded_at.desc())
            .limit(limit)
        )
        location_result = await session.execute(stmt)
        result["location_history"] = [
            {
                "recorded_at": h.recorded_at.isoformat(),
                "location_name": h.location_name,
                "source": h.source,
                "accuracy_meters": h.accuracy_meters,
            }
            for h in location_result.scalars()
        ]
    
    if history_type in ("all", "status"):
        stmt = (
            select(ResourceStatusHistory)
            .where(ResourceStatusHistory.resource_id == resource_id)
            .order_by(ResourceStatusHistory.changed_at.desc())
            .limit(limit)
        )
        status_result = await session.execute(stmt)
        result["status_history"] = [
            {
                "changed_at": h.changed_at.isoformat(),
                "previous_status": h.previous_status.value if h.previous_status else None,
                "new_status": h.new_status.value,
                "reason": h.reason,
            }
            for h in status_result.scalars()
        ]
    
    return result


async def _get_resource_with_access_check(
    session: AsyncSession,
    resource_id: uuid.UUID,
    user: UserContext,
    require_ownership: bool = False,
) -> Resource:
    """
    Helper to fetch a resource and verify access permissions.
    
    Raises 404 if not found or not accessible, 403 if ownership required
    but not met.
    """
    stmt = select(Resource).where(
        Resource.id == resource_id,
        Resource.is_deleted == False,
    )
    result = await session.execute(stmt)
    resource = result.scalar_one_or_none()
    
    if not resource:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Resource not found",
        )
    
    # check visibility
    is_owner = str(resource.organization_id) == user.org_id
    is_admin = user.role.value == "platform_admin"
    is_shared = resource.sharing_level in ("partners", "public")
    
    if not (is_owner or is_admin or is_shared):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Resource not found",  # intentionally vague for security
        )
    
    if require_ownership and not (is_owner or is_admin):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only modify resources owned by your organization",
        )
    
    return resource
