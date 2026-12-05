import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI
from relayer.app.chain_relayer import ChainRelayer
import logging

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")

relayer = ChainRelayer()
relayer_task = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global relayer_task
    relayer_task = asyncio.create_task(relayer.poll_events())
    yield
    relayer.stop()
    if relayer_task:
        await relayer_task


app = FastAPI(title="S4T Trust HPC - Cross-Domain Relayer (M15)", lifespan=lifespan)


@app.get("/health")
async def health_check():
    return {
        "status": "ok",
        "relayer_running": relayer.is_running,
        "source_domain": relayer.source_domain_id,
        "destination_domain": relayer.dest_domain_id,
        "last_processed_block": relayer.last_processed_block,
    }
