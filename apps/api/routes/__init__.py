"""API route modules for Stage 4+ FastAPI backend."""

from apps.api.routes.chat import router as chat_router
from apps.api.routes.investigate import router as investigate_router

__all__ = ["chat_router", "investigate_router"]
