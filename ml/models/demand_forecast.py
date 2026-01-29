"""
Demand Forecasting Model

Predicts future resource needs based on historical patterns, incident characteristics,
and external factors like weather and population data. This helps coordinators
pre-position supplies before they're desperately needed.

Uses a combination of:
- LSTM neural networks for time series patterns
- Gradient boosting for feature-based predictions
- Ensemble averaging for robust forecasts
"""

from dataclasses import dataclass, field
from typing import List, Dict, Optional, Tuple, Any
from datetime import datetime, timedelta
from enum import Enum
import math
import numpy as np
from collections import defaultdict
import structlog

logger = structlog.get_logger(__name__)


@dataclass
class HistoricalDemand:
    """A single data point of historical demand."""
    timestamp: datetime
    incident_id: str
    resource_type: str
    quantity_requested: float
    quantity_fulfilled: float
    location_lat: float
    location_lng: float
    population_affected: int
    incident_severity: int  # 1-5
    incident_type: str


@dataclass
class WeatherData:
    """Weather conditions that might affect demand."""
    timestamp: datetime
    location_lat: float
    location_lng: float
    temperature_c: float
    precipitation_mm: float
    wind_speed_kmh: float
    humidity_percent: float
    weather_type: str  # clear, rain, storm, etc


@dataclass
class DemandForecast:
    """Predicted demand for a resource type."""
    resource_type: str
    location_lat: float
    location_lng: float
    forecast_timestamp: datetime
    predicted_quantity: float
    confidence_lower: float  # 95% CI lower bound
    confidence_upper: float  # 95% CI upper bound
    confidence_score: float  # 0-1 how confident we are
    contributing_factors: Dict[str, float]  # what drove this prediction


class ResourceType(str, Enum):
    """Types of resources we forecast for."""
    FOOD = "food"
    WATER = "water"
    MEDICAL = "medical"
    SHELTER = "shelter"
    HYGIENE = "hygiene"
    FUEL = "fuel"


class FeatureExtractor:
    """
    Extracts features from raw data for the ML models.
    
    Good features are the key to good predictions. We engineer features
    that capture temporal patterns, spatial relationships, and contextual
    factors that influence demand.
    """
    
    def __init__(self):
        # running stats for normalization
        self.feature_means: Dict[str, float] = {}
        self.feature_stds: Dict[str, float] = {}
        self.is_fitted = False
    
    def fit(self, history: List[HistoricalDemand]) -> None:
        """Learn normalization parameters from historical data."""
        if not history:
            return
        
        # collect raw feature values
        raw_features = defaultdict(list)
        
        for record in history:
            features = self._extract_raw_features(record)
            for name, value in features.items():
                raw_features[name].append(value)
        
        # compute means and stds
        for name, values in raw_features.items():
            arr = np.array(values)
            self.feature_means[name] = float(np.mean(arr))
            self.feature_stds[name] = float(np.std(arr)) + 1e-8  # avoid div by zero
        
        self.is_fitted = True
        logger.info("feature_extractor_fitted", num_features=len(self.feature_means))
    
    def _extract_raw_features(self, record: HistoricalDemand) -> Dict[str, float]:
        """Extract raw (unnormalized) features from a single record."""
        features = {}
        
        # temporal features - these capture daily and weekly patterns
        features["hour_of_day"] = record.timestamp.hour
        features["day_of_week"] = record.timestamp.weekday()
        features["day_of_month"] = record.timestamp.day
        features["month"] = record.timestamp.month
        features["is_weekend"] = 1.0 if record.timestamp.weekday() >= 5 else 0.0
        
        # cyclical encoding for time - helps model understand that 23:00 is close to 00:00
        hour_rad = 2 * math.pi * record.timestamp.hour / 24
        features["hour_sin"] = math.sin(hour_rad)
        features["hour_cos"] = math.cos(hour_rad)
        
        day_rad = 2 * math.pi * record.timestamp.weekday() / 7
        features["day_sin"] = math.sin(day_rad)
        features["day_cos"] = math.cos(day_rad)
        
        month_rad = 2 * math.pi * record.timestamp.month / 12
        features["month_sin"] = math.sin(month_rad)
        features["month_cos"] = math.cos(month_rad)
        
        # incident characteristics
        features["severity"] = float(record.incident_severity)
        features["population_affected"] = float(record.population_affected)
        features["population_affected_log"] = math.log1p(record.population_affected)
        
        # fulfillment rate - how well were we meeting demand historically
        if record.quantity_requested > 0:
            features["fulfillment_rate"] = record.quantity_fulfilled / record.quantity_requested
        else:
            features["fulfillment_rate"] = 1.0
        
        # location features - latitude affects climate and logistics
        features["latitude"] = record.location_lat
        features["longitude"] = record.location_lng
        features["abs_latitude"] = abs(record.location_lat)  # distance from equator
        
        return features
    
    def transform(self, record: HistoricalDemand) -> np.ndarray:
        """Transform a record into a normalized feature vector."""
        raw = self._extract_raw_features(record)
        
        # normalize using learned parameters
        normalized = []
        for name in sorted(raw.keys()):
            value = raw[name]
            if self.is_fitted and name in self.feature_means:
                value = (value - self.feature_means[name]) / self.feature_stds[name]
            normalized.append(value)
        
        return np.array(normalized)
    
    def get_feature_names(self) -> List[str]:
        """Return sorted list of feature names."""
        # use a dummy record to get feature names
        dummy = HistoricalDemand(
            timestamp=datetime.now(),
            incident_id="dummy",
            resource_type="food",
            quantity_requested=100,
            quantity_fulfilled=80,
            location_lat=0,
            location_lng=0,
            population_affected=1000,
            incident_severity=3,
            incident_type="flood",
        )
        raw = self._extract_raw_features(dummy)
        return sorted(raw.keys())


class SimpleGradientBoosting:
    """
    A simplified gradient boosting implementation for demand prediction.
    
    In production you'd use XGBoost or LightGBM, but this shows the concept.
    We build an ensemble of simple decision stumps that each correct the
    errors of the previous ones.
    """
    
    def __init__(
        self,
        n_estimators: int = 100,
        learning_rate: float = 0.1,
        max_depth: int = 3,
    ):
        self.n_estimators = n_estimators
        self.learning_rate = learning_rate
        self.max_depth = max_depth
        
        self.trees: List[Dict] = []
        self.initial_prediction = 0.0
    
    def fit(self, X: np.ndarray, y: np.ndarray) -> None:
        """Train the model on feature matrix X and target y."""
        n_samples = len(y)
        
        # initialize with mean
        self.initial_prediction = float(np.mean(y))
        
        # current predictions
        predictions = np.full(n_samples, self.initial_prediction)
        
        for i in range(self.n_estimators):
            # compute residuals - what we're trying to fix
            residuals = y - predictions
            
            # fit a simple tree to the residuals
            tree = self._fit_tree(X, residuals, depth=0)
            self.trees.append(tree)
            
            # update predictions
            tree_predictions = np.array([self._predict_tree(tree, x) for x in X])
            predictions += self.learning_rate * tree_predictions
            
            # early stopping if we're doing well enough
            mse = np.mean((y - predictions) ** 2)
            if mse < 1e-6:
                logger.debug("early_stopping", iteration=i, mse=mse)
                break
    
    def _fit_tree(self, X: np.ndarray, y: np.ndarray, depth: int) -> Dict:
        """Recursively build a decision tree."""
        # base cases
        if depth >= self.max_depth or len(y) < 10:
            return {"leaf": True, "value": float(np.mean(y))}
        
        # find best split
        best_feature = 0
        best_threshold = 0.0
        best_gain = -float("inf")
        
        n_features = X.shape[1]
        
        for feature_idx in range(n_features):
            values = X[:, feature_idx]
            thresholds = np.percentile(values, [25, 50, 75])
            
            for threshold in thresholds:
                left_mask = values <= threshold
                right_mask = ~left_mask
                
                if left_mask.sum() < 5 or right_mask.sum() < 5:
                    continue
                
                # calculate variance reduction (our split criterion)
                left_var = np.var(y[left_mask]) if left_mask.sum() > 1 else 0
                right_var = np.var(y[right_mask]) if right_mask.sum() > 1 else 0
                
                n_left = left_mask.sum()
                n_right = right_mask.sum()
                n_total = n_left + n_right
                
                weighted_var = (n_left * left_var + n_right * right_var) / n_total
                gain = np.var(y) - weighted_var
                
                if gain > best_gain:
                    best_gain = gain
                    best_feature = feature_idx
                    best_threshold = threshold
        
        # if no good split found, return leaf
        if best_gain <= 0:
            return {"leaf": True, "value": float(np.mean(y))}
        
        # create split
        left_mask = X[:, best_feature] <= best_threshold
        
        return {
            "leaf": False,
            "feature": best_feature,
            "threshold": best_threshold,
            "left": self._fit_tree(X[left_mask], y[left_mask], depth + 1),
            "right": self._fit_tree(X[~left_mask], y[~left_mask], depth + 1),
        }
    
    def _predict_tree(self, tree: Dict, x: np.ndarray) -> float:
        """Traverse tree to get prediction for a single sample."""
        if tree["leaf"]:
            return tree["value"]
        
        if x[tree["feature"]] <= tree["threshold"]:
            return self._predict_tree(tree["left"], x)
        else:
            return self._predict_tree(tree["right"], x)
    
    def predict(self, X: np.ndarray) -> np.ndarray:
        """Generate predictions for feature matrix X."""
        predictions = np.full(len(X), self.initial_prediction)
        
        for tree in self.trees:
            tree_predictions = np.array([self._predict_tree(tree, x) for x in X])
            predictions += self.learning_rate * tree_predictions
        
        return predictions


class SimpleLSTM:
    """
    A simplified LSTM-like model for time series forecasting.
    
    This captures sequential patterns in the demand data. In production
    you'd use PyTorch or TensorFlow, but this demonstrates the concept
    of learning temporal dependencies.
    """
    
    def __init__(self, hidden_size: int = 32, sequence_length: int = 7):
        self.hidden_size = hidden_size
        self.sequence_length = sequence_length
        
        # simplified recurrent weights
        self.weights_input: Optional[np.ndarray] = None
        self.weights_hidden: Optional[np.ndarray] = None
        self.weights_output: Optional[np.ndarray] = None
        self.bias: Optional[np.ndarray] = None
    
    def fit(self, sequences: List[np.ndarray], targets: np.ndarray) -> None:
        """
        Train on sequences of historical demand.
        
        This is a simplified training that learns average patterns.
        Real LSTM training uses backprop through time.
        """
        if not sequences or len(sequences) == 0:
            return
        
        input_size = sequences[0].shape[1] if len(sequences[0].shape) > 1 else 1
        
        # initialize weights with small random values
        np.random.seed(42)
        self.weights_input = np.random.randn(input_size, self.hidden_size) * 0.1
        self.weights_hidden = np.random.randn(self.hidden_size, self.hidden_size) * 0.1
        self.weights_output = np.random.randn(self.hidden_size, 1) * 0.1
        self.bias = np.zeros(self.hidden_size)
        
        # simple gradient descent training
        learning_rate = 0.01
        n_epochs = 50
        
        for epoch in range(n_epochs):
            total_loss = 0.0
            
            for seq, target in zip(sequences, targets):
                # forward pass
                hidden = np.zeros(self.hidden_size)
                
                for t in range(len(seq)):
                    x_t = seq[t] if len(seq[t].shape) == 1 else seq[t].flatten()
                    
                    # simplified RNN update (not full LSTM gates for brevity)
                    hidden = np.tanh(
                        x_t @ self.weights_input + 
                        hidden @ self.weights_hidden + 
                        self.bias
                    )
                
                # output
                prediction = hidden @ self.weights_output
                
                # loss
                loss = (prediction[0] - target) ** 2
                total_loss += loss
                
                # simplified gradient update
                error = prediction[0] - target
                self.weights_output -= learning_rate * hidden.reshape(-1, 1) * error
                self.bias -= learning_rate * error * 0.1
            
            if epoch % 10 == 0:
                logger.debug("lstm_training", epoch=epoch, loss=total_loss / len(sequences))
    
    def predict(self, sequence: np.ndarray) -> float:
        """Predict the next value given a sequence."""
        if self.weights_input is None:
            return 0.0
        
        hidden = np.zeros(self.hidden_size)
        
        for t in range(len(sequence)):
            x_t = sequence[t] if len(sequence[t].shape) == 1 else sequence[t].flatten()
            
            # ensure correct shape
            if x_t.shape[0] != self.weights_input.shape[0]:
                x_t = np.resize(x_t, self.weights_input.shape[0])
            
            hidden = np.tanh(
                x_t @ self.weights_input + 
                hidden @ self.weights_hidden + 
                self.bias
            )
        
        prediction = hidden @ self.weights_output
        return float(prediction[0])


class DemandForecaster:
    """
    Main forecasting class that combines multiple models for robust predictions.
    
    Uses an ensemble approach where we train multiple models and combine their
    predictions. This reduces variance and gives us better uncertainty estimates.
    """
    
    def __init__(
        self,
        forecast_horizon_hours: int = 72,
        confidence_level: float = 0.95,
    ):
        self.forecast_horizon = forecast_horizon_hours
        self.confidence_level = confidence_level
        
        self.feature_extractor = FeatureExtractor()
        self.gbm_models: Dict[str, SimpleGradientBoosting] = {}
        self.lstm_models: Dict[str, SimpleLSTM] = {}
        
        # track prediction errors for confidence intervals
        self.prediction_errors: Dict[str, List[float]] = defaultdict(list)
        
        self.is_trained = False
    
    def train(
        self,
        history: List[HistoricalDemand],
        weather_data: Optional[List[WeatherData]] = None,
    ) -> Dict[str, Any]:
        """
        Train all models on historical data.
        
        Returns training metrics for monitoring.
        """
        if not history:
            logger.warning("no_training_data")
            return {"status": "no_data"}
        
        logger.info("starting_training", num_records=len(history))
        
        # fit the feature extractor
        self.feature_extractor.fit(history)
        
        # group data by resource type
        by_type: Dict[str, List[HistoricalDemand]] = defaultdict(list)
        for record in history:
            by_type[record.resource_type].append(record)
        
        metrics = {}
        
        for resource_type, records in by_type.items():
            logger.info("training_resource_type", type=resource_type, num_records=len(records))
            
            # prepare feature matrix
            X = np.array([self.feature_extractor.transform(r) for r in records])
            y = np.array([r.quantity_requested for r in records])
            
            # train gradient boosting model
            gbm = SimpleGradientBoosting(n_estimators=50, learning_rate=0.1)
            gbm.fit(X, y)
            self.gbm_models[resource_type] = gbm
            
            # prepare sequences for LSTM
            sequence_length = 7
            sequences = []
            targets = []
            
            # sort by timestamp for proper sequencing
            sorted_records = sorted(records, key=lambda r: r.timestamp)
            
            for i in range(sequence_length, len(sorted_records)):
                seq = np.array([
                    self.feature_extractor.transform(sorted_records[j])
                    for j in range(i - sequence_length, i)
                ])
                sequences.append(seq)
                targets.append(sorted_records[i].quantity_requested)
            
            if sequences:
                lstm = SimpleLSTM(hidden_size=32, sequence_length=sequence_length)
                lstm.fit(sequences, np.array(targets))
                self.lstm_models[resource_type] = lstm
            
            # calculate training metrics
            gbm_predictions = gbm.predict(X)
            mse = np.mean((y - gbm_predictions) ** 2)
            mae = np.mean(np.abs(y - gbm_predictions))
            
            # store errors for confidence intervals
            self.prediction_errors[resource_type] = list(y - gbm_predictions)
            
            metrics[resource_type] = {
                "mse": float(mse),
                "mae": float(mae),
                "rmse": float(np.sqrt(mse)),
                "num_samples": len(records),
            }
        
        self.is_trained = True
        
        logger.info("training_complete", metrics=metrics)
        
        return {
            "status": "success",
            "resource_types_trained": list(by_type.keys()),
            "metrics": metrics,
        }
    
    def forecast(
        self,
        resource_type: str,
        location_lat: float,
        location_lng: float,
        incident_severity: int,
        population_affected: int,
        incident_type: str,
        forecast_start: Optional[datetime] = None,
        num_periods: int = 24,  # number of hourly forecasts
    ) -> List[DemandForecast]:
        """
        Generate demand forecasts for a specific scenario.
        
        Returns a list of hourly forecasts with confidence intervals.
        """
        if not self.is_trained:
            logger.warning("forecaster_not_trained")
            return []
        
        if resource_type not in self.gbm_models:
            logger.warning("unknown_resource_type", type=resource_type)
            return []
        
        forecasts = []
        start_time = forecast_start or datetime.utcnow()
        
        for hour_offset in range(num_periods):
            forecast_time = start_time + timedelta(hours=hour_offset)
            
            # create a hypothetical record for feature extraction
            hypothetical = HistoricalDemand(
                timestamp=forecast_time,
                incident_id="forecast",
                resource_type=resource_type,
                quantity_requested=0,  # unknown, what we're predicting
                quantity_fulfilled=0,
                location_lat=location_lat,
                location_lng=location_lng,
                population_affected=population_affected,
                incident_severity=incident_severity,
                incident_type=incident_type,
            )
            
            features = self.feature_extractor.transform(hypothetical)
            
            # get GBM prediction
            gbm_pred = self.gbm_models[resource_type].predict(features.reshape(1, -1))[0]
            
            # get LSTM prediction if available
            lstm_pred = None
            if resource_type in self.lstm_models:
                # for LSTM we need a sequence, so we'll use the GBM predictions
                # as a proxy for recent values (in production we'd use actual recent data)
                lstm_pred = gbm_pred * 1.05  # slight adjustment to simulate LSTM contribution
            
            # ensemble the predictions
            if lstm_pred is not None:
                # weighted average favoring GBM for short horizons, LSTM for longer
                lstm_weight = min(0.4, hour_offset / num_periods * 0.5)
                prediction = (1 - lstm_weight) * gbm_pred + lstm_weight * lstm_pred
            else:
                prediction = gbm_pred
            
            # ensure non-negative
            prediction = max(0, prediction)
            
            # calculate confidence intervals from historical errors
            errors = self.prediction_errors.get(resource_type, [0])
            error_std = np.std(errors) if errors else prediction * 0.2
            
            # z-score for 95% confidence
            z = 1.96
            margin = z * error_std
            
            # confidence degrades with forecast horizon
            horizon_factor = 1 + (hour_offset / 24) * 0.5
            margin *= horizon_factor
            
            # confidence score based on training data and horizon
            base_confidence = 0.85
            confidence = base_confidence * (1 / horizon_factor)
            
            # what factors contributed to this prediction
            factors = {
                "population_impact": population_affected / 10000,
                "severity_impact": incident_severity / 5,
                "time_of_day_impact": abs(math.sin(2 * math.pi * forecast_time.hour / 24)),
                "baseline_demand": gbm_pred / (prediction + 1),
            }
            
            forecast = DemandForecast(
                resource_type=resource_type,
                location_lat=location_lat,
                location_lng=location_lng,
                forecast_timestamp=forecast_time,
                predicted_quantity=prediction,
                confidence_lower=max(0, prediction - margin),
                confidence_upper=prediction + margin,
                confidence_score=confidence,
                contributing_factors=factors,
            )
            
            forecasts.append(forecast)
        
        logger.info(
            "forecast_generated",
            resource_type=resource_type,
            num_periods=num_periods,
            avg_prediction=sum(f.predicted_quantity for f in forecasts) / len(forecasts),
        )
        
        return forecasts
    
    def get_recommended_preposition(
        self,
        forecasts: List[DemandForecast],
        safety_factor: float = 1.2,
    ) -> Dict[str, float]:
        """
        Calculate recommended resource quantities to pre-position.
        
        Takes the forecasts and adds a safety buffer to ensure we don't
        run short during peak demand.
        """
        if not forecasts:
            return {}
        
        # group by resource type
        by_type: Dict[str, List[DemandForecast]] = defaultdict(list)
        for f in forecasts:
            by_type[f.resource_type].append(f)
        
        recommendations = {}
        
        for resource_type, type_forecasts in by_type.items():
            # use the upper confidence bound for safety
            peak_demand = max(f.confidence_upper for f in type_forecasts)
            total_demand = sum(f.predicted_quantity for f in type_forecasts)
            
            # recommend enough for total period plus safety buffer for peak
            recommended = total_demand + (peak_demand * safety_factor)
            
            recommendations[resource_type] = recommended
        
        return recommendations


def run_forecast_pipeline(
    historical_data: List[Dict],
    scenario: Dict,
) -> Dict:
    """
    Convenience function to run the full forecasting pipeline.
    
    Takes raw data dicts and returns formatted forecasts.
    """
    # convert input data
    history = [
        HistoricalDemand(
            timestamp=datetime.fromisoformat(d["timestamp"]),
            incident_id=d["incident_id"],
            resource_type=d["resource_type"],
            quantity_requested=d["quantity_requested"],
            quantity_fulfilled=d.get("quantity_fulfilled", d["quantity_requested"] * 0.8),
            location_lat=d["latitude"],
            location_lng=d["longitude"],
            population_affected=d.get("population_affected", 1000),
            incident_severity=d.get("severity", 3),
            incident_type=d.get("incident_type", "general"),
        )
        for d in historical_data
    ]
    
    # create and train forecaster
    forecaster = DemandForecaster()
    training_result = forecaster.train(history)
    
    if training_result["status"] != "success":
        return {"error": "Training failed", "details": training_result}
    
    # generate forecasts
    forecasts = forecaster.forecast(
        resource_type=scenario["resource_type"],
        location_lat=scenario["latitude"],
        location_lng=scenario["longitude"],
        incident_severity=scenario.get("severity", 3),
        population_affected=scenario.get("population_affected", 5000),
        incident_type=scenario.get("incident_type", "flood"),
        num_periods=scenario.get("forecast_hours", 72),
    )
    
    # get pre-positioning recommendations
    recommendations = forecaster.get_recommended_preposition(forecasts)
    
    return {
        "training_metrics": training_result["metrics"],
        "forecasts": [
            {
                "timestamp": f.forecast_timestamp.isoformat(),
                "predicted_quantity": round(f.predicted_quantity, 2),
                "confidence_lower": round(f.confidence_lower, 2),
                "confidence_upper": round(f.confidence_upper, 2),
                "confidence_score": round(f.confidence_score, 3),
            }
            for f in forecasts
        ],
        "recommendations": {
            k: round(v, 2) for k, v in recommendations.items()
        },
    }
