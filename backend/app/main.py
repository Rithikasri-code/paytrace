from fastapi import FastAPI

from app.api.disputes import router as disputes_router
from app.api.ledger import router as ledger_router
from app.api.payments import router as payments_router
from app.api.reconciliation import router as reconciliation_router
from app.api.simulation import router as simulation_router


def create_app() -> FastAPI:
    app = FastAPI(
        title="PayTrace API",
        version="0.1.0",
        description=(
            "Simulated payments reliability toolkit. No real bank or UPI connection."
        ),
    )

    @app.get("/health", tags=["ops"])
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "paytrace-api"}

    app.include_router(ledger_router)
    app.include_router(payments_router)
    app.include_router(reconciliation_router)
    app.include_router(disputes_router)
    app.include_router(simulation_router)
    return app


app = create_app()
