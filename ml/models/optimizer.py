"""
Resource Allocation Optimizer

This is the brain of NEXUS Relief. Given a set of needs and available resources,
it computes optimal allocation plans that minimize travel time while maximizing
coverage of humanitarian needs.

We use Google OR-Tools for the combinatorial optimization, treating this as a
variant of the Vehicle Routing Problem with Pickup and Delivery (VRPPD).
"""

from dataclasses import dataclass, field
from typing import List, Dict, Optional, Tuple, Set
from enum import Enum
import math
import time

from ortools.constraint_solver import routing_enums_pb2
from ortools.constraint_solver import pywrapcp
from ortools.linear_solver import pywraplp
import numpy as np
import structlog

logger = structlog.get_logger(__name__)


@dataclass
class Location:
    """A geographic point with coordinates."""
    id: str
    name: str
    latitude: float
    longitude: float
    
    def distance_to(self, other: "Location") -> float:
        """Calculate great circle distance in kilometers using Haversine formula."""
        r = 6371  # earth radius in km
        
        lat1, lon1 = math.radians(self.latitude), math.radians(self.longitude)
        lat2, lon2 = math.radians(other.latitude), math.radians(other.longitude)
        
        dlat = lat2 - lat1
        dlon = lon2 - lon1
        
        a = math.sin(dlat/2)**2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon/2)**2
        c = 2 * math.asin(math.sqrt(a))
        
        return r * c


@dataclass
class ResourceNode:
    """A resource available for allocation."""
    id: str
    resource_type: str
    location: Location
    quantity: float
    unit: str
    
    # for vehicles
    capacity_weight_kg: Optional[float] = None
    capacity_volume_m3: Optional[float] = None
    
    # constraints
    available_from: Optional[float] = None  # time window start (hours from now)
    available_until: Optional[float] = None  # time window end
    
    # cost
    unit_cost: float = 0.0


@dataclass
class NeedNode:
    """A humanitarian need to be fulfilled."""
    id: str
    need_type: str
    location: Location
    quantity_needed: float
    unit: str
    priority: int  # 1-10, lower is higher priority
    
    # time constraints
    needed_by: Optional[float] = None  # hours from now
    
    # population impact
    population_affected: int = 0


@dataclass
class Vehicle:
    """A vehicle available for transport."""
    id: str
    location: Location
    capacity_weight_kg: float
    capacity_volume_m3: float
    speed_kmh: float = 50.0  # average speed
    
    # cost per km
    cost_per_km: float = 0.5
    
    # time constraints
    max_route_hours: float = 12.0
    available_from: float = 0.0
    available_until: float = 24.0


@dataclass
class AllocationResult:
    """The output of the optimizer."""
    success: bool
    routes: List["RouteResult"]
    unassigned_needs: List[str]
    
    # metrics
    total_travel_time_hours: float
    total_distance_km: float
    total_cost: float
    coverage_percentage: float
    
    # solver stats
    solver_time_seconds: float
    objective_value: float
    gap_to_optimal: Optional[float] = None


@dataclass
class RouteResult:
    """A single vehicle route."""
    vehicle_id: str
    stops: List["RouteStop"]
    total_distance_km: float
    total_duration_hours: float
    total_load_kg: float
    utilization_percent: float


@dataclass
class RouteStop:
    """A stop along a route."""
    location: Location
    arrival_time_hours: float
    departure_time_hours: float
    
    # what gets picked up here (from resource nodes)
    pickups: List[Tuple[str, float]]  # (resource_id, quantity)
    
    # what gets delivered here (to need nodes)
    deliveries: List[Tuple[str, float]]  # (need_id, quantity)


class OptimizationObjective(str, Enum):
    """What we're trying to optimize for."""
    MINIMIZE_TIME = "minimize_time"
    MAXIMIZE_COVERAGE = "maximize_coverage"
    MINIMIZE_COST = "minimize_cost"
    BALANCED = "balanced"


class AllocationOptimizer:
    """
    Main optimizer class that sets up and solves the resource allocation problem.
    
    The problem is formulated as a multi-vehicle routing problem where:
    - Vehicles start at their current locations
    - They must pick up supplies from resource locations
    - They must deliver to need locations
    - We minimize total travel time while maximizing coverage
    """
    
    def __init__(
        self,
        resources: List[ResourceNode],
        needs: List[NeedNode],
        vehicles: List[Vehicle],
        objective: OptimizationObjective = OptimizationObjective.BALANCED,
        weights: Optional[Dict[str, float]] = None,
    ):
        self.resources = resources
        self.needs = needs
        self.vehicles = vehicles
        self.objective = objective
        
        # default weights for multi-objective optimization
        self.weights = weights or {
            "time": 0.4,
            "coverage": 0.4,
            "cost": 0.2,
        }
        
        # build lookup maps
        self.resource_map = {r.id: r for r in resources}
        self.need_map = {n.id: n for n in needs}
        self.vehicle_map = {v.id: v for v in vehicles}
        
        # build location list for the routing model
        # order: vehicle depots, then resource locations, then need locations
        self._build_location_index()
        
        # precompute distance and time matrices
        self._build_matrices()
        
        logger.info(
            "optimizer_initialized",
            num_resources=len(resources),
            num_needs=len(needs),
            num_vehicles=len(vehicles),
            objective=objective.value,
        )
    
    def _build_location_index(self):
        """
        Build the mapping between our domain objects and OR-Tools node indices.
        
        OR-Tools works with integer indices, so we need to map our string IDs
        to integers and back.
        """
        self.locations: List[Location] = []
        self.node_to_location: Dict[int, Location] = {}
        self.location_to_node: Dict[str, int] = {}
        
        # track which nodes are resources vs needs
        self.resource_nodes: Set[int] = set()
        self.need_nodes: Set[int] = set()
        self.depot_nodes: List[int] = []
        
        node_idx = 0
        
        # add vehicle starting locations (depots)
        for vehicle in self.vehicles:
            self.locations.append(vehicle.location)
            self.node_to_location[node_idx] = vehicle.location
            self.depot_nodes.append(node_idx)
            node_idx += 1
        
        # add resource pickup locations
        for resource in self.resources:
            self.locations.append(resource.location)
            self.node_to_location[node_idx] = resource.location
            self.location_to_node[resource.id] = node_idx
            self.resource_nodes.add(node_idx)
            node_idx += 1
        
        # add need delivery locations
        for need in self.needs:
            self.locations.append(need.location)
            self.node_to_location[node_idx] = need.location
            self.location_to_node[need.id] = node_idx
            self.need_nodes.add(node_idx)
            node_idx += 1
        
        self.num_nodes = node_idx
        
        logger.debug(
            "location_index_built",
            num_nodes=self.num_nodes,
            num_depots=len(self.depot_nodes),
            num_resource_nodes=len(self.resource_nodes),
            num_need_nodes=len(self.need_nodes),
        )
    
    def _build_matrices(self):
        """
        Build the distance and time matrices used by the routing solver.
        
        We precompute all pairwise distances to avoid recalculating during
        the optimization process.
        """
        n = self.num_nodes
        
        # distance matrix in km
        self.distance_matrix = np.zeros((n, n))
        
        for i in range(n):
            for j in range(n):
                if i != j:
                    loc_i = self.node_to_location[i]
                    loc_j = self.node_to_location[j]
                    self.distance_matrix[i][j] = loc_i.distance_to(loc_j)
        
        # time matrix in minutes (assuming average vehicle speed)
        avg_speed_kmh = 50.0
        self.time_matrix = (self.distance_matrix / avg_speed_kmh) * 60
        
        # add some buffer for loading/unloading at each stop
        service_time_minutes = 15
        for i in range(n):
            if i not in self.depot_nodes:
                self.time_matrix[i, :] += service_time_minutes
        
        logger.debug("matrices_built", shape=self.distance_matrix.shape)
    
    def _create_data_model(self) -> dict:
        """
        Create the data model expected by OR-Tools routing solver.
        """
        data = {
            "distance_matrix": self.distance_matrix.astype(int).tolist(),
            "time_matrix": self.time_matrix.astype(int).tolist(),
            "num_vehicles": len(self.vehicles),
            "depot": 0,  # we'll handle multiple depots specially
            "starts": self.depot_nodes,
            "ends": self.depot_nodes,  # vehicles return to their depot
        }
        
        # vehicle capacities
        data["vehicle_capacities"] = [
            int(v.capacity_weight_kg) for v in self.vehicles
        ]
        
        # demands at each node (negative for pickups, positive for deliveries)
        # resources have negative demand (we pick up), needs have positive (we deliver)
        demands = [0] * self.num_nodes
        
        for resource in self.resources:
            node = self.location_to_node[resource.id]
            demands[node] = -int(resource.quantity)  # negative = pickup
        
        for need in self.needs:
            node = self.location_to_node[need.id]
            demands[node] = int(need.quantity_needed)  # positive = delivery
        
        data["demands"] = demands
        
        return data
    
    def solve(self, time_limit_seconds: int = 300) -> AllocationResult:
        """
        Run the optimizer and return the allocation result.
        
        This is the main entry point. It sets up the OR-Tools model, configures
        the constraints and objective, runs the solver, and parses the results.
        """
        start_time = time.time()
        
        logger.info("starting_optimization", time_limit=time_limit_seconds)
        
        # handle empty inputs
        if not self.needs:
            return AllocationResult(
                success=True,
                routes=[],
                unassigned_needs=[],
                total_travel_time_hours=0,
                total_distance_km=0,
                total_cost=0,
                coverage_percentage=100.0,
                solver_time_seconds=time.time() - start_time,
                objective_value=0,
            )
        
        if not self.vehicles:
            return AllocationResult(
                success=False,
                routes=[],
                unassigned_needs=[n.id for n in self.needs],
                total_travel_time_hours=0,
                total_distance_km=0,
                total_cost=0,
                coverage_percentage=0.0,
                solver_time_seconds=time.time() - start_time,
                objective_value=float("inf"),
            )
        
        # first solve the assignment problem to match resources to needs
        assignments = self._solve_assignment()
        
        # then solve the routing problem for the vehicles
        routes = self._solve_routing(assignments, time_limit_seconds)
        
        solver_time = time.time() - start_time
        
        # calculate metrics
        total_distance = sum(r.total_distance_km for r in routes)
        total_time = sum(r.total_duration_hours for r in routes)
        total_cost = total_distance * 0.5  # simplified cost model
        
        # figure out which needs weren't served
        served_needs = set()
        for route in routes:
            for stop in route.stops:
                for need_id, _ in stop.deliveries:
                    served_needs.add(need_id)
        
        unassigned = [n.id for n in self.needs if n.id not in served_needs]
        
        total_need_quantity = sum(n.quantity_needed for n in self.needs)
        served_quantity = sum(
            n.quantity_needed for n in self.needs if n.id in served_needs
        )
        coverage = (served_quantity / total_need_quantity * 100) if total_need_quantity > 0 else 100
        
        result = AllocationResult(
            success=len(routes) > 0,
            routes=routes,
            unassigned_needs=unassigned,
            total_travel_time_hours=total_time,
            total_distance_km=total_distance,
            total_cost=total_cost,
            coverage_percentage=coverage,
            solver_time_seconds=solver_time,
            objective_value=total_time,  # primary objective
        )
        
        logger.info(
            "optimization_complete",
            success=result.success,
            num_routes=len(routes),
            coverage_pct=round(coverage, 1),
            total_distance_km=round(total_distance, 1),
            solver_time=round(solver_time, 2),
        )
        
        return result
    
    def _solve_assignment(self) -> Dict[str, List[str]]:
        """
        Solve the resource-to-need assignment problem.
        
        This determines which resources should fulfill which needs before we
        worry about routing. We use linear programming to minimize total cost
        while respecting supply and demand constraints.
        """
        solver = pywraplp.Solver.CreateSolver("GLOP")
        if not solver:
            logger.error("failed_to_create_assignment_solver")
            return {}
        
        # decision variables: x[r][n] = quantity of resource r assigned to need n
        x = {}
        for r in self.resources:
            for n in self.needs:
                # only allow assignment if types are compatible
                if self._are_compatible(r, n):
                    x[(r.id, n.id)] = solver.NumVar(
                        0, min(r.quantity, n.quantity_needed), f"x_{r.id}_{n.id}"
                    )
        
        # supply constraints: can't assign more than available
        for r in self.resources:
            supply_vars = [x[(r.id, n.id)] for n in self.needs if (r.id, n.id) in x]
            if supply_vars:
                solver.Add(sum(supply_vars) <= r.quantity)
        
        # demand constraints: try to meet needs (as soft constraint via objective)
        for n in self.needs:
            demand_vars = [x[(r.id, n.id)] for r in self.resources if (r.id, n.id) in x]
            if demand_vars:
                # we'll maximize fulfillment rather than requiring exact match
                pass
        
        # objective: maximize fulfillment weighted by priority
        objective_terms = []
        for n in self.needs:
            priority_weight = 11 - n.priority  # higher weight for lower priority number
            for r in self.resources:
                if (r.id, n.id) in x:
                    # also consider distance - prefer closer resources
                    distance = r.location.distance_to(n.location)
                    distance_penalty = distance / 100  # normalize
                    
                    coefficient = priority_weight - distance_penalty
                    objective_terms.append(coefficient * x[(r.id, n.id)])
        
        if objective_terms:
            solver.Maximize(sum(objective_terms))
        
        status = solver.Solve()
        
        if status not in (pywraplp.Solver.OPTIMAL, pywraplp.Solver.FEASIBLE):
            logger.warning("assignment_solver_failed", status=status)
            return {}
        
        # extract assignments
        assignments: Dict[str, List[str]] = {r.id: [] for r in self.resources}
        
        for (r_id, n_id), var in x.items():
            if var.solution_value() > 0.01:  # threshold for floating point
                assignments[r_id].append(n_id)
                logger.debug(
                    "assignment",
                    resource=r_id,
                    need=n_id,
                    quantity=round(var.solution_value(), 2),
                )
        
        return assignments
    
    def _are_compatible(self, resource: ResourceNode, need: NeedNode) -> bool:
        """
        Check if a resource can fulfill a need based on type matching.
        
        This is a simplified compatibility check - in production we'd have
        more sophisticated matching rules.
        """
        # simple type matching - could be made more sophisticated
        type_mapping = {
            "food": {"food"},
            "water": {"water"},
            "medical": {"medical"},
            "shelter": {"shelter", "tarps", "tents"},
            "hygiene": {"hygiene"},
        }
        
        resource_types = type_mapping.get(resource.resource_type, {resource.resource_type})
        need_types = type_mapping.get(need.need_type, {need.need_type})
        
        return bool(resource_types & need_types) or resource.unit == need.unit
    
    def _solve_routing(
        self,
        assignments: Dict[str, List[str]],
        time_limit_seconds: int,
    ) -> List[RouteResult]:
        """
        Solve the vehicle routing problem given resource-to-need assignments.
        
        Uses OR-Tools' routing solver to find efficient routes for vehicles
        to pick up resources and deliver them to needs.
        """
        if not assignments or all(len(v) == 0 for v in assignments.values()):
            return []
        
        data = self._create_data_model()
        
        # create the routing index manager
        manager = pywrapcp.RoutingIndexManager(
            self.num_nodes,
            len(self.vehicles),
            data["starts"],
            data["ends"],
        )
        
        # create the routing model
        routing = pywrapcp.RoutingModel(manager)
        
        # define the distance callback
        def distance_callback(from_index, to_index):
            from_node = manager.IndexToNode(from_index)
            to_node = manager.IndexToNode(to_index)
            return int(self.distance_matrix[from_node][to_node] * 100)  # scale for precision
        
        transit_callback_index = routing.RegisterTransitCallback(distance_callback)
        
        # set the cost of travel
        routing.SetArcCostEvaluatorOfAllVehicles(transit_callback_index)
        
        # add capacity constraint
        def demand_callback(from_index):
            from_node = manager.IndexToNode(from_index)
            return data["demands"][from_node]
        
        demand_callback_index = routing.RegisterUnaryTransitCallback(demand_callback)
        
        routing.AddDimensionWithVehicleCapacity(
            demand_callback_index,
            0,  # null capacity slack
            data["vehicle_capacities"],
            True,  # start cumul at zero
            "Capacity",
        )
        
        # add time constraint
        def time_callback(from_index, to_index):
            from_node = manager.IndexToNode(from_index)
            to_node = manager.IndexToNode(to_index)
            return int(self.time_matrix[from_node][to_node])
        
        time_callback_index = routing.RegisterTransitCallback(time_callback)
        
        max_time = 24 * 60  # 24 hours in minutes
        routing.AddDimension(
            time_callback_index,
            30,  # allow waiting time
            max_time,
            False,  # don't force start cumul to zero
            "Time",
        )
        
        # allow dropping nodes that can't be served
        # this is important - we don't want infeasibility to crash everything
        penalty = 10000
        for node in range(self.num_nodes):
            if node not in self.depot_nodes:
                routing.AddDisjunction([manager.NodeToIndex(node)], penalty)
        
        # set search parameters
        search_parameters = pywrapcp.DefaultRoutingSearchParameters()
        search_parameters.first_solution_strategy = (
            routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
        )
        search_parameters.local_search_metaheuristic = (
            routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
        )
        search_parameters.time_limit.FromSeconds(time_limit_seconds)
        
        # solve
        solution = routing.SolveWithParameters(search_parameters)
        
        if not solution:
            logger.warning("routing_solver_found_no_solution")
            return []
        
        # extract routes from solution
        routes = []
        
        for vehicle_idx in range(len(self.vehicles)):
            vehicle = self.vehicles[vehicle_idx]
            route_stops = []
            total_distance = 0
            total_time = 0
            total_load = 0
            
            index = routing.Start(vehicle_idx)
            
            while not routing.IsEnd(index):
                node = manager.IndexToNode(index)
                
                # figure out what happens at this node
                pickups = []
                deliveries = []
                
                if node in self.resource_nodes:
                    # this is a pickup
                    for resource in self.resources:
                        if self.location_to_node.get(resource.id) == node:
                            if assignments.get(resource.id):
                                pickups.append((resource.id, resource.quantity))
                                total_load += resource.quantity
                
                if node in self.need_nodes:
                    # this is a delivery
                    for need in self.needs:
                        if self.location_to_node.get(need.id) == node:
                            deliveries.append((need.id, need.quantity_needed))
                
                if pickups or deliveries:
                    time_dim = routing.GetDimensionOrDie("Time")
                    arrival = solution.Value(time_dim.CumulVar(index)) / 60  # convert to hours
                    
                    stop = RouteStop(
                        location=self.node_to_location[node],
                        arrival_time_hours=arrival,
                        departure_time_hours=arrival + 0.25,  # 15 min service time
                        pickups=pickups,
                        deliveries=deliveries,
                    )
                    route_stops.append(stop)
                
                previous_index = index
                index = solution.Value(routing.NextVar(index))
                
                # accumulate distance
                total_distance += routing.GetArcCostForVehicle(
                    previous_index, index, vehicle_idx
                ) / 100  # unscale
            
            # only include routes that actually do something
            if route_stops:
                total_time = total_distance / vehicle.speed_kmh
                utilization = (total_load / vehicle.capacity_weight_kg * 100) if vehicle.capacity_weight_kg > 0 else 0
                
                route = RouteResult(
                    vehicle_id=vehicle.id,
                    stops=route_stops,
                    total_distance_km=total_distance,
                    total_duration_hours=total_time,
                    total_load_kg=total_load,
                    utilization_percent=min(100, utilization),
                )
                routes.append(route)
        
        return routes


def run_optimization(
    resources_data: List[dict],
    needs_data: List[dict],
    vehicles_data: List[dict],
    objective: str = "balanced",
    time_limit: int = 300,
) -> dict:
    """
    Convenience function to run optimization from raw data dicts.
    
    This is what gets called from the API endpoint.
    """
    # convert raw data to domain objects
    resources = [
        ResourceNode(
            id=r["id"],
            resource_type=r["type"],
            location=Location(
                id=r["id"],
                name=r.get("location_name", ""),
                latitude=r["latitude"],
                longitude=r["longitude"],
            ),
            quantity=r["quantity"],
            unit=r.get("unit", "units"),
        )
        for r in resources_data
    ]
    
    needs = [
        NeedNode(
            id=n["id"],
            need_type=n["type"],
            location=Location(
                id=n["id"],
                name=n.get("location_name", ""),
                latitude=n["latitude"],
                longitude=n["longitude"],
            ),
            quantity_needed=n["quantity_needed"],
            unit=n.get("unit", "units"),
            priority=n.get("priority", 5),
            population_affected=n.get("population_affected", 0),
        )
        for n in needs_data
    ]
    
    vehicles = [
        Vehicle(
            id=v["id"],
            location=Location(
                id=v["id"],
                name=v.get("location_name", ""),
                latitude=v["latitude"],
                longitude=v["longitude"],
            ),
            capacity_weight_kg=v.get("capacity_kg", 5000),
            capacity_volume_m3=v.get("capacity_m3", 20),
            speed_kmh=v.get("speed_kmh", 50),
        )
        for v in vehicles_data
    ]
    
    optimizer = AllocationOptimizer(
        resources=resources,
        needs=needs,
        vehicles=vehicles,
        objective=OptimizationObjective(objective),
    )
    
    result = optimizer.solve(time_limit_seconds=time_limit)
    
    # convert to serializable dict
    return {
        "success": result.success,
        "routes": [
            {
                "vehicle_id": r.vehicle_id,
                "stops": [
                    {
                        "location_name": s.location.name,
                        "latitude": s.location.latitude,
                        "longitude": s.location.longitude,
                        "arrival_time_hours": s.arrival_time_hours,
                        "pickups": s.pickups,
                        "deliveries": s.deliveries,
                    }
                    for s in r.stops
                ],
                "total_distance_km": r.total_distance_km,
                "total_duration_hours": r.total_duration_hours,
                "utilization_percent": r.utilization_percent,
            }
            for r in result.routes
        ],
        "unassigned_needs": result.unassigned_needs,
        "metrics": {
            "total_travel_time_hours": result.total_travel_time_hours,
            "total_distance_km": result.total_distance_km,
            "total_cost": result.total_cost,
            "coverage_percentage": result.coverage_percentage,
        },
        "solver_stats": {
            "time_seconds": result.solver_time_seconds,
            "objective_value": result.objective_value,
        },
    }
