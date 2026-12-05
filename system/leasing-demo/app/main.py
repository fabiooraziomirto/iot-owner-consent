from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from node_registry import registry

app = FastAPI(title="S4T Trust - Leasing Demo")

class LeaseRequest(BaseModel):
    count: int

@app.post("/pipeline/lease")
async def lease_pipeline(req: LeaseRequest):
    if req.count <= 0:
        raise HTTPException(status_code=422, detail="Count must be > 0")
    pipeline_id = await registry.lease_nodes(req.count)
    return {"pipeline_id": pipeline_id}

@app.post("/pipeline/{pipeline_id}/release")
async def release_pipeline(pipeline_id: str):
    await registry.release_nodes(pipeline_id)
    return {"status": "released", "pipeline_id": pipeline_id}
