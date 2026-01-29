"""
Real-Time WebSocket Handler

Manages bidirectional communication between the server and connected clients.
This enables live updates for:
- Resource location tracking (GPS from field devices)
- Incident status changes
- Allocation progress updates
- System alerts and notifications

Built on top of FastAPI's WebSocket support with proper connection management,
authentication, and pub/sub patterns.
"""

import asyncio
import json
import uuid
from datetime import datetime
from typing import Dict, Set, List, Optional, Any, Callable
from dataclasses import dataclass, field
from enum import Enum
from collections import defaultdict
import structlog

from fastapi import WebSocket, WebSocketDisconnect, Depends, Query
from starlette.websockets import WebSocketState

logger = structlog.get_logger(__name__)


class MessageType(str, Enum):
    """Types of messages that flow through the WebSocket."""
    
    # client to server
    SUBSCRIBE = "subscribe"
    UNSUBSCRIBE = "unsubscribe"
    PING = "ping"
    LOCATION_UPDATE = "location_update"
    STATUS_UPDATE = "status_update"
    
    # server to client
    RESOURCE_MOVED = "resource_moved"
    INCIDENT_UPDATED = "incident_updated"
    ALLOCATION_PROGRESS = "allocation_progress"
    SYSTEM_ALERT = "system_alert"
    PONG = "pong"
    ERROR = "error"
    SUBSCRIBED = "subscribed"
    UNSUBSCRIBED = "unsubscribed"


class Channel(str, Enum):
    """Channels clients can subscribe to for filtered updates."""
    
    # global channels
    ALL_INCIDENTS = "incidents:all"
    ALL_RESOURCES = "resources:all"
    ALL_ALLOCATIONS = "allocations:all"
    SYSTEM_ALERTS = "system:alerts"
    
    # scoped channels use patterns like:
    # incidents:{incident_id}
    # resources:{resource_id}
    # organizations:{org_id}
    # regions:{region_code}


@dataclass
class ConnectedClient:
    """Represents a connected WebSocket client with metadata."""
    
    connection_id: str
    websocket: WebSocket
    user_id: Optional[str]
    organization_id: Optional[str]
    subscriptions: Set[str] = field(default_factory=set)
    connected_at: datetime = field(default_factory=datetime.utcnow)
    last_ping: datetime = field(default_factory=datetime.utcnow)
    metadata: Dict[str, Any] = field(default_factory=dict)
    
    # rate limiting
    message_count: int = 0
    message_window_start: datetime = field(default_factory=datetime.utcnow)


@dataclass
class WebSocketMessage:
    """A message sent through the WebSocket."""
    
    type: MessageType
    payload: Dict[str, Any]
    timestamp: datetime = field(default_factory=datetime.utcnow)
    message_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    
    def to_json(self) -> str:
        return json.dumps({
            "type": self.type.value,
            "payload": self.payload,
            "timestamp": self.timestamp.isoformat(),
            "messageId": self.message_id,
        })
    
    @classmethod
    def from_json(cls, data: str) -> "WebSocketMessage":
        parsed = json.loads(data)
        return cls(
            type=MessageType(parsed["type"]),
            payload=parsed.get("payload", {}),
            message_id=parsed.get("messageId", str(uuid.uuid4())),
        )


class ConnectionManager:
    """
    Manages all WebSocket connections and handles message routing.
    
    This is the core of our real-time system. It maintains connection state,
    handles pub/sub subscriptions, and routes messages to the right clients.
    """
    
    def __init__(
        self,
        max_connections_per_org: int = 100,
        heartbeat_interval: int = 30,
        message_rate_limit: int = 100,  # messages per minute
    ):
        # active connections indexed by connection_id
        self.connections: Dict[str, ConnectedClient] = {}
        
        # reverse lookups for efficient routing
        self.by_user: Dict[str, Set[str]] = defaultdict(set)
        self.by_organization: Dict[str, Set[str]] = defaultdict(set)
        self.by_subscription: Dict[str, Set[str]] = defaultdict(set)
        
        # configuration
        self.max_connections_per_org = max_connections_per_org
        self.heartbeat_interval = heartbeat_interval
        self.message_rate_limit = message_rate_limit
        
        # message handlers for different message types
        self.handlers: Dict[MessageType, Callable] = {}
        
        # metrics
        self.total_messages_sent = 0
        self.total_messages_received = 0
        
        logger.info("connection_manager_initialized")
    
    async def connect(
        self,
        websocket: WebSocket,
        user_id: Optional[str] = None,
        organization_id: Optional[str] = None,
    ) -> ConnectedClient:
        """
        Accept a new WebSocket connection and register the client.
        """
        # check org connection limit
        if organization_id:
            org_connections = len(self.by_organization.get(organization_id, set()))
            if org_connections >= self.max_connections_per_org:
                await websocket.close(code=4029, reason="Connection limit reached")
                raise ConnectionError("Organization connection limit exceeded")
        
        await websocket.accept()
        
        connection_id = str(uuid.uuid4())
        
        client = ConnectedClient(
            connection_id=connection_id,
            websocket=websocket,
            user_id=user_id,
            organization_id=organization_id,
        )
        
        # register in all lookups
        self.connections[connection_id] = client
        
        if user_id:
            self.by_user[user_id].add(connection_id)
        
        if organization_id:
            self.by_organization[organization_id].add(connection_id)
        
        logger.info(
            "client_connected",
            connection_id=connection_id,
            user_id=user_id,
            org_id=organization_id,
            total_connections=len(self.connections),
        )
        
        # send welcome message
        await self._send(client, WebSocketMessage(
            type=MessageType.SYSTEM_ALERT,
            payload={
                "message": "Connected to NEXUS Relief real-time feed",
                "connectionId": connection_id,
                "serverTime": datetime.utcnow().isoformat(),
            },
        ))
        
        return client
    
    async def disconnect(self, connection_id: str) -> None:
        """
        Clean up when a client disconnects.
        """
        client = self.connections.get(connection_id)
        if not client:
            return
        
        # remove from all lookups
        del self.connections[connection_id]
        
        if client.user_id:
            self.by_user[client.user_id].discard(connection_id)
        
        if client.organization_id:
            self.by_organization[client.organization_id].discard(connection_id)
        
        for channel in client.subscriptions:
            self.by_subscription[channel].discard(connection_id)
        
        logger.info(
            "client_disconnected",
            connection_id=connection_id,
            duration_seconds=(datetime.utcnow() - client.connected_at).total_seconds(),
        )
    
    async def subscribe(self, connection_id: str, channel: str) -> bool:
        """
        Subscribe a client to a channel.
        """
        client = self.connections.get(connection_id)
        if not client:
            return False
        
        # validate channel access
        if not self._can_access_channel(client, channel):
            await self._send(client, WebSocketMessage(
                type=MessageType.ERROR,
                payload={"message": "Access denied to channel", "channel": channel},
            ))
            return False
        
        client.subscriptions.add(channel)
        self.by_subscription[channel].add(connection_id)
        
        await self._send(client, WebSocketMessage(
            type=MessageType.SUBSCRIBED,
            payload={"channel": channel},
        ))
        
        logger.debug("client_subscribed", connection_id=connection_id, channel=channel)
        return True
    
    async def unsubscribe(self, connection_id: str, channel: str) -> bool:
        """
        Unsubscribe a client from a channel.
        """
        client = self.connections.get(connection_id)
        if not client:
            return False
        
        client.subscriptions.discard(channel)
        self.by_subscription[channel].discard(connection_id)
        
        await self._send(client, WebSocketMessage(
            type=MessageType.UNSUBSCRIBED,
            payload={"channel": channel},
        ))
        
        return True
    
    def _can_access_channel(self, client: ConnectedClient, channel: str) -> bool:
        """
        Check if a client has permission to subscribe to a channel.
        
        Organizations can only see their own data plus public channels.
        """
        # public channels are accessible to all
        if channel.startswith("incidents:") or channel == Channel.SYSTEM_ALERTS.value:
            return True
        
        # organization-scoped channels require membership
        if channel.startswith("organizations:"):
            org_id = channel.split(":")[1]
            return client.organization_id == org_id
        
        # resource channels may be restricted based on sharing settings
        # for now allow all authenticated users
        return client.user_id is not None
    
    async def broadcast_to_channel(
        self,
        channel: str,
        message: WebSocketMessage,
        exclude: Optional[Set[str]] = None,
    ) -> int:
        """
        Send a message to all subscribers of a channel.
        Returns the number of clients that received the message.
        """
        exclude = exclude or set()
        sent_count = 0
        
        subscriber_ids = self.by_subscription.get(channel, set())
        
        for connection_id in subscriber_ids:
            if connection_id in exclude:
                continue
            
            client = self.connections.get(connection_id)
            if client:
                success = await self._send(client, message)
                if success:
                    sent_count += 1
        
        self.total_messages_sent += sent_count
        
        logger.debug(
            "broadcast_complete",
            channel=channel,
            recipients=sent_count,
            message_type=message.type.value,
        )
        
        return sent_count
    
    async def broadcast_to_organization(
        self,
        organization_id: str,
        message: WebSocketMessage,
    ) -> int:
        """
        Send a message to all connected users in an organization.
        """
        sent_count = 0
        
        connection_ids = self.by_organization.get(organization_id, set())
        
        for connection_id in connection_ids:
            client = self.connections.get(connection_id)
            if client:
                success = await self._send(client, message)
                if success:
                    sent_count += 1
        
        self.total_messages_sent += sent_count
        return sent_count
    
    async def send_to_user(
        self,
        user_id: str,
        message: WebSocketMessage,
    ) -> int:
        """
        Send a message to a specific user (all their connections).
        """
        sent_count = 0
        
        connection_ids = self.by_user.get(user_id, set())
        
        for connection_id in connection_ids:
            client = self.connections.get(connection_id)
            if client:
                success = await self._send(client, message)
                if success:
                    sent_count += 1
        
        self.total_messages_sent += sent_count
        return sent_count
    
    async def _send(self, client: ConnectedClient, message: WebSocketMessage) -> bool:
        """
        Send a message to a single client.
        """
        try:
            if client.websocket.client_state == WebSocketState.CONNECTED:
                await client.websocket.send_text(message.to_json())
                return True
        except Exception as e:
            logger.warning("send_failed", connection_id=client.connection_id, error=str(e))
            # connection is probably dead, clean it up
            await self.disconnect(client.connection_id)
        
        return False
    
    async def handle_message(self, connection_id: str, raw_message: str) -> None:
        """
        Process an incoming message from a client.
        """
        client = self.connections.get(connection_id)
        if not client:
            return
        
        self.total_messages_received += 1
        
        # rate limiting check
        if not self._check_rate_limit(client):
            await self._send(client, WebSocketMessage(
                type=MessageType.ERROR,
                payload={"message": "Rate limit exceeded"},
            ))
            return
        
        try:
            message = WebSocketMessage.from_json(raw_message)
        except (json.JSONDecodeError, KeyError, ValueError) as e:
            await self._send(client, WebSocketMessage(
                type=MessageType.ERROR,
                payload={"message": "Invalid message format", "details": str(e)},
            ))
            return
        
        # route to appropriate handler
        if message.type == MessageType.PING:
            client.last_ping = datetime.utcnow()
            await self._send(client, WebSocketMessage(
                type=MessageType.PONG,
                payload={"serverTime": datetime.utcnow().isoformat()},
            ))
        
        elif message.type == MessageType.SUBSCRIBE:
            channel = message.payload.get("channel")
            if channel:
                await self.subscribe(connection_id, channel)
        
        elif message.type == MessageType.UNSUBSCRIBE:
            channel = message.payload.get("channel")
            if channel:
                await self.unsubscribe(connection_id, channel)
        
        elif message.type == MessageType.LOCATION_UPDATE:
            await self._handle_location_update(client, message)
        
        elif message.type == MessageType.STATUS_UPDATE:
            await self._handle_status_update(client, message)
        
        else:
            # check for custom handlers
            handler = self.handlers.get(message.type)
            if handler:
                await handler(client, message)
    
    def _check_rate_limit(self, client: ConnectedClient) -> bool:
        """
        Check if client is within rate limits.
        """
        now = datetime.utcnow()
        window_duration = (now - client.message_window_start).total_seconds()
        
        # reset window every minute
        if window_duration >= 60:
            client.message_count = 0
            client.message_window_start = now
        
        client.message_count += 1
        return client.message_count <= self.message_rate_limit
    
    async def _handle_location_update(
        self,
        client: ConnectedClient,
        message: WebSocketMessage,
    ) -> None:
        """
        Process a GPS location update from a field device.
        """
        payload = message.payload
        resource_id = payload.get("resourceId")
        latitude = payload.get("latitude")
        longitude = payload.get("longitude")
        accuracy = payload.get("accuracy")
        
        if not all([resource_id, latitude is not None, longitude is not None]):
            return
        
        # broadcast to anyone watching this resource
        await self.broadcast_to_channel(
            f"resources:{resource_id}",
            WebSocketMessage(
                type=MessageType.RESOURCE_MOVED,
                payload={
                    "resourceId": resource_id,
                    "latitude": latitude,
                    "longitude": longitude,
                    "accuracy": accuracy,
                    "timestamp": datetime.utcnow().isoformat(),
                    "reportedBy": client.user_id,
                },
            ),
        )
        
        # also broadcast to the all resources channel
        await self.broadcast_to_channel(
            Channel.ALL_RESOURCES.value,
            WebSocketMessage(
                type=MessageType.RESOURCE_MOVED,
                payload={
                    "resourceId": resource_id,
                    "latitude": latitude,
                    "longitude": longitude,
                },
            ),
        )
    
    async def _handle_status_update(
        self,
        client: ConnectedClient,
        message: WebSocketMessage,
    ) -> None:
        """
        Process a status update for an incident or resource.
        """
        payload = message.payload
        entity_type = payload.get("entityType")  # incident or resource
        entity_id = payload.get("entityId")
        new_status = payload.get("status")
        
        if not all([entity_type, entity_id, new_status]):
            return
        
        if entity_type == "incident":
            await self.broadcast_to_channel(
                f"incidents:{entity_id}",
                WebSocketMessage(
                    type=MessageType.INCIDENT_UPDATED,
                    payload={
                        "incidentId": entity_id,
                        "status": new_status,
                        "updatedBy": client.user_id,
                        "timestamp": datetime.utcnow().isoformat(),
                    },
                ),
            )
    
    def register_handler(
        self,
        message_type: MessageType,
        handler: Callable,
    ) -> None:
        """
        Register a custom handler for a message type.
        """
        self.handlers[message_type] = handler
    
    async def run_heartbeat(self) -> None:
        """
        Background task that sends periodic heartbeats and cleans up stale connections.
        """
        while True:
            await asyncio.sleep(self.heartbeat_interval)
            
            now = datetime.utcnow()
            stale_threshold = self.heartbeat_interval * 3
            
            stale_connections = []
            
            for connection_id, client in self.connections.items():
                time_since_ping = (now - client.last_ping).total_seconds()
                
                if time_since_ping > stale_threshold:
                    stale_connections.append(connection_id)
            
            for connection_id in stale_connections:
                logger.info("disconnecting_stale_client", connection_id=connection_id)
                await self.disconnect(connection_id)
            
            if stale_connections:
                logger.info(
                    "heartbeat_cleanup",
                    removed_count=len(stale_connections),
                    remaining_connections=len(self.connections),
                )
    
    def get_stats(self) -> Dict[str, Any]:
        """
        Get current connection statistics.
        """
        return {
            "total_connections": len(self.connections),
            "connections_by_org": {
                org_id: len(conns)
                for org_id, conns in self.by_organization.items()
            },
            "active_subscriptions": {
                channel: len(subscribers)
                for channel, subscribers in self.by_subscription.items()
                if subscribers
            },
            "total_messages_sent": self.total_messages_sent,
            "total_messages_received": self.total_messages_received,
        }


# global connection manager instance
connection_manager = ConnectionManager()


# FastAPI WebSocket endpoint
async def websocket_endpoint(
    websocket: WebSocket,
    token: Optional[str] = Query(None),
):
    """
    WebSocket endpoint for real-time updates.
    
    Clients connect with an auth token and can then subscribe to channels.
    """
    # validate token and extract user info
    # in production this would verify JWT
    user_id = None
    organization_id = None
    
    if token:
        # simplified token parsing for demo
        # real implementation would verify JWT signature
        try:
            # assume token format is user_id:org_id for demo
            parts = token.split(":")
            user_id = parts[0] if len(parts) > 0 else None
            organization_id = parts[1] if len(parts) > 1 else None
        except Exception:
            pass
    
    try:
        client = await connection_manager.connect(
            websocket,
            user_id=user_id,
            organization_id=organization_id,
        )
        
        # auto-subscribe to organization channel if authenticated
        if organization_id:
            await connection_manager.subscribe(
                client.connection_id,
                f"organizations:{organization_id}",
            )
        
        # message handling loop
        while True:
            try:
                data = await websocket.receive_text()
                await connection_manager.handle_message(client.connection_id, data)
            except WebSocketDisconnect:
                break
    
    except ConnectionError:
        # connection was rejected
        pass
    
    finally:
        if client:
            await connection_manager.disconnect(client.connection_id)


# helper functions for other parts of the app to send real-time updates

async def notify_resource_update(
    resource_id: str,
    update_type: str,
    data: Dict[str, Any],
) -> int:
    """
    Notify subscribers about a resource update.
    """
    message = WebSocketMessage(
        type=MessageType.RESOURCE_MOVED,
        payload={
            "resourceId": resource_id,
            "updateType": update_type,
            **data,
        },
    )
    
    # send to specific resource channel and global channel
    count = await connection_manager.broadcast_to_channel(
        f"resources:{resource_id}",
        message,
    )
    count += await connection_manager.broadcast_to_channel(
        Channel.ALL_RESOURCES.value,
        message,
    )
    
    return count


async def notify_incident_update(
    incident_id: str,
    update_type: str,
    data: Dict[str, Any],
) -> int:
    """
    Notify subscribers about an incident update.
    """
    message = WebSocketMessage(
        type=MessageType.INCIDENT_UPDATED,
        payload={
            "incidentId": incident_id,
            "updateType": update_type,
            **data,
        },
    )
    
    count = await connection_manager.broadcast_to_channel(
        f"incidents:{incident_id}",
        message,
    )
    count += await connection_manager.broadcast_to_channel(
        Channel.ALL_INCIDENTS.value,
        message,
    )
    
    return count


async def notify_allocation_progress(
    allocation_id: str,
    progress_percent: float,
    status: str,
    details: Optional[Dict] = None,
) -> int:
    """
    Notify subscribers about allocation progress.
    """
    message = WebSocketMessage(
        type=MessageType.ALLOCATION_PROGRESS,
        payload={
            "allocationId": allocation_id,
            "progressPercent": progress_percent,
            "status": status,
            "details": details or {},
            "timestamp": datetime.utcnow().isoformat(),
        },
    )
    
    return await connection_manager.broadcast_to_channel(
        Channel.ALL_ALLOCATIONS.value,
        message,
    )


async def send_system_alert(
    alert_type: str,
    message_text: str,
    severity: str = "info",
    target_org: Optional[str] = None,
) -> int:
    """
    Send a system-wide or organization-specific alert.
    """
    message = WebSocketMessage(
        type=MessageType.SYSTEM_ALERT,
        payload={
            "alertType": alert_type,
            "message": message_text,
            "severity": severity,
            "timestamp": datetime.utcnow().isoformat(),
        },
    )
    
    if target_org:
        return await connection_manager.broadcast_to_organization(target_org, message)
    else:
        return await connection_manager.broadcast_to_channel(
            Channel.SYSTEM_ALERTS.value,
            message,
        )
