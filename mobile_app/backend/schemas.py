"""Stable API request/response models shared by the PWA integration."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, StrictBool
from mqtt_telemetry.simulated_values import DemoFallScenario
from mobile_app.backend.health_profile import ProfileGroup


class MeasurementInput(BaseModel):
    value: float | None = None
    status: str = "not_provided"


class HealthAssessmentRequest(BaseModel):
    transcription_request_id: str = Field(min_length=1, max_length=80)
    stt_text: str = Field(min_length=1, max_length=4000)
    confirmed_text: str = Field(min_length=1, max_length=4000)
    confirmed: bool = False
    provider: Literal["qwen", "deepseek"] | None = None
    use_sensor: StrictBool = False
    omit_spo2: StrictBool = False
    cloud_consent: StrictBool = False
    previous_session_id: str | None = Field(default=None, min_length=1, max_length=80)
    demo_fall_scenario: DemoFallScenario | None = None
    age_group: str | None = None
    activity_context: str | None = None
    profile_excluded: set[ProfileGroup] | None = None
    review_id: str | None = Field(default=None, max_length=64)
    heart_rate_bpm: MeasurementInput = Field(default_factory=MeasurementInput)
    spo2_percent: MeasurementInput = Field(default_factory=MeasurementInput)


class AccelerationSample(BaseModel):
    offset_ms: int
    x_g: float
    y_g: float
    z_g: float


class SimulatedFall(BaseModel):
    scenario: DemoFallScenario
    fall_detected: bool
    acceleration_samples: list[AccelerationSample]


class SimulatedMeasurements(BaseModel):
    source: Literal["simulated"] = "simulated"
    sampled_at: datetime
    heart_rate_bpm: int
    spo2_percent: float
    fall: SimulatedFall


class HealthAssessmentResponse(BaseModel):
    session_id: str
    assessment: dict
    action: str | None
    response_source: str
    inference_backend: str | None = None
    follow_up_turn: int | None = None
    history_saved: bool
    disclaimer: str
    measurements: SimulatedMeasurements | None = None
    bpm_used: dict | None = None
    spo2_used: dict | None = None
    bpm_source: Literal["sensor", "manual", "simulated"] | None = None
    provider: Literal["qwen", "deepseek"] | None = None


class HealthFollowUpRequest(BaseModel):
    turn: int = Field(ge=1, le=2)
    answer: str = Field(min_length=1, max_length=4000)
    transcription_request_id: str | None = Field(default=None, min_length=1, max_length=80)
    cloud_consent: StrictBool = False
    profile_excluded: set[ProfileGroup] | None = None
    review_id: str | None = Field(default=None, max_length=64)
    omit_bpm: StrictBool = False
    omit_spo2: StrictBool = False


class TranscriptionResponse(BaseModel):
    request_id: str
    status: str
    text: str | None
    issues: list[str]
    duration_ms: int | None
    processing_ms: int | None
    confirmed: bool = False
    sensor_demo: bool = False
    sensor_assessment: bool = False
    deepseek_real_allowed: bool = False
    deepseek_configured: bool = False
