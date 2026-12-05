"""Deterministic structured-request fixture; no translator or network required."""
from __future__ import annotations

from app.disc_fusion.models.fusion import StructuredTravelRequest


def mock_da_nang_request(user_id: str) -> StructuredTravelRequest:
    return StructuredTravelRequest.model_validate({
        "request_id": "trip_001", "user_id": user_id,
        "trip_context": {"destination": "Da Nang", "duration_days": 3, "duration_nights": 2,
                         "party_size": 1, "budget": {"amount": 8000000, "currency": "VND", "scope": "per_person"}},
        "requirements": [
            {"id": "R01", "target": "total_cost", "operator": "lte", "value": 8000000,
             "unit": "VND", "modality": "must"},
            {"id": "R02", "category": "attractions", "target": "visit", "operator": "contains",
             "value": "Cham Sculpture Museum", "modality": "must"},
            {"id": "R03", "category": "attractions", "target": "cultural_match",
             "direction": "maximize", "modality": "should"},
            {"id": "R04", "category": "local_mobility", "target": "travel_distance",
             "direction": "minimize", "modality": "should"},
            {"id": "R05", "category": "restaurants", "target": "dining_style",
             "value": "simple", "modality": "prefer"},
            {"id": "R06", "category": "attractions", "target": "visit_type",
             "value": "beach", "modality": "optional"},
        ]})
