"""
Security Module

Handles authentication, authorization, and permission checking across the platform.
We use JWT tokens for stateless auth and implement organization-scoped RBAC.
"""

from datetime import datetime, timedelta
from typing import Optional, List, Set
from enum import Enum
import hashlib
import secrets

from fastapi import Depends, HTTPException, status, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from jose import JWTError, jwt
from passlib.context import CryptContext
from pydantic import BaseModel
import structlog

from app.core.config import settings

logger = structlog.get_logger(__name__)

# password hashing configuration using bcrypt
# bcrypt is slow by design which makes brute force attacks expensive
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# bearer token extractor for protected endpoints
security = HTTPBearer()


class Permission(str, Enum):
    """
    Granular permissions that can be assigned to roles.
    
    We follow the principle of least privilege here, giving users only
    the specific permissions they need rather than broad access.
    """
    # resource management
    RESOURCE_VIEW = "resource:view"
    RESOURCE_CREATE = "resource:create"
    RESOURCE_UPDATE = "resource:update"
    RESOURCE_DELETE = "resource:delete"
    RESOURCE_TRANSFER = "resource:transfer"
    
    # incident management
    INCIDENT_VIEW = "incident:view"
    INCIDENT_CREATE = "incident:create"
    INCIDENT_UPDATE = "incident:update"
    INCIDENT_CLOSE = "incident:close"
    INCIDENT_ESCALATE = "incident:escalate"
    
    # allocation and optimization
    ALLOCATION_VIEW = "allocation:view"
    ALLOCATION_REQUEST = "allocation:request"
    ALLOCATION_APPROVE = "allocation:approve"
    ALLOCATION_OVERRIDE = "allocation:override"
    
    # organization management
    ORG_VIEW = "org:view"
    ORG_MANAGE_MEMBERS = "org:manage_members"
    ORG_MANAGE_SETTINGS = "org:manage_settings"
    ORG_MANAGE_SHARING = "org:manage_sharing"
    
    # analytics and reporting
    ANALYTICS_VIEW = "analytics:view"
    ANALYTICS_EXPORT = "analytics:export"
    
    # system administration
    ADMIN_USERS = "admin:users"
    ADMIN_SYSTEM = "admin:system"
    ADMIN_AUDIT = "admin:audit"


class Role(str, Enum):
    """
    Predefined roles with bundled permissions.
    
    Most users will be assigned a role rather than individual permissions.
    We can still grant additional permissions beyond the role if needed.
    """
    # field workers collecting data and reporting incidents
    FIELD_WORKER = "field_worker"
    
    # logistics coordinators managing resources and routes
    COORDINATOR = "coordinator"
    
    # managers who can approve allocations and manage team
    MANAGER = "manager"
    
    # organization administrators with full org access
    ORG_ADMIN = "org_admin"
    
    # platform administrators (Nexus staff only)
    PLATFORM_ADMIN = "platform_admin"


# mapping of roles to their default permissions
# managers automatically get coordinator permissions, coordinators get field worker, etc
ROLE_PERMISSIONS: dict[Role, Set[Permission]] = {
    Role.FIELD_WORKER: {
        Permission.RESOURCE_VIEW,
        Permission.INCIDENT_VIEW,
        Permission.INCIDENT_CREATE,
        Permission.ALLOCATION_VIEW,
        Permission.ANALYTICS_VIEW,
    },
    Role.COORDINATOR: {
        Permission.RESOURCE_VIEW,
        Permission.RESOURCE_CREATE,
        Permission.RESOURCE_UPDATE,
        Permission.INCIDENT_VIEW,
        Permission.INCIDENT_CREATE,
        Permission.INCIDENT_UPDATE,
        Permission.ALLOCATION_VIEW,
        Permission.ALLOCATION_REQUEST,
        Permission.ANALYTICS_VIEW,
        Permission.ANALYTICS_EXPORT,
    },
    Role.MANAGER: {
        Permission.RESOURCE_VIEW,
        Permission.RESOURCE_CREATE,
        Permission.RESOURCE_UPDATE,
        Permission.RESOURCE_DELETE,
        Permission.RESOURCE_TRANSFER,
        Permission.INCIDENT_VIEW,
        Permission.INCIDENT_CREATE,
        Permission.INCIDENT_UPDATE,
        Permission.INCIDENT_CLOSE,
        Permission.INCIDENT_ESCALATE,
        Permission.ALLOCATION_VIEW,
        Permission.ALLOCATION_REQUEST,
        Permission.ALLOCATION_APPROVE,
        Permission.ORG_VIEW,
        Permission.ANALYTICS_VIEW,
        Permission.ANALYTICS_EXPORT,
    },
    Role.ORG_ADMIN: {
        # org admins get everything except platform admin permissions
        perm for perm in Permission if not perm.value.startswith("admin:")
    },
    Role.PLATFORM_ADMIN: {
        # platform admins get absolutely everything
        perm for perm in Permission
    },
}


class TokenData(BaseModel):
    """Data encoded in JWT tokens."""
    user_id: str
    email: str
    org_id: str
    role: Role
    permissions: List[str]
    exp: datetime
    iat: datetime
    jti: str  # unique token id for revocation


class UserContext(BaseModel):
    """
    Current user context extracted from the request.
    
    This gets injected into route handlers so they can check permissions
    and scope queries to the user's organization.
    """
    user_id: str
    email: str
    org_id: str
    role: Role
    permissions: Set[Permission]
    token_id: str
    
    def has_permission(self, permission: Permission) -> bool:
        """Check if the user has a specific permission."""
        return permission in self.permissions
    
    def require_permission(self, permission: Permission) -> None:
        """Raise an exception if the user lacks a permission."""
        if not self.has_permission(permission):
            logger.warning(
                "permission_denied",
                user_id=self.user_id,
                required_permission=permission.value,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Permission denied: {permission.value} required",
            )
    
    def can_access_org(self, org_id: str) -> bool:
        """Check if the user can access a specific organization."""
        # platform admins can access any org
        if self.role == Role.PLATFORM_ADMIN:
            return True
        # other users can only access their own org
        return self.org_id == org_id


def hash_password(password: str) -> str:
    """Hash a password for storage."""
    return pwd_context.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against its hash."""
    return pwd_context.verify(plain_password, hashed_password)


def create_access_token(
    user_id: str,
    email: str,
    org_id: str,
    role: Role,
    additional_permissions: Optional[List[Permission]] = None,
) -> str:
    """
    Create a JWT access token for a user.
    
    The token contains all the information needed to authorize requests
    without hitting the database on every request.
    """
    # get base permissions for the role
    permissions = ROLE_PERMISSIONS.get(role, set()).copy()
    
    # add any additional permissions granted beyond the role
    if additional_permissions:
        permissions.update(additional_permissions)
    
    now = datetime.utcnow()
    expires = now + timedelta(minutes=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES)
    
    # generate a unique token id so we can revoke specific tokens
    token_id = secrets.token_urlsafe(16)
    
    token_data = {
        "user_id": user_id,
        "email": email,
        "org_id": org_id,
        "role": role.value,
        "permissions": [p.value for p in permissions],
        "exp": expires,
        "iat": now,
        "jti": token_id,
    }
    
    return jwt.encode(token_data, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def create_refresh_token(user_id: str) -> str:
    """
    Create a refresh token for obtaining new access tokens.
    
    Refresh tokens live longer but contain minimal claims. They can only
    be used to get new access tokens, not to authorize API requests.
    """
    now = datetime.utcnow()
    expires = now + timedelta(days=settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS)
    
    token_data = {
        "user_id": user_id,
        "type": "refresh",
        "exp": expires,
        "iat": now,
        "jti": secrets.token_urlsafe(16),
    }
    
    return jwt.encode(token_data, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def decode_token(token: str) -> TokenData:
    """
    Decode and validate a JWT token.
    
    Raises an exception if the token is invalid, expired, or tampered with.
    """
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
        )
        
        return TokenData(
            user_id=payload["user_id"],
            email=payload["email"],
            org_id=payload["org_id"],
            role=Role(payload["role"]),
            permissions=payload["permissions"],
            exp=datetime.fromtimestamp(payload["exp"]),
            iat=datetime.fromtimestamp(payload["iat"]),
            jti=payload["jti"],
        )
    except JWTError as e:
        logger.warning("token_decode_failed", error=str(e))
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
) -> UserContext:
    """
    Dependency that extracts and validates the current user from the request.
    
    Use this in route handlers to get the authenticated user context:
    
        @router.get("/resources")
        async def list_resources(user: UserContext = Depends(get_current_user)):
            # user is now available with permissions checked
    """
    token_data = decode_token(credentials.credentials)
    
    # in production we'd also check if the token has been revoked
    # by looking it up in redis using the jti
    
    return UserContext(
        user_id=token_data.user_id,
        email=token_data.email,
        org_id=token_data.org_id,
        role=token_data.role,
        permissions={Permission(p) for p in token_data.permissions},
        token_id=token_data.jti,
    )


def require_permission(permission: Permission):
    """
    Dependency factory that checks for a specific permission.
    
    Use this to protect routes that require specific permissions:
    
        @router.delete("/resources/{id}")
        async def delete_resource(
            id: str,
            user: UserContext = Depends(require_permission(Permission.RESOURCE_DELETE))
        ):
            # only users with RESOURCE_DELETE can reach here
    """
    async def check_permission(user: UserContext = Depends(get_current_user)) -> UserContext:
        user.require_permission(permission)
        return user
    
    return check_permission


def require_any_permission(*permissions: Permission):
    """
    Dependency that checks if the user has any of the specified permissions.
    
    Useful when multiple permissions could grant access to a resource.
    """
    async def check_permissions(user: UserContext = Depends(get_current_user)) -> UserContext:
        if not any(user.has_permission(p) for p in permissions):
            logger.warning(
                "permission_denied",
                user_id=user.user_id,
                required_any=permission_names,
            )
            permission_names = [p.value for p in permissions]
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Permission denied: one of {permission_names} required",
            )
        return user
    
    return check_permissions


def require_role(role: Role):
    """
    Dependency that checks for a minimum role level.
    
    Role hierarchy: field_worker < coordinator < manager < org_admin < platform_admin
    """
    role_hierarchy = [
        Role.FIELD_WORKER,
        Role.COORDINATOR,
        Role.MANAGER,
        Role.ORG_ADMIN,
        Role.PLATFORM_ADMIN,
    ]
    
    async def check_role(user: UserContext = Depends(get_current_user)) -> UserContext:
        user_level = role_hierarchy.index(user.role)
        required_level = role_hierarchy.index(role)
        
        if user_level < required_level:
            logger.warning(
                "role_denied",
                user_id=user.user_id,
                user_role=user.role.value,
                required_role=role.value,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Insufficient role: {role.value} or higher required",
            )
        return user
    
    return check_role


def generate_api_key() -> tuple[str, str]:
    """
    Generate an API key pair for service-to-service auth.
    
    Returns the key to give to the client and the hash to store.
    We never store the actual key, only its hash.
    """
    key = secrets.token_urlsafe(32)
    key_hash = hashlib.sha256(key.encode()).hexdigest()
    
    return key, key_hash


def verify_api_key(key: str, key_hash: str) -> bool:
    """Verify an API key against its stored hash."""
    computed_hash = hashlib.sha256(key.encode()).hexdigest()
    return secrets.compare_digest(computed_hash, key_hash)
