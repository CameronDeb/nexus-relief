/**
 * NEXUS Relief Coordination Dashboard
 * 
 * This is the main command center interface for humanitarian coordinators.
 * It provides real-time situational awareness with an interactive map,
 * resource tracking, and allocation management.
 */

import React, { useState, useEffect, useCallback, useMemo } from 'react';
import { 
  Map, Layers, AlertTriangle, Package, Truck, Users, 
  Activity, Filter, Search, Bell, Settings, ChevronDown,
  CheckCircle, Clock, XCircle, Navigation, Maximize2
} from 'lucide-react';

// types for our domain objects
interface Coordinates {
  lat: number;
  lng: number;
}

interface Incident {
  id: string;
  code: string;
  title: string;
  type: string;
  severity: 'minor' | 'moderate' | 'major' | 'severe' | 'catastrophic';
  status: string;
  location: Coordinates;
  locationName: string;
  populationAffected: number;
  reportedAt: string;
  priorityScore: number;
}

interface Resource {
  id: string;
  name: string;
  type: string;
  status: 'available' | 'reserved' | 'in_transit' | 'deployed';
  quantity: number;
  unit: string;
  location: Coordinates;
  locationName: string;
  organizationId: string;
}

interface Allocation {
  id: string;
  code: string;
  status: 'pending' | 'computing' | 'proposed' | 'approved' | 'executing' | 'completed';
  incidentId: string;
  coveragePercentage: number;
  resourcesAllocated: number;
  requestedAt: string;
}

interface DashboardStats {
  activeIncidents: number;
  resourcesDeployed: number;
  needsFulfilled: number;
  pendingAllocations: number;
}

// severity color mapping
const severityColors: Record<string, string> = {
  minor: 'bg-blue-500',
  moderate: 'bg-yellow-500',
  major: 'bg-orange-500',
  severe: 'bg-red-500',
  catastrophic: 'bg-purple-600',
};

const statusColors: Record<string, string> = {
  available: 'text-green-400',
  reserved: 'text-yellow-400',
  in_transit: 'text-blue-400',
  deployed: 'text-purple-400',
};

// simulated real-time data for demo
const generateMockData = (): { incidents: Incident[], resources: Resource[], allocations: Allocation[] } => {
  const incidents: Incident[] = [
    {
      id: '1',
      code: 'INC-2024-0042',
      title: 'Flooding in Coastal Region',
      type: 'flood',
      severity: 'severe',
      status: 'responding',
      location: { lat: 14.5995, lng: 120.9842 },
      locationName: 'Manila, Philippines',
      populationAffected: 45000,
      reportedAt: new Date(Date.now() - 3600000 * 6).toISOString(),
      priorityScore: 8.5,
    },
    {
      id: '2',
      code: 'INC-2024-0043',
      title: 'Earthquake Aftermath',
      type: 'earthquake',
      severity: 'major',
      status: 'assessing',
      location: { lat: 35.6762, lng: 139.6503 },
      locationName: 'Tokyo, Japan',
      populationAffected: 12000,
      reportedAt: new Date(Date.now() - 3600000 * 2).toISOString(),
      priorityScore: 7.2,
    },
    {
      id: '3',
      code: 'INC-2024-0044',
      title: 'Refugee Camp Supply Shortage',
      type: 'displacement',
      severity: 'moderate',
      status: 'responding',
      location: { lat: 33.5138, lng: 36.2765 },
      locationName: 'Damascus, Syria',
      populationAffected: 8500,
      reportedAt: new Date(Date.now() - 3600000 * 12).toISOString(),
      priorityScore: 6.8,
    },
  ];

  const resources: Resource[] = [
    { id: 'r1', name: 'Medical Supply Kit', type: 'medical', status: 'available', quantity: 500, unit: 'kits', location: { lat: 14.4, lng: 120.8 }, locationName: 'Warehouse Manila', organizationId: 'org1' },
    { id: 'r2', name: 'Emergency Shelter', type: 'shelter', status: 'in_transit', quantity: 200, unit: 'tents', location: { lat: 14.55, lng: 120.95 }, locationName: 'En Route', organizationId: 'org1' },
    { id: 'r3', name: 'Water Purification', type: 'water', status: 'deployed', quantity: 50, unit: 'units', location: { lat: 14.59, lng: 120.98 }, locationName: 'Manila Site A', organizationId: 'org1' },
    { id: 'r4', name: 'Food Rations', type: 'food', status: 'available', quantity: 10000, unit: 'meals', location: { lat: 35.5, lng: 139.5 }, locationName: 'Tokyo Hub', organizationId: 'org2' },
    { id: 'r5', name: 'Transport Truck', type: 'truck', status: 'available', quantity: 5, unit: 'vehicles', location: { lat: 35.6, lng: 139.6 }, locationName: 'Tokyo Depot', organizationId: 'org2' },
  ];

  const allocations: Allocation[] = [
    { id: 'a1', code: 'ALLOC-2024-0089', status: 'executing', incidentId: '1', coveragePercentage: 72, resourcesAllocated: 15, requestedAt: new Date(Date.now() - 3600000 * 4).toISOString() },
    { id: 'a2', code: 'ALLOC-2024-0090', status: 'proposed', incidentId: '2', coveragePercentage: 85, resourcesAllocated: 8, requestedAt: new Date(Date.now() - 3600000 * 1).toISOString() },
  ];

  return { incidents, resources, allocations };
};

// stat card component
const StatCard: React.FC<{ 
  title: string; 
  value: number | string; 
  icon: React.ReactNode; 
  trend?: { value: number; positive: boolean };
  color: string;
}> = ({ title, value, icon, trend, color }) => (
  <div className="bg-slate-800/50 backdrop-blur border border-slate-700/50 rounded-xl p-4 hover:border-slate-600/50 transition-colors">
    <div className="flex items-start justify-between">
      <div>
        <p className="text-slate-400 text-sm font-medium">{title}</p>
        <p className="text-2xl font-bold text-white mt-1">{value}</p>
        {trend && (
          <p className={`text-xs mt-1 ${trend.positive ? 'text-green-400' : 'text-red-400'}`}>
            {trend.positive ? '↑' : '↓'} {Math.abs(trend.value)}% from yesterday
          </p>
        )}
      </div>
      <div className={`p-2 rounded-lg ${color}`}>
        {icon}
      </div>
    </div>
  </div>
);

// incident card component
const IncidentCard: React.FC<{ incident: Incident; onClick: () => void }> = ({ incident, onClick }) => {
  const hoursAgo = Math.round((Date.now() - new Date(incident.reportedAt).getTime()) / 3600000);
  
  return (
    <div 
      onClick={onClick}
      className="bg-slate-800/30 border border-slate-700/50 rounded-lg p-4 hover:bg-slate-800/50 hover:border-slate-600/50 transition-all cursor-pointer group"
    >
      <div className="flex items-start justify-between mb-3">
        <div className="flex items-center gap-2">
          <span className={`w-2 h-2 rounded-full ${severityColors[incident.severity]} animate-pulse`} />
          <span className="text-xs text-slate-500 font-mono">{incident.code}</span>
        </div>
        <span className="text-xs text-slate-500">{hoursAgo}h ago</span>
      </div>
      
      <h4 className="text-white font-medium mb-2 group-hover:text-cyan-400 transition-colors">
        {incident.title}
      </h4>
      
      <div className="flex items-center gap-2 text-sm text-slate-400 mb-3">
        <Navigation className="w-3 h-3" />
        <span>{incident.locationName}</span>
      </div>
      
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-1 text-sm">
          <Users className="w-4 h-4 text-slate-500" />
          <span className="text-slate-300">{incident.populationAffected.toLocaleString()}</span>
          <span className="text-slate-500">affected</span>
        </div>
        <span className={`text-xs px-2 py-1 rounded-full ${severityColors[incident.severity]} bg-opacity-20 text-white`}>
          {incident.severity}
        </span>
      </div>
    </div>
  );
};

// resource row component
const ResourceRow: React.FC<{ resource: Resource }> = ({ resource }) => (
  <div className="flex items-center justify-between py-3 px-4 hover:bg-slate-800/30 rounded-lg transition-colors">
    <div className="flex items-center gap-3">
      <div className={`w-2 h-2 rounded-full ${statusColors[resource.status].replace('text-', 'bg-')}`} />
      <div>
        <p className="text-white text-sm font-medium">{resource.name}</p>
        <p className="text-slate-500 text-xs">{resource.locationName}</p>
      </div>
    </div>
    <div className="text-right">
      <p className="text-slate-300 text-sm">{resource.quantity.toLocaleString()} {resource.unit}</p>
      <p className={`text-xs ${statusColors[resource.status]}`}>{resource.status.replace('_', ' ')}</p>
    </div>
  </div>
);

// allocation timeline component
const AllocationTimeline: React.FC<{ allocations: Allocation[] }> = ({ allocations }) => {
  const getStatusIcon = (status: string) => {
    switch (status) {
      case 'completed': return <CheckCircle className="w-4 h-4 text-green-400" />;
      case 'executing': return <Activity className="w-4 h-4 text-blue-400 animate-pulse" />;
      case 'proposed': return <Clock className="w-4 h-4 text-yellow-400" />;
      default: return <Clock className="w-4 h-4 text-slate-400" />;
    }
  };

  return (
    <div className="space-y-3">
      {allocations.map((allocation) => (
        <div key={allocation.id} className="flex items-start gap-3 p-3 bg-slate-800/30 rounded-lg border border-slate-700/50">
          <div className="mt-0.5">{getStatusIcon(allocation.status)}</div>
          <div className="flex-1 min-w-0">
            <div className="flex items-center justify-between">
              <span className="text-xs font-mono text-slate-500">{allocation.code}</span>
              <span className="text-xs text-slate-500 capitalize">{allocation.status}</span>
            </div>
            <div className="mt-2">
              <div className="flex items-center justify-between text-xs mb-1">
                <span className="text-slate-400">Coverage</span>
                <span className="text-white">{allocation.coveragePercentage}%</span>
              </div>
              <div className="h-1.5 bg-slate-700 rounded-full overflow-hidden">
                <div 
                  className="h-full bg-gradient-to-r from-cyan-500 to-blue-500 rounded-full transition-all duration-500"
                  style={{ width: `${allocation.coveragePercentage}%` }}
                />
              </div>
            </div>
            <p className="text-xs text-slate-500 mt-2">
              {allocation.resourcesAllocated} resources assigned
            </p>
          </div>
        </div>
      ))}
    </div>
  );
};

// interactive map placeholder
const MapView: React.FC<{ incidents: Incident[]; resources: Resource[] }> = ({ incidents, resources }) => {
  // in a real app this would use mapbox-gl or leaflet
  // for now we'll show a stylized placeholder
  return (
    <div className="relative w-full h-full bg-slate-900 rounded-xl overflow-hidden border border-slate-700/50">
      {/* grid background for map feel */}
      <div 
        className="absolute inset-0 opacity-20"
        style={{
          backgroundImage: `
            linear-gradient(to right, #334155 1px, transparent 1px),
            linear-gradient(to bottom, #334155 1px, transparent 1px)
          `,
          backgroundSize: '40px 40px',
        }}
      />
      
      {/* gradient overlay */}
      <div className="absolute inset-0 bg-gradient-to-br from-cyan-900/20 via-transparent to-purple-900/20" />
      
      {/* map markers visualization */}
      <div className="absolute inset-0 flex items-center justify-center">
        <div className="relative w-96 h-64">
          {/* incident markers */}
          {incidents.map((incident, i) => (
            <div 
              key={incident.id}
              className="absolute transform -translate-x-1/2 -translate-y-1/2 group cursor-pointer"
              style={{ 
                left: `${30 + i * 25}%`, 
                top: `${40 + (i % 2) * 30}%`,
              }}
            >
              <div className={`w-4 h-4 rounded-full ${severityColors[incident.severity]} animate-ping absolute`} />
              <div className={`w-4 h-4 rounded-full ${severityColors[incident.severity]} relative z-10`} />
              <div className="absolute left-6 top-0 bg-slate-800 rounded px-2 py-1 text-xs text-white whitespace-nowrap opacity-0 group-hover:opacity-100 transition-opacity z-20">
                {incident.title}
              </div>
            </div>
          ))}
          
          {/* resource markers */}
          {resources.slice(0, 3).map((resource, i) => (
            <div 
              key={resource.id}
              className="absolute transform -translate-x-1/2 -translate-y-1/2"
              style={{ 
                left: `${20 + i * 30}%`, 
                top: `${60 + (i % 2) * 20}%`,
              }}
            >
              <Package className="w-4 h-4 text-cyan-400" />
            </div>
          ))}
        </div>
      </div>
      
      {/* map controls */}
      <div className="absolute top-4 right-4 flex flex-col gap-2">
        <button className="p-2 bg-slate-800/80 backdrop-blur rounded-lg border border-slate-700/50 hover:bg-slate-700/80 transition-colors">
          <Layers className="w-4 h-4 text-slate-300" />
        </button>
        <button className="p-2 bg-slate-800/80 backdrop-blur rounded-lg border border-slate-700/50 hover:bg-slate-700/80 transition-colors">
          <Maximize2 className="w-4 h-4 text-slate-300" />
        </button>
      </div>
      
      {/* legend */}
      <div className="absolute bottom-4 left-4 bg-slate-800/80 backdrop-blur rounded-lg border border-slate-700/50 p-3">
        <p className="text-xs text-slate-400 mb-2 font-medium">Legend</p>
        <div className="space-y-1.5">
          <div className="flex items-center gap-2 text-xs">
            <span className="w-2 h-2 rounded-full bg-red-500" />
            <span className="text-slate-300">Critical Incident</span>
          </div>
          <div className="flex items-center gap-2 text-xs">
            <span className="w-2 h-2 rounded-full bg-orange-500" />
            <span className="text-slate-300">Major Incident</span>
          </div>
          <div className="flex items-center gap-2 text-xs">
            <Package className="w-3 h-3 text-cyan-400" />
            <span className="text-slate-300">Resource</span>
          </div>
        </div>
      </div>
    </div>
  );
};

// main dashboard component
const CoordinationDashboard: React.FC = () => {
  const [data, setData] = useState(() => generateMockData());
  const [selectedIncident, setSelectedIncident] = useState<Incident | null>(null);
  const [searchQuery, setSearchQuery] = useState('');
  const [filterStatus, setFilterStatus] = useState<string>('all');

  // simulate real-time updates
  useEffect(() => {
    const interval = setInterval(() => {
      // in production this would be a websocket connection
      setData(prev => ({
        ...prev,
        // slightly modify data to show live updates
        incidents: prev.incidents.map(inc => ({
          ...inc,
          priorityScore: inc.priorityScore + (Math.random() - 0.5) * 0.1,
        })),
      }));
    }, 5000);

    return () => clearInterval(interval);
  }, []);

  // calculate stats
  const stats: DashboardStats = useMemo(() => ({
    activeIncidents: data.incidents.filter(i => i.status !== 'closed').length,
    resourcesDeployed: data.resources.filter(r => r.status === 'deployed' || r.status === 'in_transit').length,
    needsFulfilled: 847, // would be calculated from actual data
    pendingAllocations: data.allocations.filter(a => a.status === 'proposed').length,
  }), [data]);

  // filter incidents
  const filteredIncidents = useMemo(() => {
    return data.incidents.filter(incident => {
      const matchesSearch = incident.title.toLowerCase().includes(searchQuery.toLowerCase()) ||
                           incident.locationName.toLowerCase().includes(searchQuery.toLowerCase());
      const matchesFilter = filterStatus === 'all' || incident.status === filterStatus;
      return matchesSearch && matchesFilter;
    });
  }, [data.incidents, searchQuery, filterStatus]);

  return (
    <div className="min-h-screen bg-slate-950 text-white">
      {/* header */}
      <header className="border-b border-slate-800 bg-slate-900/50 backdrop-blur sticky top-0 z-50">
        <div className="max-w-screen-2xl mx-auto px-6 py-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-4">
              <div className="flex items-center gap-2">
                <div className="w-8 h-8 rounded-lg bg-gradient-to-br from-cyan-500 to-blue-600 flex items-center justify-center">
                  <Activity className="w-5 h-5 text-white" />
                </div>
                <span className="text-xl font-bold tracking-tight">NEXUS</span>
                <span className="text-slate-500 text-xl font-light">Relief</span>
              </div>
              <div className="h-6 w-px bg-slate-700 mx-2" />
              <span className="text-sm text-slate-400">Coordination Center</span>
            </div>
            
            <div className="flex items-center gap-4">
              <div className="relative">
                <Search className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-slate-500" />
                <input
                  type="text"
                  placeholder="Search incidents, resources..."
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  className="w-64 pl-10 pr-4 py-2 bg-slate-800/50 border border-slate-700/50 rounded-lg text-sm text-white placeholder:text-slate-500 focus:outline-none focus:border-cyan-500/50 transition-colors"
                />
              </div>
              
              <button className="relative p-2 text-slate-400 hover:text-white transition-colors">
                <Bell className="w-5 h-5" />
                <span className="absolute top-1 right-1 w-2 h-2 bg-red-500 rounded-full" />
              </button>
              
              <button className="p-2 text-slate-400 hover:text-white transition-colors">
                <Settings className="w-5 h-5" />
              </button>
              
              <div className="w-8 h-8 rounded-full bg-gradient-to-br from-purple-500 to-pink-500 flex items-center justify-center text-sm font-medium">
                JD
              </div>
            </div>
          </div>
        </div>
      </header>

      {/* main content */}
      <main className="max-w-screen-2xl mx-auto px-6 py-6">
        {/* stats row */}
        <div className="grid grid-cols-4 gap-4 mb-6">
          <StatCard
            title="Active Incidents"
            value={stats.activeIncidents}
            icon={<AlertTriangle className="w-5 h-5 text-white" />}
            trend={{ value: 12, positive: false }}
            color="bg-red-500/20"
          />
          <StatCard
            title="Resources Deployed"
            value={stats.resourcesDeployed}
            icon={<Truck className="w-5 h-5 text-white" />}
            trend={{ value: 8, positive: true }}
            color="bg-blue-500/20"
          />
          <StatCard
            title="Needs Fulfilled"
            value={stats.needsFulfilled}
            icon={<CheckCircle className="w-5 h-5 text-white" />}
            trend={{ value: 23, positive: true }}
            color="bg-green-500/20"
          />
          <StatCard
            title="Pending Allocations"
            value={stats.pendingAllocations}
            icon={<Clock className="w-5 h-5 text-white" />}
            color="bg-yellow-500/20"
          />
        </div>

        {/* main grid */}
        <div className="grid grid-cols-12 gap-6">
          {/* map section */}
          <div className="col-span-8">
            <div className="bg-slate-900/50 border border-slate-800 rounded-xl overflow-hidden">
              <div className="px-4 py-3 border-b border-slate-800 flex items-center justify-between">
                <h2 className="text-sm font-medium text-white flex items-center gap-2">
                  <Map className="w-4 h-4 text-cyan-400" />
                  Operational Map
                </h2>
                <div className="flex items-center gap-2">
                  <button className="text-xs text-slate-400 hover:text-white px-2 py-1 rounded transition-colors">
                    Satellite
                  </button>
                  <button className="text-xs bg-slate-800 text-white px-2 py-1 rounded">
                    Terrain
                  </button>
                </div>
              </div>
              <div className="h-96">
                <MapView incidents={data.incidents} resources={data.resources} />
              </div>
            </div>

            {/* resources table */}
            <div className="mt-6 bg-slate-900/50 border border-slate-800 rounded-xl overflow-hidden">
              <div className="px-4 py-3 border-b border-slate-800 flex items-center justify-between">
                <h2 className="text-sm font-medium text-white flex items-center gap-2">
                  <Package className="w-4 h-4 text-cyan-400" />
                  Resource Inventory
                </h2>
                <button className="flex items-center gap-1 text-xs text-slate-400 hover:text-white transition-colors">
                  <Filter className="w-3 h-3" />
                  Filter
                  <ChevronDown className="w-3 h-3" />
                </button>
              </div>
              <div className="divide-y divide-slate-800/50">
                {data.resources.map(resource => (
                  <ResourceRow key={resource.id} resource={resource} />
                ))}
              </div>
            </div>
          </div>

          {/* sidebar */}
          <div className="col-span-4 space-y-6">
            {/* incidents list */}
            <div className="bg-slate-900/50 border border-slate-800 rounded-xl overflow-hidden">
              <div className="px-4 py-3 border-b border-slate-800 flex items-center justify-between">
                <h2 className="text-sm font-medium text-white flex items-center gap-2">
                  <AlertTriangle className="w-4 h-4 text-red-400" />
                  Active Incidents
                </h2>
                <select 
                  value={filterStatus}
                  onChange={(e) => setFilterStatus(e.target.value)}
                  className="text-xs bg-slate-800 border border-slate-700 rounded px-2 py-1 text-slate-300"
                >
                  <option value="all">All Status</option>
                  <option value="responding">Responding</option>
                  <option value="assessing">Assessing</option>
                </select>
              </div>
              <div className="p-4 space-y-3 max-h-96 overflow-y-auto">
                {filteredIncidents.map(incident => (
                  <IncidentCard 
                    key={incident.id} 
                    incident={incident}
                    onClick={() => setSelectedIncident(incident)}
                  />
                ))}
              </div>
            </div>

            {/* allocations */}
            <div className="bg-slate-900/50 border border-slate-800 rounded-xl overflow-hidden">
              <div className="px-4 py-3 border-b border-slate-800">
                <h2 className="text-sm font-medium text-white flex items-center gap-2">
                  <Activity className="w-4 h-4 text-blue-400" />
                  Active Allocations
                </h2>
              </div>
              <div className="p-4">
                <AllocationTimeline allocations={data.allocations} />
              </div>
            </div>
          </div>
        </div>
      </main>

      {/* footer status bar */}
      <footer className="fixed bottom-0 left-0 right-0 bg-slate-900/90 backdrop-blur border-t border-slate-800 px-6 py-2">
        <div className="max-w-screen-2xl mx-auto flex items-center justify-between text-xs">
          <div className="flex items-center gap-4">
            <span className="flex items-center gap-1.5">
              <span className="w-2 h-2 rounded-full bg-green-500 animate-pulse" />
              <span className="text-slate-400">System Online</span>
            </span>
            <span className="text-slate-600">|</span>
            <span className="text-slate-500">Last sync: just now</span>
          </div>
          <div className="flex items-center gap-4 text-slate-500">
            <span>API Latency: 42ms</span>
            <span>Connected Users: 23</span>
          </div>
        </div>
      </footer>
    </div>
  );
};

export default CoordinationDashboard;
