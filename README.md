# NEXUS Relief

## Real-Time Humanitarian Crisis Coordination Platform

NEXUS Relief is an open-source disaster response coordination system designed to optimize resource allocation across multiple aid organizations during natural disasters and humanitarian crises. Built with modern distributed systems architecture, it serves as the central nervous system for coordinating supplies, personnel, and logistics across NGOs, government agencies, and volunteer networks.

### The Problem

During major disasters, the humanitarian response ecosystem faces critical coordination failures:

- Multiple organizations operate in silos with no unified situational awareness
- Resource duplication in some areas while critical gaps exist in others
- Communication breakdowns between field workers, logistics teams, and command centers
- Inability to predict supply chain bottlenecks before they become critical
- No standardized way to share sensitive beneficiary data while preserving privacy

The 2010 Haiti earthquake response saw over 10,000 NGOs operating with minimal coordination, leading to massive inefficiencies. Hurricane Maria in Puerto Rico exposed similar gaps in federal and local response integration. NEXUS Relief aims to solve this coordination problem at scale.

### Solution Architecture

NEXUS Relief implements a hub-and-spoke coordination model where each participating organization maintains data sovereignty while contributing to a shared operational picture. The system consists of four primary layers:

**Data Ingestion Layer** handles real-time feeds from multiple sources including satellite imagery providers, weather services, population density databases, and direct field reports. We use Apache Kafka for stream processing, allowing us to handle burst traffic during crisis escalation without dropping critical updates.

**Coordination Engine** is the core of the system. It maintains the unified operational picture by aggregating and deconflicting data from all sources. Organizations can see what resources exist across the entire response ecosystem without exposing sensitive operational details they want to keep private.

**Optimization Service** runs our resource allocation algorithms. Given a set of needs (locations, population counts, required supplies) and available resources (warehouses, vehicles, personnel), it computes optimal distribution plans that minimize response time and maximize coverage. This uses a combination of linear programming for the base allocation and reinforcement learning for dynamic replanning as conditions change.

**Field Interface** provides mobile-first tools for workers on the ground. It works offline, syncing when connectivity is available, and provides turn-by-turn logistics guidance, beneficiary registration, and real-time incident reporting.

### Technical Deep Dive

#### Backend Services (Python/FastAPI)

The backend is structured as a collection of microservices communicating over gRPC for internal traffic and exposing REST endpoints for external integrations. Each service owns its data and exposes well-defined interfaces.

```
backend/
├── app/
│   ├── api/                    # REST endpoint definitions
│   │   ├── v1/
│   │   │   ├── resources.py    # Resource CRUD and queries
│   │   │   ├── incidents.py    # Incident reporting and tracking
│   │   │   ├── organizations.py # Org management and permissions
│   │   │   ├── allocations.py  # Allocation requests and results
│   │   │   └── analytics.py    # Dashboards and reporting
│   │   └── websocket.py        # Real-time coordination feeds
│   ├── core/
│   │   ├── config.py           # Environment and feature flags
│   │   ├── security.py         # JWT, RBAC, org-level permissions
│   │   ├── events.py           # Internal event bus
│   │   └── exceptions.py       # Structured error handling
│   ├── models/
│   │   ├── resource.py         # Supply items, vehicles, personnel
│   │   ├── incident.py         # Crisis events and updates
│   │   ├── organization.py     # Participating orgs and their config
│   │   ├── allocation.py       # Distribution plans
│   │   └── geospatial.py       # Location data with PostGIS types
│   ├── services/
│   │   ├── resource_service.py # Business logic for resource management
│   │   ├── allocation_service.py # Triggers optimization runs
│   │   ├── notification_service.py # Multi-channel alerts
│   │   └── sync_service.py     # Offline-first data reconciliation
│   └── utils/
│       ├── geo.py              # Geospatial calculations
│       ├── validators.py       # Input sanitization
│       └── formatters.py       # Response serialization helpers
```

#### Database Design

We use PostgreSQL with PostGIS for geospatial queries and TimescaleDB extension for time-series incident data. The schema supports multi-tenancy at the organization level with row-level security policies.

Key tables include a resources table that tracks every physical asset in the system with its current location, status, and owning organization. The incidents table uses a temporal model so we can reconstruct the state of any crisis at any point in time. The allocations table stores both the optimization inputs and outputs so we can audit decisions and improve our models.

#### Optimization Engine (Python/OR-Tools + PyTorch)

The resource allocation problem is formulated as a multi-objective optimization:

1. Minimize total travel time from resource locations to need points
2. Maximize coverage (percentage of need points served)
3. Balance load across available transport assets
4. Respect capacity constraints on vehicles and warehouses

We solve this using Google OR-Tools for the combinatorial optimization layer, with a PyTorch-based demand forecasting model that predicts how needs will evolve over the next 24-72 hours. The forecaster is trained on historical disaster response data from EM-DAT and ReliefWeb.

The system also implements a reinforcement learning agent that learns to replan allocations as conditions change. Traditional optimization gives you a good static plan, but disasters are dynamic. Roads get blocked, new needs emerge, supplies run out faster than expected. The RL agent learns policies for when and how to deviate from the original plan.

#### Frontend Dashboard (React + TypeScript)

The coordination dashboard provides real-time situational awareness for command center operators. Key features include an interactive map showing resource positions, need points, and active routes. The map supports multiple base layers (satellite, street, terrain) and can overlay data like flood zones, population density, and infrastructure damage assessments.

The dashboard also includes a resource allocation visualization that shows the optimization results and allows operators to manually adjust allocations when they have ground truth the algorithm doesn't. All manual overrides are logged and fed back into the training pipeline to improve future recommendations.

We use WebSockets for real-time updates so the dashboard stays current without polling. When field workers submit incident reports or resource updates, all connected dashboards see the changes within seconds.

#### Privacy-Preserving Data Sharing

One of the hardest problems in humanitarian coordination is data sharing. Organizations are rightfully protective of beneficiary information, operational details, and donor relationships. But this protection often prevents the coordination that would help more people.

NEXUS Relief implements a federated approach where organizations share aggregated, anonymized summaries rather than raw data. For example, instead of sharing "we have 500 tarps at warehouse X", an organization might share "we can cover 500 households in region Y within 24 hours". This preserves operational details while enabling coordination.

For cases where more detailed sharing is necessary, we implement differential privacy mechanisms that add calibrated noise to queries, preventing reconstruction of individual records even when an adversary has significant background knowledge.

### Getting Started

#### Prerequisites

- Docker and Docker Compose
- Python 3.11+
- Node.js 20+
- PostgreSQL 15+ with PostGIS
- Redis for caching and pub/sub

#### Local Development

Clone the repository and copy the example environment file:

```bash
git clone https://github.com/yourusername/nexus-relief.git
cd nexus-relief
cp .env.example .env
```

Start the infrastructure services:

```bash
docker-compose up -d postgres redis kafka
```

Run database migrations:

```bash
cd backend
python -m alembic upgrade head
```

Start the backend server:

```bash
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

In another terminal, start the frontend:

```bash
cd frontend
npm install
npm run dev
```

The dashboard will be available at http://localhost:5173 and the API at http://localhost:8000.

#### Running the Optimization Service

The optimization service runs as a separate process that pulls allocation requests from the queue:

```bash
cd ml
python -m inference.optimizer_worker
```

For development, you can also trigger optimizations manually through the API.

### API Overview

#### Authentication

All API requests require a JWT token in the Authorization header. Tokens are scoped to specific organizations and include role-based permissions.

```bash
curl -H "Authorization: Bearer $TOKEN" https://api.nexusrelief.org/v1/resources
```

#### Core Endpoints

`GET /v1/resources` returns resources visible to your organization based on sharing agreements. Supports filtering by type, location radius, and availability status.

`POST /v1/incidents` creates a new incident report. Requires location coordinates and incident type. Optional fields include severity assessment, population affected estimate, and media attachments.

`POST /v1/allocations/optimize` triggers an optimization run for a specified region and time window. Returns a job ID that can be polled for results.

`GET /v1/allocations/{job_id}` retrieves optimization results including recommended resource movements and expected coverage metrics.

`WS /v1/ws/coordination` opens a WebSocket connection for real-time updates. Clients receive events for resource movements, new incidents, and allocation changes within their visibility scope.

### Deployment

NEXUS Relief is designed for deployment on Kubernetes with horizontal scaling for the API servers and dedicated node pools for the ML workloads. We provide Helm charts for standard deployments.

For disaster response scenarios, the system can also run in a degraded mode on a single server with reduced redundancy. This is important for deployments in areas with limited infrastructure where you might be running on a laptop connected to a satellite link.

### Contributing

We welcome contributions from developers, humanitarian workers, and domain experts. See CONTRIBUTING.md for guidelines on code style, testing requirements, and the PR process.

Priority areas for contribution:

- Additional data source integrations (weather APIs, satellite providers)
- Localization for field interfaces (especially RTL languages)
- Accessibility improvements for the dashboard
- Documentation and training materials

### License

NEXUS Relief is released under the Apache 2.0 license. We chose this license to maximize adoption by humanitarian organizations while protecting against proprietary forks that don't contribute back.

### Acknowledgments

This project builds on research and open data from the Humanitarian OpenStreetMap Team, OCHA Centre for Humanitarian Data, and the academic disaster response community. Special thanks to the field workers and coordinators who provided feedback on early prototypes.
