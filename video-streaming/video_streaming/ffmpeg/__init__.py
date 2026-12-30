"""FFmpeg capability and media-analysis adapters."""

from .scene_detection import (
    SceneAnalysisResult,
    SceneAnalysisShot,
    SceneDetectionError,
    SceneDetectionLimits,
    analyze_scene,
)

__all__ = [
    "SceneAnalysisResult",
    "SceneAnalysisShot",
    "SceneDetectionError",
    "SceneDetectionLimits",
    "analyze_scene",
]
