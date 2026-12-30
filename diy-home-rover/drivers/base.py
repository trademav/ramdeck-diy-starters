from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class RobotDriver(ABC):
    """Minimal hardware-agnostic contract shared by rover, simulator, and future drone drivers."""

    driver_name: str = "base"

    @abstractmethod
    def connect(self) -> dict[str, Any]:
        """Connect to the robot or start the simulator."""

    @abstractmethod
    def disconnect(self) -> None:
        """Stop motors safely and release sockets or threads."""

    @abstractmethod
    def status(self) -> dict[str, Any]:
        """Return current connection and telemetry summary."""

    @abstractmethod
    def get_frame(self) -> tuple[bytes | None, float]:
        """Return (latest_jpeg_bytes_or_none, unix_timestamp)."""

    @abstractmethod
    def get_sensors(self, include_ground: bool = True) -> dict[str, Any]:
        """Return dict with sonar_cm, on_ground, pan_deg, connected, fps."""

    @abstractmethod
    def send_cmd(
        self,
        action: str,
        speed: int = 110,
        duration_ms: int = 350,
        pan_deg: int | None = None,
    ) -> dict[str, Any]:
        """Execute a bounded motion or servo command."""

    @abstractmethod
    def emergency_stop(self) -> dict[str, Any]:
        """Immediately halt all motors."""

    def scan_pan(self) -> dict[str, float | None]:
        """Pan left, center, and right to sample clearances."""
        results: dict[str, float | None] = {}
        for label, angle in (("left_cm", 140), ("center_cm", 90), ("right_cm", 40)):
            self.send_cmd("stop", speed=0, duration_ms=50, pan_deg=angle)
            sensors = self.get_sensors()
            val = sensors.get("sonar_cm")
            results[label] = float(val) if isinstance(val, (int, float)) else None
        self.send_cmd("stop", speed=0, duration_ms=50, pan_deg=90)
        return results
