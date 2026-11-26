"""Router aggregation. Each module owns its own file; the lead agent owns this file."""
from app.api.routes import agent, health, history, papers, search, settings, translation

all_routers = [
    health.router,
    search.router,
    papers.router,
    agent.router,
    history.router,
    settings.router,
    translation.router,
]
