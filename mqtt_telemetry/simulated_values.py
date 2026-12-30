"""Synthetic sensor values shared by the MQTT simulator and PWA demo."""
from random import randint, uniform
from typing import Literal


DemoFallScenario = Literal["normal", "strong_motion", "fall"]

# Illustrative acceleration traces in g, spaced 100 ms apart.
DEMO_ACCELERATION = {
    "normal": ((0.02, 0.05, 0.99), (0.04, 0.03, 1.01), (0.01, 0.06, 0.98),
               (0.03, 0.05, 1.00), (0.01, 0.04, 1.00), (0.02, 0.04, 0.99)),
    "strong_motion": ((0.05, 0.02, 1.00), (0.44, -0.21, 1.39), (-0.45, 0.08, 0.65),
                      (0.67, -0.18, 1.51), (-0.35, 0.09, 0.78), (0.04, 0.05, 1.02)),
    "fall": ((0.03, 0.04, 1.00), (0.08, -0.10, 0.43), (0.10, -0.12, 0.30),
             (2.36, -1.10, 1.30), (0.96, -0.24, 0.06), (0.97, -0.23, 0.05)),
}


def sample_demo_vitals() -> tuple[int, float]:
    return randint(68, 82), round(uniform(96.5, 99.0), 1)


def sample_demo_fall(scenario: DemoFallScenario) -> dict:
    """Generate a labelled fixture for presentation and integration tests."""
    return {
        "scenario": scenario,
        "fall_detected": scenario == "fall",
        "acceleration_samples": [
            {"offset_ms": index * 100, "x_g": x, "y_g": y, "z_g": z}
            for index, (x, y, z) in enumerate(DEMO_ACCELERATION[scenario])
        ],
    }
